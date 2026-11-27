"""Versioned SQL migrations for the Scrava core and profiles.

Migrations are plain ``.sql`` files inside a directory. The file name is the
version (``0001_create_users.sql`` -> ``0001_create_users``) and files are
applied in file-name order. Applied versions are tracked per ``scope`` in the
``dbo.schema_migrations`` table, so core migrations and profile migrations can
live in separate directories and never collide.

The helpers deliberately receive a DB-API cursor: they execute SQL Server
statements but never import pyodbc and never commit. The caller owns the
transaction and decides when to commit or roll back, which keeps the module
testable with a fake cursor.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

__all__ = [
    "MigrationError",
    "Migration",
    "MIGRATIONS_TABLE",
    "discover_migrations",
    "ensure_schema_migrations",
    "applied_versions",
    "apply_migrations",
    "baseline_existing_schema",
]

MIGRATIONS_TABLE = "dbo.schema_migrations"

_CREATE_TABLE_SQL = f"""
IF OBJECT_ID(N'{MIGRATIONS_TABLE}', N'U') IS NULL
BEGIN
    CREATE TABLE {MIGRATIONS_TABLE} (
        scope NVARCHAR(100) NOT NULL,
        version NVARCHAR(255) NOT NULL,
        applied_at DATETIME2(0) NOT NULL
            CONSTRAINT DF_schema_migrations_applied_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT PK_schema_migrations PRIMARY KEY (scope, version)
    );
END
""".strip()

_SELECT_VERSIONS_SQL = (
    f"SELECT version FROM {MIGRATIONS_TABLE} WHERE scope = ? ORDER BY version"
)

_INSERT_VERSION_SQL = (
    f"INSERT INTO {MIGRATIONS_TABLE} (scope, version, applied_at) "
    "VALUES (?, ?, SYSUTCDATETIME())"
)


class MigrationError(Exception):
    """Raised when migrations are unreadable or inconsistent."""


@dataclass(frozen=True)
class Migration:
    """One versioned SQL file."""

    scope: str
    version: str
    path: Path
    sql: str


def discover_migrations(
    directory: str | Path, scope: str = "core"
) -> list[Migration]:
    """Read ``*.sql`` files from ``directory`` in file-name order.

    A missing directory yields an empty list: a deployment may not ship
    profile migrations at all. An existing path that is not a directory is an
    error, as are duplicate versions.
    """
    root = Path(directory).expanduser()
    if not root.exists():
        return []
    if not root.is_dir():
        raise MigrationError(f"Migration path is not a directory: '{root}'")

    migrations: list[Migration] = []
    seen: dict[str, Path] = {}

    for path in sorted(root.glob("*.sql"), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        version = path.stem
        if version in seen:
            raise MigrationError(
                f"Duplicate migration version '{version}' in '{root}': "
                f"'{seen[version].name}' and '{path.name}'"
            )
        try:
            sql = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise MigrationError(
                f"Cannot read migration '{path}': {exc}"
            ) from exc
        seen[version] = path
        migrations.append(
            Migration(scope=scope, version=version, path=path, sql=sql)
        )

    return migrations


def ensure_schema_migrations(cursor: Any) -> None:
    """Create ``dbo.schema_migrations`` when it does not exist."""
    cursor.execute(_CREATE_TABLE_SQL)


def applied_versions(cursor: Any, scope: str) -> set[str]:
    """Return the versions already recorded for ``scope``."""
    cursor.execute(_SELECT_VERSIONS_SQL, (scope,))
    return {_version(row) for row in cursor.fetchall()}


def _version(row: Any) -> str:
    if isinstance(row, dict):
        return str(row["version"])
    if hasattr(row, "keys"):
        try:
            return str(row["version"])
        except (KeyError, IndexError, TypeError):
            pass
    if isinstance(row, (tuple, list)):
        return str(row[0])
    return str(row)


def _ordered(migrations: Iterable[Migration]) -> list[Migration]:
    ordered = list(migrations)
    return sorted(ordered, key=lambda migration: Path(migration.path).name.lower())


def _record(cursor: Any, scope: str, version: str) -> None:
    cursor.execute(_INSERT_VERSION_SQL, (scope, version))


def apply_migrations(
    cursor: Any,
    migrations: Sequence[Migration] | Iterable[Migration],
    scope: str = "core",
    baseline: bool = False,
) -> list[str]:
    """Apply the migrations that have not been recorded yet.

    Migrations run in file-name order. With ``baseline=True`` the version is
    recorded without executing its SQL, which is how an existing database is
    adopted without recreating its tables. Nothing is committed here: the
    caller commits through the connection it owns.
    """
    ordered = _ordered(migrations)
    for migration in ordered:
        if migration.scope != scope:
            raise MigrationError(
                f"Migration '{migration.version}' has scope "
                f"'{migration.scope}' but was applied with scope '{scope}'"
            )

    ensure_schema_migrations(cursor)
    applied = applied_versions(cursor, scope)
    newly_applied: list[str] = []

    for migration in ordered:
        if migration.version in applied:
            continue
        if not baseline:
            cursor.execute(migration.sql)
        _record(cursor, scope, migration.version)
        applied.add(migration.version)
        newly_applied.append(migration.version)

    return newly_applied


def baseline_existing_schema(
    cursor: Any,
    scope: str,
    versions: Iterable[str],
) -> list[str]:
    """Record existing versions without executing any migration SQL."""
    ensure_schema_migrations(cursor)
    applied = applied_versions(cursor, scope)
    recorded: list[str] = []

    for version in versions:
        version = str(version)
        if version in applied:
            continue
        _record(cursor, scope, version)
        applied.add(version)
        recorded.append(version)

    return recorded
