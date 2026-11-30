"""Contract tests for the core ScravaLink (NetSuite) integration.

The implementation lives in ``scrava_core.integrations.netsuite``.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
NETSUITE_DIR = REPO_ROOT / "scrava_core" / "integrations" / "netsuite"

CONSTRUCTOR = importlib.import_module(
    "scrava_core.integrations.netsuite.query_constructor"
)
MIRROR = importlib.import_module("scrava_core.integrations.netsuite.mirror")
UPDATER = importlib.import_module("scrava_core.integrations.netsuite.updater")


def test_core_netsuite_exposes_scravalink_api():
    for name in (
        "ConstructQuery",
        "DisassembleQuery",
        "InitializeOtherQuery",
        "SaveQueryToFile",
        "upsert_query_constructor",
    ):
        assert callable(getattr(CONSTRUCTOR, name)), name

    for name in (
        "get_connection",
        "get_netsuite_data",
        "select_data_from_scravalink_table",
        "upsert_from_staging_to_main",
        "sync_mirror_schema",
        "ensure_index_on_table",
    ):
        assert callable(getattr(MIRROR, name)), name

    assert callable(UPDATER.run_update_job)
    assert callable(UPDATER.run_scheduler_forever)


def test_integration_package_exposes_the_public_client_api():
    package = importlib.import_module("scrava_core.integrations.netsuite")
    client = importlib.import_module("scrava_core.integrations.netsuite.client")

    assert package.get_connection is client.get_connection
    assert package.NetSuiteError is client.NetSuiteError
    assert set(package.__all__) >= {
        "CREDENTIALS_FILE",
        "NetSuiteError",
        "get_connection",
        "get_netsuite_data_with_query",
    }

    integrations = importlib.import_module("scrava_core.integrations")
    assert set(integrations.__all__) >= {"netsuite", "mercadolibre"}


def test_dead_query_constructor_functions_are_gone():
    assert not hasattr(CONSTRUCTOR, "GetTransactionsMainQuery")
    assert not hasattr(CONSTRUCTOR, "InitializeQuery")

    source = (NETSUITE_DIR / "query_constructor.py").read_text(encoding="utf-8")
    assert "GetTransactionsMainQuery" not in source
    assert "InitializeQuery" not in source
    assert "RebatesQueries" not in source


def test_credentials_and_engine_paths_come_from_runtime(tmp_path, monkeypatch):
    with monkeypatch.context() as context:
        context.setenv("SCRAVA_HOME", str(tmp_path))

        netsuite_env, link_env = MIRROR.get_credentials_paths()

        assert netsuite_env == tmp_path / "LoginDB" / "NetSuiteCredentials.env"
        assert link_env == tmp_path / "LoginDB" / "NetsuiteLink.env"

    source = (NETSUITE_DIR / "mirror.py").read_text(encoding="utf-8")
    assert "Path(__file__).resolve().parents" not in source


def test_core_netsuite_import_does_not_connect():
    script = "\n".join(
        [
            "import pyodbc",
            "",
            "def _blocked(*args, **kwargs):",
            "    raise RuntimeError('pyodbc.connect called while importing')",
            "",
            "pyodbc.connect = _blocked",
            "import scrava_core.integrations.netsuite.query_constructor",
            "import scrava_core.integrations.netsuite.mirror",
            "import scrava_core.integrations.netsuite.updater",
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
        "Importing the core NetSuite integration must not open a database "
        f"connection.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def test_load_dotenv_reads_credentials_without_touching_environ(tmp_path, monkeypatch):
    from scrava_core.integrations.netsuite import mirror

    env_file = tmp_path / "link.env"
    env_file.write_text(
        "DB_SERVER=link-server\nDB_NAME=link-db\nDB_USER=u\nDB_PASS=p\n",
        encoding="utf-8",
    )
    for name in ("DB_SERVER", "DB_NAME", "DB_USER", "DB_PASS"):
        monkeypatch.delenv(name, raising=False)

    assert mirror.LoadDotEnv(env_file, "SQLserver") == (
        "link-server",
        "link-db",
        "u",
        "p",
    )
    for name in ("DB_SERVER", "DB_NAME", "DB_USER", "DB_PASS"):
        assert name not in os.environ
