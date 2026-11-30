"""Core contract for the intermediate staging engine.

Importing the core module reads the credentials file but never opens a
connection; the connection guard runs in an isolated subprocess.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd

import scrava_core.db.intermediate as intermediate

REPO_ROOT = Path(__file__).resolve().parents[2]
INTERMEDIATE_MODULE = REPO_ROOT / "scrava_core" / "db" / "intermediate.py"

PUBLIC_API = (
    "get_connection",
    "select",
    "get_primary_key",
    "save",
    "delete",
    "execute_custom_query",
    "table_exists",
    "get_staging_table_name",
    "ensure_columns",
    "create_and_load",
    "create_and_load_children",
    "upsert",
    "list_writable_schemas",
    "list_user_schemas",
    "credentials_path",
)


class _TopLevelCallVisitor(ast.NodeVisitor):
    """Collect calls that would run at import time."""

    def __init__(self) -> None:
        self.calls: list[ast.Call] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return None

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return None

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        return None

    def visit_Call(self, node: ast.Call) -> None:
        self.calls.append(node)
        self.generic_visit(node)


def _import_time_calls(path: Path) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    visitor = _TopLevelCallVisitor()
    for statement in tree.body:
        visitor.visit(statement)
    return visitor.calls


# ---------------------------------------------------------------------------
# Module contract
# ---------------------------------------------------------------------------


def test_public_api_and_constants_exist():
    for name in PUBLIC_API:
        assert callable(getattr(intermediate, name)), f"core lost {name}"

    assert intermediate.STAGING_SUFFIX == "_stagging"
    assert intermediate.LOCK_TIMEOUT_MS == 15000
    assert intermediate.SOFT_DELETE_COLUMNS == ("IS_ACTIVE", "LAST_SEEN_AT")
    assert isinstance(intermediate.PANDAS_TO_SQL_TYPES, dict)


def test_core_module_keeps_the_private_helpers():
    for name in PUBLIC_API:
        assert callable(getattr(intermediate, name)), name

    # Los helpers privados siguen disponibles para los tests existentes.
    assert callable(intermediate._coerce_series)


def test_staging_name_and_value_normalization_are_unchanged():
    assert intermediate.get_staging_table_name("Products") == "Products_stagging"

    values = intermediate._coerce_series(pd.Series(["1234,56"]), "decimal")

    assert float(values.iloc[0]) == 1234.56


# ---------------------------------------------------------------------------
# Runtime paths
# ---------------------------------------------------------------------------


def test_credentials_path_uses_the_runtime_credentials_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("SCRAVA_HOME", str(tmp_path))

    expected = tmp_path / "LoginDB" / "NetsuiteIntermediateDB.env"

    assert intermediate.credentials_path() == expected


def test_module_dotenv_path_points_to_the_runtime_file():
    assert intermediate.dotenv_path.name == "NetsuiteIntermediateDB.env"
    assert intermediate.dotenv_path.parent.name == "LoginDB"
    assert intermediate.dotenv_path == intermediate.credentials_path()


# ---------------------------------------------------------------------------
# Import-time safety
# ---------------------------------------------------------------------------


def test_no_import_time_pyodbc_connect_in_the_ast():
    connections = [
        call
        for call in _import_time_calls(INTERMEDIATE_MODULE)
        if isinstance(call.func, ast.Attribute)
        and call.func.attr == "connect"
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "pyodbc"
    ]

    assert not connections, (
        "scrava_core/db/intermediate.py must not call pyodbc.connect at import "
        f"time (lines: {[call.lineno for call in connections]})."
    )


def test_import_does_not_connect_and_process_env_wins():
    script = "\n".join(
        [
            "import pyodbc",
            "",
            "def _blocked(*args, **kwargs):",
            "    raise RuntimeError('pyodbc.connect called at import time')",
            "",
            "pyodbc.connect = _blocked",
            "import scrava_core.db.intermediate as intermediate",
            "assert intermediate.server == 'sentinel-server', intermediate.server",
        ]
    )

    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(REPO_ROOT), env.get("PYTHONPATH")) if part
    )
    env.pop("SCRAVA_HOME", None)
    env["DB_SERVER"] = "sentinel-server"

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )

    assert result.returncode == 0, (
        "Importing scrava_core.db.intermediate must not connect and must not "
        f"override process environment variables.\nstdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
