"""Unit tests for named connections (no pyodbc, no SQL Server, no network)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scrava_core.db.connections import (
    ConnectionConfig,
    ConnectionConfigError,
    ConnectionManager,
    ConnectionNotFoundError,
    DatabaseError,
    build_connection_string,
    load_connections,
    mask_connection_string,
    masked_connection_string,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_ENV = {
    "DB_SERVER": "srv.example.com",
    "DB_NAME": "Scrava",
    "DB_USER": "reader",
    "DB_PASS": "s3cret",
}
NETSUITE_ENV = {
    "NETSUITE_DSN": "NetSuite",
    "NETSUITE_USER": "ns-user",
    "NETSUITE_PASSWORD": "ns-pass",
}


def _config_file(app_root: Path) -> Path:
    path = app_root / "config" / "scrava.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class FakeCursor:
    def __init__(self, rows=(), description=()):
        self.rows = list(rows)
        self.description = description
        self.executed: list[tuple[str, object]] = []
        self.rowcount = 1
        self.closed = False

    def execute(self, sql, params=()):
        self.executed.append((sql, params))

    def executemany(self, sql, rows):
        rows = list(rows)
        self.executed.append((sql, rows))
        self.rowcount = len(rows)

    def fetchall(self):
        return list(self.rows)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def install_fake_pyodbc(monkeypatch, connection):
    calls: list[dict] = []

    def connect(connection_string, **kwargs):
        calls.append({"connection_string": connection_string, **kwargs})
        return connection

    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=connect))
    return calls


def make_manager(monkeypatch, *, autocommit=False, **config_kwargs):
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)
    config = ConnectionConfig(name="main", env_file=None, **config_kwargs)
    return ConnectionManager({"main": config}, autocommit=autocommit)


def clear_db_env(monkeypatch):
    for key in (*BASE_ENV, *NETSUITE_ENV):
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# load_connections
# ---------------------------------------------------------------------------


def test_defaults_cover_plan_connections_and_secrets_are_absent(tmp_path):
    connections = load_connections(app_root=tmp_path)

    assert set(connections) == {
        "main",
        "sources",
        "intermediate",
        "netsuite",
        "netsuite_link",
    }
    assert connections["main"].env_file == (
        tmp_path / "LoginDB" / "User Local.env"
    ).resolve()
    assert connections["sources"].env_file == (
        tmp_path / "LoginDB" / "UserSources.env"
    ).resolve()
    assert connections["intermediate"].env_file == (
        tmp_path / "LoginDB" / "NetsuiteIntermediateDB.env"
    ).resolve()
    assert connections["netsuite_link"].env_file == (
        tmp_path / "LoginDB" / "NetsuiteLink.env"
    ).resolve()

    assert connections["main"].kind == "sqlserver"
    assert connections["main"].server_env == "DB_SERVER"
    assert connections["main"].database_env == "DB_NAME"
    assert connections["main"].user_env == "DB_USER"
    assert connections["main"].password_env == "DB_PASS"

    netsuite = connections["netsuite"]
    assert netsuite.kind == "netsuite"
    assert netsuite.env_file == (
        tmp_path / "LoginDB" / "NetSuiteCredentials.env"
    ).resolve()
    assert netsuite.server_env == "NETSUITE_DSN"
    assert netsuite.user_env == "NETSUITE_USER"
    assert netsuite.password_env == "NETSUITE_PASSWORD"

    for config in connections.values():
        assert config.extra == {}
        assert config.timeout == 30


def test_toml_overrides_defaults_and_resolves_relative_env_file(tmp_path):
    _config_file(tmp_path).write_text(
        """
[connections.main]
env_file = "creds/main.env"
server_env = "MAIN_SERVER"
timeout = 5
encrypt = false
trust_server_certificate = "no"
extra = { ApplicationIntent = "ReadOnly" }

[connections.netsuite]
driver = "netsuite"
env_file = "creds/ns.env"
""",
        encoding="utf-8",
    )

    connections = load_connections(app_root=tmp_path)

    main = connections["main"]
    assert main.env_file == (tmp_path / "creds" / "main.env").resolve()
    assert main.server_env == "MAIN_SERVER"
    assert main.timeout == 5
    assert main.encrypt is False
    assert main.trust_server_certificate is False
    assert main.extra == {"ApplicationIntent": "ReadOnly"}
    # Unspecified connections keep their defaults.
    assert connections["sources"].server_env == "DB_SERVER"
    assert connections["netsuite"].kind == "netsuite"


def test_dedicated_connections_toml_accepts_top_level_tables(tmp_path):
    path = tmp_path / "connections.toml"
    path.write_text(
        """
[main]
env_file = "creds/main.env"
timeout = 10
""",
        encoding="utf-8",
    )

    connections = load_connections(config_path=path, app_root=tmp_path)

    assert connections["main"].timeout == 10
    assert connections["main"].env_file == (
        tmp_path / "creds" / "main.env"
    ).resolve()
    assert len(connections) == 5


def test_unknown_connection_is_a_clear_error(tmp_path):
    _config_file(tmp_path).write_text(
        '[connections.mian]\nenv_file = "x.env"\n', encoding="utf-8"
    )

    with pytest.raises(ConnectionConfigError, match="Unknown connection 'mian'"):
        load_connections(app_root=tmp_path)


def test_invalid_option_and_type_are_clear_errors(tmp_path):
    _config_file(tmp_path).write_text(
        '[connections.main]\ntimeot = 5\n', encoding="utf-8"
    )
    with pytest.raises(ConnectionConfigError, match="Unknown option"):
        load_connections(app_root=tmp_path)

    _config_file(tmp_path).write_text(
        '[connections.main]\ntimeout = "soon"\n', encoding="utf-8"
    )
    with pytest.raises(ConnectionConfigError, match="connections.main.timeout"):
        load_connections(app_root=tmp_path)


def test_non_string_env_file_is_rejected(tmp_path):
    # A non-string env_file is a configuration error, not a silent fallback.
    _config_file(tmp_path).write_text(
        "[connections.main]\nenv_file = 42\n", encoding="utf-8"
    )
    with pytest.raises(ConnectionConfigError, match="env_file"):
        load_connections(app_root=tmp_path)


# ---------------------------------------------------------------------------
# build_connection_string
# ---------------------------------------------------------------------------


def test_builds_sqlserver_connection_string_from_environment(monkeypatch):
    clear_db_env(monkeypatch)
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)

    config = ConnectionConfig(name="main", env_file=None)
    connection_string = build_connection_string(config)

    assert connection_string == (
        "Driver={ODBC Driver 17 for SQL Server};"
        "SERVER=srv.example.com;DATABASE=Scrava;UID=reader;PWD=s3cret;"
        "Encrypt=yes;TrustServerCertificate=yes"
    )


def test_builds_netsuite_dsn_connection_string(monkeypatch):
    clear_db_env(monkeypatch)
    for key, value in NETSUITE_ENV.items():
        monkeypatch.setenv(key, value)

    config = ConnectionConfig(
        name="netsuite",
        driver="netsuite",
        env_file=None,
        server_env="NETSUITE_DSN",
        database_env="",
        user_env="NETSUITE_USER",
        password_env="NETSUITE_PASSWORD",
    )

    assert build_connection_string(config) == (
        "DSN=NetSuite;UID=ns-user;PWD=ns-pass"
    )


def test_reads_env_file_without_overriding_process_environment(
    monkeypatch, tmp_path
):
    clear_db_env(monkeypatch)
    env_file = tmp_path / "creds.env"
    env_file.write_text(
        "\n".join(f"{key}={value}" for key, value in BASE_ENV.items()),
        encoding="utf-8",
    )
    monkeypatch.setenv("DB_SERVER", "process.example.com")

    config = ConnectionConfig(name="main", env_file=env_file)
    connection_string = build_connection_string(config)

    assert "SERVER=process.example.com" in connection_string
    assert "DATABASE=Scrava" in connection_string
    # The file values are scoped to the call: they must not leak into the
    # process environment and win for the next connection.
    assert "DB_NAME" not in os.environ


def test_missing_environment_variables_raise_without_leaking_values(
    monkeypatch,
):
    clear_db_env(monkeypatch)
    config = ConnectionConfig(name="main", env_file=None)

    with pytest.raises(ConnectionConfigError) as excinfo:
        build_connection_string(config)

    message = str(excinfo.value)
    assert "Missing environment variable 'DB_SERVER'" in message
    assert "connection 'main'" in message
    assert "s3cret" not in message


def test_masked_connection_string_hides_password(monkeypatch):
    clear_db_env(monkeypatch)
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)

    config = ConnectionConfig(name="main", env_file=None)
    masked = masked_connection_string(config)

    assert "PWD=***" in masked
    assert "s3cret" not in masked
    assert mask_connection_string("SERVER=x;UID=u;PWD=abc;Encrypt=yes").endswith(
        "PWD=***;Encrypt=yes"
    )


def test_custom_driver_and_flags(monkeypatch):
    clear_db_env(monkeypatch)
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)

    config = ConnectionConfig(
        name="main",
        driver="ODBC Driver 18 for SQL Server",
        env_file=None,
        encrypt=False,
        trust_server_certificate=False,
        extra={"ApplicationIntent": "ReadOnly"},
    )
    connection_string = build_connection_string(config)

    assert "Driver={ODBC Driver 18 for SQL Server}" in connection_string
    assert "Encrypt=no;TrustServerCertificate=no" in connection_string
    assert connection_string.endswith("ApplicationIntent=ReadOnly")


# ---------------------------------------------------------------------------
# ConnectionManager
# ---------------------------------------------------------------------------


def test_pyodbc_is_not_imported_by_scrava_core_db():
    code = (
        "import sys; import scrava_core.db; import scrava_core.auth; "
        "print('pyodbc' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "False"


def test_connect_lazy_imports_pyodbc_and_uses_config(monkeypatch):
    manager = make_manager(monkeypatch, autocommit=True)
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    calls = install_fake_pyodbc(monkeypatch, connection)

    returned = manager.connect("main")

    assert returned is connection
    assert calls[0]["timeout"] == 30
    assert calls[0]["autocommit"] is True
    assert "SERVER=srv.example.com" in calls[0]["connection_string"]
    assert "PWD=s3cret" in calls[0]["connection_string"]


def test_connect_raises_clear_error_without_pyodbc(monkeypatch):
    manager = make_manager(monkeypatch)
    monkeypatch.setitem(sys.modules, "pyodbc", None)

    with pytest.raises(DatabaseError, match="pyodbc is required"):
        manager.connect("main")


def test_unknown_connection_raises(monkeypatch):
    manager = make_manager(monkeypatch)

    with pytest.raises(ConnectionNotFoundError, match="Unknown connection 'nope'"):
        manager.config("nope")


def test_select_closes_cursor_and_connection(monkeypatch):
    manager = make_manager(monkeypatch)
    cursor = FakeCursor(rows=[(1, "a"), (2, "b")])
    connection = FakeConnection(cursor)
    install_fake_pyodbc(monkeypatch, connection)

    rows = manager.select("main", "SELECT id, name FROM t WHERE id = ?", (1,))

    assert rows == [(1, "a"), (2, "b")]
    assert cursor.executed == [("SELECT id, name FROM t WHERE id = ?", (1,))]
    assert cursor.closed is True
    assert connection.closed is True
    assert connection.commits == 0


def test_execute_commits_and_returns_rowcount(monkeypatch):
    manager = make_manager(monkeypatch)
    cursor = FakeCursor()
    cursor.rowcount = 3
    connection = FakeConnection(cursor)
    install_fake_pyodbc(monkeypatch, connection)

    affected = manager.execute("main", "UPDATE t SET a = ?", ("x",))

    assert affected == 3
    assert connection.commits == 1
    assert cursor.closed is True
    assert connection.closed is True


def test_executemany_returns_number_of_rows(monkeypatch):
    manager = make_manager(monkeypatch)
    cursor = FakeCursor()
    cursor.rowcount = -1
    connection = FakeConnection(cursor)
    install_fake_pyodbc(monkeypatch, connection)
    payload = [("a",), ("b",), ("c",)]

    affected = manager.executemany("main", "INSERT INTO t VALUES (?)", payload)

    assert affected == 3
    assert cursor.executed == [("INSERT INTO t VALUES (?)", payload)]
    assert connection.commits == 1
    assert cursor.closed is True
    assert connection.closed is True


def test_read_df_uses_cursor_description_and_closes(monkeypatch):
    manager = make_manager(monkeypatch)
    description = (("id", int, None, None, None, None, None),)
    cursor = FakeCursor(rows=[(1,), (2,)], description=description)
    connection = FakeConnection(cursor)
    install_fake_pyodbc(monkeypatch, connection)

    frame = manager.read_df("main", "SELECT id FROM t")

    assert list(frame.columns) == ["id"]
    assert frame["id"].tolist() == [1, 2]
    assert cursor.closed is True
    assert connection.closed is True


def test_transaction_commits_on_success(monkeypatch):
    manager = make_manager(monkeypatch)
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    install_fake_pyodbc(monkeypatch, connection)

    with manager.transaction("main") as yielded:
        assert yielded is cursor

    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert cursor.closed is True
    assert connection.closed is True


def test_transaction_rolls_back_and_closes_on_error(monkeypatch):
    manager = make_manager(monkeypatch)
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    install_fake_pyodbc(monkeypatch, connection)

    with pytest.raises(RuntimeError):
        with manager.transaction("main"):
            raise RuntimeError("boom")

    assert connection.commits == 0
    assert connection.rollbacks == 1
    assert cursor.closed is True
    assert connection.closed is True
