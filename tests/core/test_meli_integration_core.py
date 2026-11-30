"""Contract tests for the core Mercado Libre integration.

The implementation lives in ``scrava_core.integrations.mercadolibre``.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MELI_DIR = REPO_ROOT / "scrava_core" / "integrations" / "mercadolibre"

CORE = importlib.import_module("scrava_core.integrations.mercadolibre")
CORE_CONFIG = importlib.import_module("scrava_core.integrations.mercadolibre.config")


def test_core_meli_exposes_public_api():
    for name in (
        "MercadoLibreClient",
        "search_publications",
        "get_publication_costs",
        "search_orders",
        "get_product_ads_metrics",
        "available_accounts",
    ):
        assert hasattr(CORE, name), name


def test_package_reexports_the_submodule_functions():
    assert CORE.search_publications is CORE.publications.search_publications
    assert CORE.get_publication_costs is CORE.fees.get_publication_costs
    assert CORE.MercadoLibreClient is CORE.client.MercadoLibreClient


def test_package_attributes_are_the_core_submodules():
    for name in (
        "config",
        "client",
        "auth",
        "publications",
        "products",
        "catalog",
        "fees",
        "orders",
        "ads",
        "frames",
    ):
        assert getattr(CORE, name) is importlib.import_module(
            f"scrava_core.integrations.mercadolibre.{name}"
        ), name


def test_config_paths_come_from_runtime(tmp_path, monkeypatch):
    with monkeypatch.context() as context:
        context.setenv("SCRAVA_HOME", str(tmp_path))
        importlib.reload(CORE_CONFIG)

        assert CORE_CONFIG.PROJECT_ROOT == tmp_path.resolve()
        assert CORE_CONFIG.CREDENTIALS_PATH == tmp_path / "LoginDB" / "Meli_Credentials.env"
        assert CORE_CONFIG.TOKEN_STORE_PATH == tmp_path / "Data" / "meli_tokens.json"

    importlib.reload(CORE_CONFIG)
    from scrava_core.runtime import resolve_runtime

    assert CORE_CONFIG.PROJECT_ROOT == resolve_runtime().app_root


def test_config_has_no_file_based_app_paths():
    source = (MELI_DIR / "config.py").read_text(encoding="utf-8")
    assert "Path(__file__)" not in source


def test_core_meli_import_does_no_network_or_db():
    script = "\n".join(
        [
            "import requests",
            "",
            "def _blocked(*args, **kwargs):",
            "    raise RuntimeError('network/DB call while importing')",
            "",
            "requests.Session.request = _blocked",
            "requests.get = _blocked",
            "requests.post = _blocked",
            "import pyodbc",
            "pyodbc.connect = _blocked",
            "import scrava_core.integrations.mercadolibre",
            "import scrava_core.integrations.mercadolibre.client",
            "import scrava_core.integrations.mercadolibre.auth",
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
        "Importing the core Mercado Libre integration must not perform network "
        f"or database calls.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
