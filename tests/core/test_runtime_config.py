"""Tests for the core runtime and configuration foundation.

These tests are pure unit tests: no database, no Streamlit and no network.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

import scrava_core
from scrava_core import api
from scrava_core.config import (
    AppConfig,
    AuthConfig,
    BrandingConfig,
    ConfigError,
    IntegrationConfig,
    NotificationConfig,
    PathsConfig,
    ServiceConfig,
    load_config,
)
from scrava_core.runtime import AppRuntime, ensure_directories, resolve_runtime

EXAMPLE_CONFIG = """
[app]
name = "Bench"
environment = "staging"

[paths]
data_dir = "var/data"
queries_dir = "sql/queries"

[auth]
provider = "sqlserver"
connection = "sources"
users_table = "Users"
email_column = "Mail"
password_column = "Hash"
name_column = "Name"
role_column = "Role"
allowed_email_domains = ["example.com"]
allow_self_registration = true

[roles]
Admin = 100
Viewer = 10

[notifications]
smtp_host = "smtp.example.com"
smtp_port = 2525
smtp_use_tls = false
sender = "reports@example.com"
subject_prefix = "[Bench]"
default_recipients = ["ops@example.com"]
always_cc = ["audit@example.com"]

[branding]
name = "Bench BI"
logo = "assets/logo.png"
page_title = "Bench"
primary_color = "#111111"
background_color = "#222222"
secondary_background_color = "#333333"
text_color = "#EEEEEE"

[integrations.demo]
enabled = true
default_account = "ACC"

[services.scheduler]
command = ["python", "-m", "demo"]
cwd = "services"
env = { MODE = "worker" }
enabled = false

[services.scheduler.health]
type = "http"
url = "http://127.0.0.1:8080/health"

[unknown_section]
anything = "ignored"
"""


def test_default_runtime_paths(tmp_path: Path) -> None:
    runtime = resolve_runtime(app_root=tmp_path)

    assert isinstance(runtime, AppRuntime)
    assert runtime.app_root == tmp_path.resolve()
    assert runtime.config_path == tmp_path / "config" / "scrava.toml"
    assert runtime.credentials_dir == tmp_path / "LoginDB"
    assert runtime.data_dir == tmp_path / "Data"
    assert runtime.logs_dir == tmp_path / "Data" / "logs"
    assert runtime.queries_dir == tmp_path / "Queries"
    assert runtime.engine_queries_dir == tmp_path / "Queries" / "EngineQueries"
    assert runtime.assets_dir == tmp_path / "assets"


def test_runtime_uses_scrava_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "deployment"
    home.mkdir()
    monkeypatch.setenv("SCRAVA_HOME", str(home))

    runtime = resolve_runtime()

    assert runtime.app_root == home.resolve()
    assert runtime.config_path == home / "config" / "scrava.toml"
    assert runtime.data_dir == home / "Data"


def test_explicit_app_root_wins_over_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from_env = tmp_path / "from-env"
    explicit = tmp_path / "explicit"
    monkeypatch.setenv("SCRAVA_HOME", str(from_env))

    runtime = resolve_runtime(app_root=explicit)

    assert runtime.app_root == explicit.resolve()
    assert runtime.app_root != from_env


def test_relative_config_path_resolves_against_app_root(tmp_path: Path) -> None:
    runtime = resolve_runtime(
        app_root=tmp_path, config_path="config/scrava.toml"
    )

    assert runtime.config_path == tmp_path / "config" / "scrava.toml"


def test_load_config_defaults_when_file_is_missing(tmp_path: Path) -> None:
    config = load_config(app_root=tmp_path)

    assert isinstance(config, AppConfig)
    assert config.app_name == "Scrava"
    assert config.environment == "local"

    assert isinstance(config.paths, PathsConfig)
    assert config.paths.data_dir == tmp_path / "Data"
    assert config.paths.logs_dir == tmp_path / "Data" / "logs"
    assert config.paths.assets_dir == tmp_path / "assets"
    assert config.paths.engine_queries_dir == (
        tmp_path / "Queries" / "EngineQueries"
    )

    assert isinstance(config.auth, AuthConfig)
    assert config.auth.users_table == "Usuarios"
    assert config.auth.email_column == "userMail"
    assert config.auth.password_column == "PasswordHash"
    assert config.auth.name_column == "Usuario"
    assert config.auth.role_column == "RolUsuario"
    assert config.auth.allowed_email_domains == ()
    assert config.auth.allow_self_registration is False

    assert config.roles == {
        "Admin": 100,
        "SuperUser": 90,
        "Lead": 80,
        "SectorHead": 75,
        "Analist": 70,
        "Back": 60,
        "User": 1,
    }

    assert isinstance(config.notifications, NotificationConfig)
    assert config.notifications.default_recipients == ()
    assert config.notifications.always_cc == ()

    assert isinstance(config.branding, BrandingConfig)
    assert config.branding.name == "Scrava"
    assert config.branding.page_title == "Scrava"

    assert config.integrations == {}
    assert config.services == {}


def test_load_config_reads_toml(tmp_path: Path) -> None:
    config_file = tmp_path / "config" / "scrava.toml"
    config_file.parent.mkdir()
    config_file.write_text(EXAMPLE_CONFIG, encoding="utf-8")

    config = load_config(app_root=tmp_path)

    assert config.app_name == "Bench"
    assert config.environment == "staging"

    assert config.paths.data_dir == tmp_path / "var" / "data"
    assert config.paths.queries_dir == tmp_path / "sql" / "queries"
    assert config.paths.logs_dir == tmp_path / "Data" / "logs"
    assert config.paths.assets_dir == tmp_path / "assets"

    assert config.auth.provider == "sqlserver"
    assert config.auth.connection == "sources"
    assert config.auth.users_table == "Users"
    assert config.auth.email_column == "Mail"
    assert config.auth.password_column == "Hash"
    assert config.auth.name_column == "Name"
    assert config.auth.role_column == "Role"
    assert config.auth.allowed_email_domains == ("example.com",)
    assert config.auth.allow_self_registration is True

    assert config.roles == {"Admin": 100, "Viewer": 10}

    assert config.notifications.smtp_host == "smtp.example.com"
    assert config.notifications.smtp_port == 2525
    assert config.notifications.smtp_use_tls is False
    assert config.notifications.sender == "reports@example.com"
    assert config.notifications.subject_prefix == "[Bench]"
    assert config.notifications.default_recipients == ("ops@example.com",)
    assert config.notifications.always_cc == ("audit@example.com",)

    assert config.branding.name == "Bench BI"
    assert config.branding.logo == "assets/logo.png"
    assert config.branding.page_title == "Bench"
    assert config.branding.primary_color == "#111111"
    assert config.branding.text_color == "#EEEEEE"

    assert set(config.integrations) == {"demo"}
    integration = config.integrations["demo"]
    assert isinstance(integration, IntegrationConfig)
    assert integration.enabled is True
    assert integration.options == {"default_account": "ACC"}

    assert set(config.services) == {"scheduler"}
    service = config.services["scheduler"]
    assert isinstance(service, ServiceConfig)
    assert service.command == ["python", "-m", "demo"]
    assert service.cwd == "services"
    assert service.env == {"MODE": "worker"}
    assert service.enabled is False
    assert service.health == {
        "type": "http",
        "url": "http://127.0.0.1:8080/health",
    }


def test_load_config_accepts_explicit_relative_path(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "custom.toml").write_text(
        '[app]\nname = "Custom"\n', encoding="utf-8"
    )

    config = load_config(path="config/custom.toml", app_root=tmp_path)

    assert config.app_name == "Custom"


def test_invalid_type_raises_config_error(tmp_path: Path) -> None:
    config_file = tmp_path / "config" / "scrava.toml"
    config_file.parent.mkdir()
    config_file.write_text(
        '[auth]\nallow_self_registration = "yes"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError) as excinfo:
        load_config(app_root=tmp_path)

    assert "allow_self_registration" in str(excinfo.value)


def test_invalid_role_level_raises_config_error(tmp_path: Path) -> None:
    config_file = tmp_path / "config" / "scrava.toml"
    config_file.parent.mkdir()
    config_file.write_text(
        '[roles]\nAdmin = "high"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError) as excinfo:
        load_config(app_root=tmp_path)

    assert "roles.Admin" in str(excinfo.value)


def test_invalid_section_type_raises_config_error(tmp_path: Path) -> None:
    config_file = tmp_path / "config" / "scrava.toml"
    config_file.parent.mkdir()
    config_file.write_text(
        'notifications = "disabled"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError) as excinfo:
        load_config(app_root=tmp_path)

    assert "notifications" in str(excinfo.value)


def test_ensure_directories_creates_expected_dirs(tmp_path: Path) -> None:
    runtime = resolve_runtime(app_root=tmp_path)

    ensure_directories(runtime)

    assert runtime.credentials_dir.is_dir()
    assert runtime.data_dir.is_dir()
    assert runtime.logs_dir.is_dir()
    assert runtime.queries_dir.is_dir()
    assert runtime.engine_queries_dir.is_dir()
    assert runtime.assets_dir.is_dir()
    assert not runtime.config_path.exists()

    # Idempotent.
    ensure_directories(runtime)


def test_api_reexports() -> None:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    declared = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert api.__version__ == scrava_core.__version__ == declared
    assert api.AppRuntime is AppRuntime
    assert api.resolve_runtime is resolve_runtime
    assert api.AppConfig is AppConfig
    assert api.load_config is load_config
    assert api.configure_logging is not None
    assert api.ConfigError is ConfigError
    assert api.ensure_directories is ensure_directories

    # The API keeps growing as core capabilities land. The foundation symbols
    # must always be present, but they are no longer the only public exports.
    expected_foundation = {
        "__version__",
        "AppRuntime",
        "resolve_runtime",
        "ensure_directories",
        "AppConfig",
        "load_config",
        "ConfigError",
        "configure_logging",
    }
    assert expected_foundation <= set(api.__all__)
    assert len(api.__all__) == len(set(api.__all__))
