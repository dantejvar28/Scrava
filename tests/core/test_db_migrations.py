"""Unit tests for versioned migrations using a fake cursor (no SQL Server)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scrava_core.db.migrations import (
    MIGRATIONS_TABLE,
    Migration,
    MigrationError,
    applied_versions,
    apply_migrations,
    baseline_existing_schema,
    discover_migrations,
    ensure_schema_migrations,
)


class FakeCursor:
    """Records SQL and answers the ``SELECT version`` query."""

    def __init__(self, versions=()):
        self.versions = list(versions)
        self.executed: list[tuple[str, object]] = []
        self.commits = 0
        self._rows: list[tuple[str]] = []

    def execute(self, sql, params=()):
        self.executed.append((sql, params))
        if "SELECT version" in sql:
            self._rows = [(version,) for version in self.versions]
        else:
            self._rows = []

    def fetchall(self):
        return list(self._rows)

    def commit(self):
        self.commits += 1

    def executed_sql(self) -> list[str]:
        return [sql for sql, _ in self.executed]


def write_migration(directory: Path, name: str, sql: str) -> Path:
    path = directory / name
    path.write_text(sql, encoding="utf-8")
    return path


def test_discover_sorts_by_filename_and_reads_sql(tmp_path):
    write_migration(tmp_path, "0002_second.sql", "CREATE TABLE b (id INT);")
    write_migration(tmp_path, "0001_first.sql", "CREATE TABLE a (id INT);")
    (tmp_path / "notes.txt").write_text("ignore me", encoding="utf-8")

    migrations = discover_migrations(tmp_path)

    assert [migration.version for migration in migrations] == [
        "0001_first",
        "0002_second",
    ]
    assert [migration.scope for migration in migrations] == ["core", "core"]
    assert migrations[0].sql == "CREATE TABLE a (id INT);"
    assert migrations[0].path == tmp_path / "0001_first.sql"


def test_discover_honours_scope_and_missing_directory(tmp_path):
    write_migration(tmp_path, "0001_bench.sql", "SELECT 1;")

    assert discover_migrations(tmp_path, scope="bench")[0].scope == "bench"
    assert discover_migrations(tmp_path / "missing") == []


def test_discover_rejects_a_file_path(tmp_path):
    path = write_migration(tmp_path, "0001_a.sql", "SELECT 1;")

    with pytest.raises(MigrationError, match="not a directory"):
        discover_migrations(path)


def test_ensure_schema_migrations_creates_the_table():
    cursor = FakeCursor()

    ensure_schema_migrations(cursor)

    sql = cursor.executed_sql()[0]
    assert "CREATE TABLE" in sql
    assert MIGRATIONS_TABLE in sql
    assert "scope" in sql and "version" in sql and "applied_at" in sql
    assert sql.strip().startswith("IF OBJECT_ID")


def test_applied_versions_filters_by_scope_parameter():
    cursor = FakeCursor(versions=["0001_a", "0002_b"])

    assert applied_versions(cursor, "core") == {"0001_a", "0002_b"}
    assert cursor.executed == [
        (
            f"SELECT version FROM {MIGRATIONS_TABLE} WHERE scope = ? ORDER BY version",
            ("core",),
        )
    ]


def test_apply_runs_each_migration_once_in_order_without_committing(tmp_path):
    write_migration(tmp_path, "0002_second.sql", "CREATE TABLE b (id INT);")
    write_migration(tmp_path, "0001_first.sql", "CREATE TABLE a (id INT);")
    migrations = discover_migrations(tmp_path)
    cursor = FakeCursor()

    applied = apply_migrations(cursor, migrations)

    assert applied == ["0001_first", "0002_second"]
    executed = cursor.executed_sql()
    assert "CREATE TABLE" in executed[0] and MIGRATIONS_TABLE in executed[0]
    assert "CREATE TABLE a (id INT);" in executed
    assert "CREATE TABLE b (id INT);" in executed
    assert executed.index("CREATE TABLE a (id INT);") < executed.index(
        "CREATE TABLE b (id INT);"
    )
    inserts = [
        params
        for sql, params in cursor.executed
        if sql.startswith("INSERT INTO")
    ]
    assert inserts == [("core", "0001_first"), ("core", "0002_second")]
    assert cursor.commits == 0


def test_apply_skips_already_applied_versions(tmp_path):
    write_migration(tmp_path, "0001_first.sql", "CREATE TABLE a (id INT);")
    write_migration(tmp_path, "0002_second.sql", "CREATE TABLE b (id INT);")
    migrations = discover_migrations(tmp_path)
    cursor = FakeCursor(versions=["0001_first"])

    applied = apply_migrations(cursor, migrations)

    assert applied == ["0002_second"]
    executed = cursor.executed_sql()
    assert "CREATE TABLE a (id INT);" not in executed
    assert "CREATE TABLE b (id INT);" in executed
    inserts = [
        params
        for sql, params in cursor.executed
        if sql.startswith("INSERT INTO")
    ]
    assert inserts == [("core", "0002_second")]


def test_baseline_records_versions_without_executing_sql(tmp_path):
    write_migration(tmp_path, "0001_first.sql", "CREATE TABLE a (id INT);")
    write_migration(tmp_path, "0002_second.sql", "CREATE TABLE b (id INT);")
    migrations = discover_migrations(tmp_path)
    cursor = FakeCursor()

    applied = apply_migrations(cursor, migrations, baseline=True)

    assert applied == ["0001_first", "0002_second"]
    executed = cursor.executed_sql()
    assert "CREATE TABLE a (id INT);" not in executed
    assert "CREATE TABLE b (id INT);" not in executed
    inserts = [
        params
        for sql, params in cursor.executed
        if sql.startswith("INSERT INTO")
    ]
    assert inserts == [("core", "0001_first"), ("core", "0002_second")]
    assert cursor.commits == 0


def test_baseline_existing_schema_only_records_missing_versions():
    cursor = FakeCursor(versions=["0001_first"])

    recorded = baseline_existing_schema(
        cursor, "core", ["0001_first", "0002_second"]
    )

    assert recorded == ["0002_second"]
    inserts = [
        params
        for sql, params in cursor.executed
        if sql.startswith("INSERT INTO")
    ]
    assert inserts == [("core", "0002_second")]


def test_apply_refuses_to_mix_scopes():
    migration = Migration(
        scope="bench", version="0001_x", path=Path("0001_x.sql"), sql="SELECT 1;"
    )
    cursor = FakeCursor()

    with pytest.raises(MigrationError, match="scope"):
        apply_migrations(cursor, [migration], scope="core")

    assert cursor.executed == []


def test_apply_accepts_unsorted_migrations(tmp_path):
    migrations = [
        Migration(
            scope="core",
            version="0002_b",
            path=tmp_path / "0002_b.sql",
            sql="SELECT 2;",
        ),
        Migration(
            scope="core",
            version="0001_a",
            path=tmp_path / "0001_a.sql",
            sql="SELECT 1;",
        ),
    ]
    cursor = FakeCursor()

    applied = apply_migrations(cursor, migrations)

    assert applied == ["0001_a", "0002_b"]
