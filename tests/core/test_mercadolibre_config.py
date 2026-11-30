"""Unit tests for the Mercado Libre account configuration.

The core ships without Mercado Libre accounts: they are declared under
``[integrations.mercadolibre]`` of the deployment ``scrava.toml``. Every test
builds a scratch deployment under ``tmp_path`` so the assertions do not depend
on a profile repository.
"""

from __future__ import annotations

import contextlib
import importlib
from pathlib import Path

import pytest

import scrava_core.integrations.mercadolibre.config as meli_config

EXPECTED_ACCOUNTS = {
    "HP": ("HP_CLIENT_ID", "HP_CLIENT_SECRET", "HP_REFRESH_TOKEN"),
    "DMAKER": ("DMAKER_CLIENT_ID", "DMAKER_CLIENT_SECRET", "DMAKER_REFRESH_TOKEN"),
}

DEPLOYMENT_CONFIG = """\
[integrations.mercadolibre]
enabled = true
default_account = "HP"
accounts = { HP = ["HP_CLIENT_ID", "HP_CLIENT_SECRET", "HP_REFRESH_TOKEN"], DMAKER = ["DMAKER_CLIENT_ID", "DMAKER_CLIENT_SECRET", "DMAKER_REFRESH_TOKEN"] }
"""


def _write_deployment(root: Path, *, accounts: bool = True) -> None:
    config_dir = root / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    source = DEPLOYMENT_CONFIG if accounts else ""
    (config_dir / "scrava.toml").write_text(source, encoding="utf-8")


@contextlib.contextmanager
def _deployment(tmp_path: Path, monkeypatch, *, accounts: bool = True):
    """Reload the module against a scratch deployment and restore it afterwards."""
    _write_deployment(tmp_path, accounts=accounts)
    with monkeypatch.context() as context:
        context.setenv("SCRAVA_HOME", str(tmp_path))
        importlib.reload(meli_config)
        yield
    importlib.reload(meli_config)


def test_accounts_come_from_deployment_config(tmp_path, monkeypatch):
    with _deployment(tmp_path, monkeypatch):
        assert meli_config.ACCOUNTS == EXPECTED_ACCOUNTS
        assert meli_config.DEFAULT_ACCOUNT == "HP"


def test_available_accounts_and_normalization(tmp_path, monkeypatch):
    with _deployment(tmp_path, monkeypatch):
        assert meli_config.available_accounts() == ["DMAKER", "HP"]
        assert meli_config.normalize_account("hp") == "HP"
        assert meli_config.normalize_account("Dmaker") == "DMAKER"


def test_account_env_vars(tmp_path, monkeypatch):
    with _deployment(tmp_path, monkeypatch):
        assert meli_config.account_env_vars("hp") == EXPECTED_ACCOUNTS["HP"]
        assert meli_config.account_env_vars("DMAKER") == EXPECTED_ACCOUNTS["DMAKER"]


def test_missing_account_raises_clear_error(tmp_path, monkeypatch):
    with _deployment(tmp_path, monkeypatch):
        with pytest.raises(ValueError, match="cuenta de Mercado Libre"):
            meli_config.normalize_account(None)
        with pytest.raises(ValueError, match="cuenta de Mercado Libre"):
            meli_config.normalize_account("")


def test_unknown_account_lists_available_accounts(tmp_path, monkeypatch):
    with _deployment(tmp_path, monkeypatch):
        with pytest.raises(ValueError, match="Desconocida|conocida"):
            meli_config.normalize_account("OTRA")


def test_empty_config_has_no_accounts(tmp_path, monkeypatch):
    with _deployment(tmp_path, monkeypatch, accounts=False):
        assert meli_config.ACCOUNTS == {}
        assert meli_config.DEFAULT_ACCOUNT is None
        with pytest.raises(ValueError, match="scrava.toml"):
            meli_config.normalize_account(None)

    # The core default configuration declares no accounts either.
    assert meli_config.ACCOUNTS == {}
    assert meli_config.DEFAULT_ACCOUNT is None
