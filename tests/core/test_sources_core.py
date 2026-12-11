"""Core contract for the generic Additional Sources engine."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import scrava_core.db.sources as sources

REPO_ROOT = Path(__file__).resolve().parents[2]

GENERIC_FUNCTIONS = (
    "get_connection",
    "read_db_to_dataframe",
    "new_source_creation",
    "list_tables_with_columns",
    "read_lookup_table",
    "select_table_data",
    "import_schema",
    "insert_new_data_validated",
    "select_table_headers",
    "count_table_rows",
    "select_data_page",
)

PRIVATE_HELPERS = (
    "_connection_string",
    "_quote_identifier",
    "_table_column_names",
    "_lookup_tables",
    "_resolve_table_name",
    "_resolve_column_name",
    "_normalize_lookup_columns",
    "_normalize_lookup_filters",
    "_build_lookup_query",
    "_executemany_with_retry",
)


@pytest.mark.parametrize("name", GENERIC_FUNCTIONS + PRIVATE_HELPERS)
def test_generic_sources_api_exists(name):
    assert callable(getattr(sources, name))


def test_core_sources_import_does_not_connect_or_read_dotenv():
    script = "\n".join(
        [
            "import pyodbc",
            "import dotenv",
            "",
            "def _blocked(*args, **kwargs):",
            "    raise RuntimeError('side effect while importing scrava_core.db.sources')",
            "",
            "pyodbc.connect = _blocked",
            "dotenv.load_dotenv = _blocked",
            "import scrava_core.db.sources",
        ]
    )

    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(REPO_ROOT), env.get("PYTHONPATH")) if part
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert result.returncode == 0, (
        "Importing scrava_core.db.sources must not open a connection or read "
        f"the .env file.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def test_generic_functions_are_part_of_the_public_module_surface():
    for name in GENERIC_FUNCTIONS:
        assert name in sources.__all__, name


def test_lookup_query_is_built_without_a_connection():
    query, params = sources._build_lookup_query("Marcas", ["Codigo"], limit=10)

    assert query == "SELECT TOP (10) [Codigo] FROM [Marcas]"
    assert params == []


def test_sources_connection_is_isolated_from_main_db(tmp_path):
    """Importing the main DB first must not leak its env into AdditionalSources."""
    login = tmp_path / "LoginDB"
    login.mkdir()
    (login / "User Local.env").write_text(
        "DB_SERVER=main-server\nDB_NAME=MAIN_DB\nDB_USER=main-user\nDB_PASS=main-pass\n",
        encoding="utf-8",
    )
    (login / "UserSources.env").write_text(
        "DB_SERVER=sources-server\nDB_NAME=SOURCES_DB\nDB_USER=sources-user\nDB_PASS=sources-pass\n",
        encoding="utf-8",
    )

    script = "\n".join(
        [
            "import os",
            "for key in ('DB_SERVER', 'DB_NAME', 'DB_USER', 'DB_PASS'):",
            "    os.environ.pop(key, None)",
            "import scrava_core.db.legacy",
            "import scrava_core.db.sources as sources",
            "print(sources._connection_string())",
        ]
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(REPO_ROOT), env.get("PYTHONPATH")) if part
    )
    env["SCRAVA_HOME"] = str(tmp_path)

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert result.returncode == 0, result.stderr
    assert "DATABASE=SOURCES_DB" in result.stdout, result.stdout
    assert "MAIN_DB" not in result.stdout


def test_to_db_param_turns_nan_and_inf_into_null():
    import numpy as np
    import pandas as pd

    assert sources._to_db_param(float("nan")) is None
    assert sources._to_db_param(float("inf")) is None
    assert sources._to_db_param(float("-inf")) is None
    assert sources._to_db_param(np.nan) is None
    assert sources._to_db_param(pd.NaT) is None
    assert sources._to_db_param(pd.NA) is None
    assert sources._to_db_param(None) is None
    assert sources._to_db_param("abc") == "abc"
    assert sources._to_db_param(1.5) == 1.5
    value = sources._to_db_param(np.int64(30712345678))
    assert value == 30712345678 and type(value) is int


def test_insert_new_data_validated_sends_null_for_empty_cells(monkeypatch):
    """Empty numeric cells (NaN) must reach pyodbc as None, not NaN (error 22003)."""
    import numpy as np
    import pandas as pd

    sent_rows = []

    class FakeCursor:
        fast_executemany = False

        def execute(self, *args, **kwargs):
            return None

        def executemany(self, query, rows):
            sent_rows.extend(rows)

        def close(self):
            return None

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def commit(self):
            return None

        def close(self):
            return None

    monkeypatch.setattr(sources, "get_connection", lambda: FakeConn())

    df = pd.DataFrame(
        {
            "Texto": ["a", None],
            "Monto": [1.5, np.nan],
            "Infinito": [np.inf, 2.0],
        }
    )
    sources.insert_new_data_validated(df, "Tabla", "SYS1", "user@example.com")

    assert sent_rows == [("a", 1.5, None, "SYS1"), (None, None, 2.0, "SYS1")]
