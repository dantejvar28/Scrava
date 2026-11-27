"""Named database connections for a Scrava deployment.

Connections are declared in ``scrava.toml`` under ``[connections.<name>]`` or
in a dedicated ``connections.toml`` file. The core ships neutral defaults for
the connection names the plan defines (``main``, ``sources``,
``intermediate``, ``netsuite`` and ``netsuite_link``) and never contains
secret values: credentials are read from the ``.env`` file declared by
``env_file`` plus the process environment.

Example::

    [connections.main]
    driver = "ODBC Driver 17 for SQL Server"
    env_file = "LoginDB/User Local.env"
    server_env = "DB_SERVER"
    database_env = "DB_NAME"
    user_env = "DB_USER"
    password_env = "DB_PASS"
    encrypt = true
    trust_server_certificate = true
    timeout = 30

NetSuite connections are DSN based. They use ``driver = "netsuite"`` and build
``DSN=...;UID=...;PWD=...`` instead of a SQL Server connection string.

Nothing is connected at import time: :class:`ConnectionManager` opens a
connection only when one of its methods is called.
"""

from __future__ import annotations

import importlib
import os
import re
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from dotenv import load_dotenv

from scrava_core.runtime import AppRuntime, resolve_runtime

__all__ = [
    "DatabaseError",
    "ConnectionConfigError",
    "ConnectionNotFoundError",
    "ConnectionConfig",
    "ConnectionManager",
    "DEFAULT_CONNECTION_NAMES",
    "load_connections",
    "build_connection_string",
    "masked_connection_string",
    "mask_connection_string",
]

DEFAULT_DRIVER = "ODBC Driver 17 for SQL Server"
NETSUITE_DRIVER = "netsuite"

DEFAULT_SQLSERVER_ENV = {
    "server_env": "DB_SERVER",
    "database_env": "DB_NAME",
    "user_env": "DB_USER",
    "password_env": "DB_PASS",
}

DEFAULT_NETSUITE_ENV = {
    "server_env": "NETSUITE_DSN",
    "database_env": "",
    "user_env": "NETSUITE_USER",
    "password_env": "NETSUITE_PASSWORD",
}

#: Default connection names and the credential files they use. The values are
#: relative to the app root (``LoginDB`` lives in the deployment).
DEFAULT_CONNECTION_NAMES: tuple[str, ...] = (
    "main",
    "sources",
    "intermediate",
    "netsuite",
    "netsuite_link",
)

_DEFAULT_ENV_FILES: dict[str, str] = {
    "main": "LoginDB/User Local.env",
    "sources": "LoginDB/UserSources.env",
    "intermediate": "LoginDB/NetsuiteIntermediateDB.env",
    "netsuite": "LoginDB/NetSuiteCredentials.env",
    "netsuite_link": "LoginDB/NetsuiteLink.env",
}

_ALLOWED_KEYS = {
    "driver",
    "env_file",
    "server_env",
    "database_env",
    "user_env",
    "password_env",
    "encrypt",
    "trust_server_certificate",
    "timeout",
    "extra",
}

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}

_PASSWORD_PATTERN = re.compile(r"(?i)\b(PWD|Password)\s*=\s*[^;]*")


class DatabaseError(Exception):
    """Base error raised by the core database layer."""


class ConnectionConfigError(DatabaseError):
    """Raised when connection configuration is unknown or invalid."""


class ConnectionNotFoundError(DatabaseError):
    """Raised when a connection name is not configured."""


@dataclass(frozen=True)
class ConnectionConfig:
    """One named connection.

    ``driver`` also selects the dialect: the literal value ``"netsuite"``
    (or ``"dsn"``) builds a DSN based connection string, anything else is
    treated as an ODBC SQL Server driver.
    """

    name: str
    driver: str = DEFAULT_DRIVER
    env_file: Path | None = None
    server_env: str = "DB_SERVER"
    database_env: str = "DB_NAME"
    user_env: str = "DB_USER"
    password_env: str = "DB_PASS"
    encrypt: bool = True
    trust_server_certificate: bool = True
    timeout: int = 30
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        """Return ``"netsuite"`` for DSN connections, else ``"sqlserver"``."""
        if self.driver.strip().lower() in {NETSUITE_DRIVER, "dsn"}:
            return "netsuite"
        return "sqlserver"


# ---------------------------------------------------------------------------
# Configuration loading
# ---------------------------------------------------------------------------


def _invalid(name: str, key: str, expected: str, value: Any) -> ConnectionConfigError:
    return ConnectionConfigError(
        f"Invalid connection '{name}' at 'connections.{name}.{key}': "
        f"expected {expected}, got {type(value).__name__}"
    )


def _coerce_bool(name: str, key: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
    raise _invalid(name, key, "a boolean", value)


def _coerce_string(name: str, key: str, value: Any) -> str:
    if not isinstance(value, str):
        raise _invalid(name, key, "a string", value)
    return value.strip()


def _coerce_timeout(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _invalid(name, "timeout", "a positive integer", value)
    return value


def _coerce_extra(name: str, value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise _invalid(name, "extra", "a table of string values", value)
    extra: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise _invalid(name, "extra", "a table of string values", value)
        extra[key] = item
    return extra


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if not path.is_file():
        raise ConnectionConfigError(
            f"Connection configuration path is not a file: '{path}'"
        )
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConnectionConfigError(
            f"Cannot parse connection configuration '{path}': {exc}"
        ) from exc
    except OSError as exc:
        raise ConnectionConfigError(
            f"Cannot read connection configuration '{path}': {exc}"
        ) from exc


def _resolve_env_file(value: str | None, app_root: Path) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = app_root / path
    return path.resolve()


def _default_config(name: str, app_root: Path) -> ConnectionConfig:
    if name == "netsuite":
        return ConnectionConfig(
            name=name,
            driver=NETSUITE_DRIVER,
            env_file=_resolve_env_file(_DEFAULT_ENV_FILES[name], app_root),
            **DEFAULT_NETSUITE_ENV,
        )

    return ConnectionConfig(
        name=name,
        driver=DEFAULT_DRIVER,
        env_file=_resolve_env_file(_DEFAULT_ENV_FILES[name], app_root),
        **DEFAULT_SQLSERVER_ENV,
    )


def _merge_section(
    base: ConnectionConfig,
    name: str,
    section: Mapping[str, Any],
    app_root: Path,
) -> ConnectionConfig:
    unknown = set(section) - _ALLOWED_KEYS
    if unknown:
        raise ConnectionConfigError(
            f"Unknown option(s) for connection '{name}': "
            f"{', '.join(sorted(unknown))}. "
            f"Valid options: {', '.join(sorted(_ALLOWED_KEYS))}"
        )

    changes: dict[str, Any] = {}

    if "driver" in section:
        driver = _coerce_string(name, "driver", section["driver"])
        if not driver:
            raise _invalid(name, "driver", "a non-empty string", section["driver"])
        changes["driver"] = driver

    if "env_file" in section:
        env_file = section["env_file"]
        if env_file is None:
            changes["env_file"] = None
        else:
            if not isinstance(env_file, str):
                raise _invalid(name, "env_file", "a string path", env_file)
            changes["env_file"] = _resolve_env_file(env_file, app_root)

    for key in ("server_env", "database_env", "user_env", "password_env"):
        if key in section:
            value = _coerce_string(name, key, section[key])
            # database_env may be empty for DSN connections.
            if not value and key != "database_env":
                raise _invalid(name, key, "a non-empty string", section[key])
            changes[key] = value

    for key in ("encrypt", "trust_server_certificate"):
        if key in section:
            changes[key] = _coerce_bool(name, key, section[key])

    if "timeout" in section:
        changes["timeout"] = _coerce_timeout(name, section["timeout"])

    if "extra" in section:
        changes["extra"] = _coerce_extra(name, section["extra"])

    return replace(base, **changes)


def _connection_table(data: dict[str, Any], path: Path) -> dict[str, Any]:
    table = data.get("connections")
    if table is None:
        if path.name.lower() == "connections.toml":
            # A dedicated file may list connections at the top level.
            return data
        return {}
    if not isinstance(table, dict):
        raise ConnectionConfigError(
            f"Invalid 'connections' table in '{path}': expected a table"
        )
    return table


def load_connections(
    config_path: str | Path | None = None,
    app_root: str | Path | None = None,
) -> dict[str, ConnectionConfig]:
    """Load the deployment's named connections.

    ``config_path`` wins over ``<app_root>/config/scrava.toml``. When it points to a
    file named ``connections.toml`` the tables may live at the top level of
    that file. Every default connection remains available unless overridden,
    so a deployment can customise just one of them.
    """
    runtime = resolve_runtime(app_root=app_root, config_path=config_path)
    path = runtime.config_path
    data = _read_toml(path)
    table = _connection_table(data, path)

    connections: dict[str, ConnectionConfig] = {
        name: _default_config(name, runtime.app_root)
        for name in DEFAULT_CONNECTION_NAMES
    }

    for name, section in table.items():
        if name not in connections:
            raise ConnectionConfigError(
                f"Unknown connection '{name}' in '{path}'. "
                f"Valid connections: {', '.join(DEFAULT_CONNECTION_NAMES)}"
            )
        if not isinstance(section, dict):
            raise ConnectionConfigError(
                f"Invalid connection '{name}' in '{path}': expected a table"
            )
        connections[name] = _merge_section(
            connections[name], name, section, runtime.app_root
        )

    return connections


# ---------------------------------------------------------------------------
# Connection strings
# ---------------------------------------------------------------------------


def _coerce_environment(
    environ: Mapping[str, str] | None,
) -> dict[str, str]:
    values = dict(os.environ)
    if environ is not None:
        values.update({str(key): str(value) for key, value in environ.items()})
    return values


def _environment(
    config: ConnectionConfig,
    environ: Mapping[str, str] | None,
) -> dict[str, str]:
    """Return env values for ``config`` without leaking the file into ``os``.

    ``load_dotenv(..., override=False)`` is used so real process variables win
    over the file, exactly like python-dotenv promises. The variables it adds
    are removed again afterwards: otherwise the first connection's DB_SERVER
    would stay in ``os.environ`` and silently win for the next connection.
    """
    if config.env_file is None or not Path(config.env_file).is_file():
        return _coerce_environment(environ)

    before = dict(os.environ)
    try:
        load_dotenv(dotenv_path=config.env_file, override=False)
        loaded = dict(os.environ)
    finally:
        for key in list(os.environ):
            if key not in before:
                del os.environ[key]
        for key, value in before.items():
            if os.environ.get(key) != value:
                os.environ[key] = value

    if environ is not None:
        loaded.update({str(key): str(value) for key, value in environ.items()})
    return loaded


def _require(
    values: Mapping[str, str],
    env_name: str,
    config: ConnectionConfig,
) -> str:
    if not env_name:
        raise ConnectionConfigError(
            f"Connection '{config.name}' does not define the environment "
            "variable name for this field"
        )
    value = values.get(env_name)
    if value is None or not str(value).strip():
        location = (
            f" (env file: '{config.env_file}')"
            if config.env_file is not None
            else ""
        )
        raise ConnectionConfigError(
            f"Missing environment variable '{env_name}' for connection "
            f"'{config.name}'{location}"
        )
    return str(value)


def _flag(value: bool) -> str:
    return "yes" if value else "no"


def build_connection_string(
    config: ConnectionConfig,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Build the pyodbc connection string for ``config``.

    Values come from the configured ``.env`` file (without overriding the
    process environment) combined with ``os.environ``. ``environ`` is applied
    last and is mainly useful for tests and explicit overrides.
    """
    values = _environment(config, environ)

    if config.kind == "netsuite":
        dsn = _require(values, config.server_env, config)
        user = _require(values, config.user_env, config)
        password = _require(values, config.password_env, config)
        return f"DSN={dsn};UID={user};PWD={password}"

    server = _require(values, config.server_env, config)
    database = _require(values, config.database_env, config)
    user = _require(values, config.user_env, config)
    password = _require(values, config.password_env, config)

    parts = [
        f"Driver={{{config.driver}}}",
        f"SERVER={server}",
        f"DATABASE={database}",
        f"UID={user}",
        f"PWD={password}",
        f"Encrypt={_flag(config.encrypt)}",
        f"TrustServerCertificate={_flag(config.trust_server_certificate)}",
    ]
    for key, value in config.extra.items():
        parts.append(f"{key}={value}")
    return ";".join(parts)


def mask_connection_string(connection_string: str) -> str:
    """Replace password values in a connection string with ``***``."""
    return _PASSWORD_PATTERN.sub(lambda match: f"{match.group(1)}=***", connection_string)


def masked_connection_string(config: ConnectionConfig) -> str:
    """Return a log-safe connection string for ``config``."""
    return mask_connection_string(build_connection_string(config))


# ---------------------------------------------------------------------------
# Connection manager
# ---------------------------------------------------------------------------


def _import_pyodbc():
    try:
        return importlib.import_module("pyodbc")
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise DatabaseError(
            "pyodbc is required to open database connections. "
            "Install it with 'pip install pyodbc'."
        ) from exc


class ConnectionManager:
    """Open, use and close named connections on demand.

    Connections are never pooled or cached: each operation opens a connection,
    closes its cursor and closes the connection in a ``finally`` block. That
    keeps short-lived Streamlit reruns and background jobs safe without any
    import-time side effects.
    """

    def __init__(
        self,
        connections: dict[str, ConnectionConfig],
        runtime: AppRuntime | None = None,
        *,
        autocommit: bool = False,
    ) -> None:
        self._connections = dict(connections)
        self.runtime = runtime
        self.autocommit = autocommit

    # -- configuration ------------------------------------------------------

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._connections)

    def config(self, name: str) -> ConnectionConfig:
        try:
            return self._connections[name]
        except KeyError as exc:
            raise ConnectionNotFoundError(
                f"Unknown connection '{name}'. "
                f"Configured connections: {', '.join(self._connections) or '(none)'}"
            ) from exc

    def connection_string(self, name: str) -> str:
        return build_connection_string(self.config(name))

    def masked_connection_string(
        self, config_or_name: ConnectionConfig | str
    ) -> str:
        config = (
            self.config(config_or_name)
            if isinstance(config_or_name, str)
            else config_or_name
        )
        return masked_connection_string(config)

    # -- low level ----------------------------------------------------------

    def connect(self, name: str, autocommit: bool | None = None):
        """Open and return a pyodbc connection (imported lazily)."""
        config = self.config(name)
        pyodbc = _import_pyodbc()
        connection_string = build_connection_string(config)
        return pyodbc.connect(
            connection_string,
            timeout=config.timeout,
            autocommit=self.autocommit if autocommit is None else autocommit,
        )

    @contextmanager
    def _cursor(
        self, name: str, autocommit: bool | None = None
    ) -> Iterator[tuple[Any, Any]]:
        connection = self.connect(name, autocommit=autocommit)
        cursor = None
        try:
            cursor = connection.cursor()
            yield connection, cursor
        finally:
            if cursor is not None:
                cursor.close()
            connection.close()

    # -- queries ------------------------------------------------------------

    def read_df(
        self, name: str, sql: str, params: Sequence[Any] = ()
    ):
        """Execute ``sql`` and return the rows as a pandas DataFrame."""
        import pandas as pd

        with self._cursor(name) as (_, cursor):
            cursor.execute(sql, params)
            columns = (
                [column[0] for column in cursor.description]
                if cursor.description
                else []
            )
            rows = cursor.fetchall()

        return pd.DataFrame.from_records(rows, columns=columns)

    def select(
        self, name: str, sql: str, params: Sequence[Any] = ()
    ) -> list[tuple[Any, ...]]:
        """Execute ``sql`` and return all rows as tuples."""
        with self._cursor(name) as (_, cursor):
            cursor.execute(sql, params)
            rows = cursor.fetchall()

        return [tuple(row) for row in rows]

    def execute(
        self, name: str, sql: str, params: Sequence[Any] = ()
    ) -> int:
        """Execute a statement, commit and return the affected row count."""
        with self._cursor(name, autocommit=False) as (connection, cursor):
            cursor.execute(sql, params)
            affected = cursor.rowcount
            connection.commit()

        return affected

    def executemany(
        self, name: str, sql: str, rows: Sequence[Sequence[Any]]
    ) -> int:
        """Execute one statement for every parameter set in ``rows``."""
        row_list = list(rows)
        with self._cursor(name, autocommit=False) as (connection, cursor):
            cursor.executemany(sql, row_list)
            affected = cursor.rowcount
            connection.commit()

        return len(row_list) if affected == -1 else affected

    @contextmanager
    def transaction(self, name: str) -> Iterator[Any]:
        """Yield a cursor inside a transaction.

        The transaction commits when the block succeeds and rolls back when it
        raises. Cursor and connection are always closed.
        """
        connection = self.connect(name, autocommit=False)
        cursor = None
        try:
            cursor = connection.cursor()
            yield cursor
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            if cursor is not None:
                cursor.close()
            connection.close()
