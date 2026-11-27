"""Typed configuration for a Scrava deployment.

Configuration lives in ``config/scrava.toml`` under the app root and is read with
the standard library :mod:`tomllib` parser. Only configuration values are handled
here: secrets stay in ``LoginDB`` environment files and ``.env`` files, which
the core never reads.

Missing files are not an error. The loader falls back to neutral core defaults
so a fresh deployment can start and later be customised.

Typical layout::

    [app]
    name = "Scrava"
    environment = "local"
    profile_package = "scrava_profile"

    [paths]
    credentials_dir = "LoginDB"

    [auth]
    users_table = "Usuarios"

    [roles]
    Admin = 100

    [notifications]
    default_recipients = []

    [branding]
    name = "Scrava"

    [integrations.netsuite]
    enabled = true

    [services.scheduler]
    command = ["python", "-m", "scrava_core.cli", "scheduler"]
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scrava_core.runtime import AppRuntime, resolve_runtime

__all__ = [
    "ConfigError",
    "PathsConfig",
    "AuthConfig",
    "NotificationConfig",
    "BrandingConfig",
    "IntegrationConfig",
    "ServiceConfig",
    "AppConfig",
    "load_config",
]

DEFAULT_ROLES: dict[str, int] = {
    "Admin": 100,
    "SuperUser": 90,
    "Lead": 80,
    "SectorHead": 75,
    "Analist": 70,
    "Back": 60,
    "User": 1,
}

_DEFAULT_USERS_TABLE = "Usuarios"
_DEFAULT_EMAIL_COLUMN = "userMail"
_DEFAULT_PASSWORD_COLUMN = "PasswordHash"
_DEFAULT_NAME_COLUMN = "Usuario"
_DEFAULT_ROLE_COLUMN = "RolUsuario"


class ConfigError(Exception):
    """Raised when configuration values are unreadable or invalid."""


@dataclass(frozen=True)
class PathsConfig:
    """Deployment paths, resolved to absolute values."""

    credentials_dir: Path
    data_dir: Path
    logs_dir: Path
    queries_dir: Path
    engine_queries_dir: Path
    assets_dir: Path


@dataclass(frozen=True)
class AuthConfig:
    """Authentication backend and user table mapping."""

    provider: str = "sqlserver"
    connection: str = "main"
    users_table: str = _DEFAULT_USERS_TABLE
    email_column: str = _DEFAULT_EMAIL_COLUMN
    password_column: str = _DEFAULT_PASSWORD_COLUMN
    name_column: str = _DEFAULT_NAME_COLUMN
    role_column: str = _DEFAULT_ROLE_COLUMN
    allowed_email_domains: tuple[str, ...] = ()
    allow_self_registration: bool = False
    default_role: str = "User"


@dataclass(frozen=True)
class NotificationConfig:
    """SMTP transport and default recipients."""

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_use_tls: bool = True
    sender: str = ""
    subject_prefix: str = "[Scrava]"
    default_recipients: tuple[str, ...] = ()
    always_cc: tuple[str, ...] = ()


@dataclass(frozen=True)
class BrandingConfig:
    """Neutral application branding, overridden by profiles."""

    name: str = "Scrava"
    logo: str = ""
    page_title: str = "Scrava"
    primary_color: str = "#2F5D8C"
    background_color: str = "#FFFFFF"
    secondary_background_color: str = "#F2F5F9"
    text_color: str = "#1F2933"
    shadow_color: str = "#E2E8F0"
    form_glow_color: str = "#E2E8F0"
    tab_background_color: str = ""
    tab_selected_background_color: str = ""


@dataclass(frozen=True)
class IntegrationConfig:
    """Optional integration toggle plus free-form options."""

    enabled: bool = True
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ServiceConfig:
    """A supervised background service declared by the deployment."""

    command: list[str] = field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    health: dict[str, Any] | None = None
    enabled: bool = True


@dataclass(frozen=True)
class AppConfig:
    """Complete, validated configuration for one deployment."""

    app_name: str
    environment: str
    paths: PathsConfig
    auth: AuthConfig
    roles: dict[str, int]
    notifications: NotificationConfig
    branding: BrandingConfig
    integrations: dict[str, IntegrationConfig]
    services: dict[str, ServiceConfig]
    profile_package: str = "scrava_profile"


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _invalid(key: str, expected: str, value: Any) -> ConfigError:
    return ConfigError(
        f"Invalid configuration at '{key}': expected {expected}, "
        f"got {type(value).__name__}"
    )


class _Section:
    """Typed accessors over one TOML table.

    Keys are looked up without their section prefix, while error messages use
    the fully qualified name (for example ``auth.users_table``) so operators
    can locate the offending value.
    """

    def __init__(self, name: str, data: dict[str, Any]) -> None:
        self.name = name
        self.data = data

    def _key(self, key: str) -> str:
        return f"{self.name}.{key}" if self.name else key

    def string(self, key: str, default: str) -> str:
        value = self.data.get(key, default)
        if not isinstance(value, str):
            raise _invalid(self._key(key), "a string", value)
        return value

    def integer(self, key: str, default: int) -> int:
        value = self.data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise _invalid(self._key(key), "an integer", value)
        return value

    def boolean(self, key: str, default: bool) -> bool:
        value = self.data.get(key, default)
        if not isinstance(value, bool):
            raise _invalid(self._key(key), "a boolean", value)
        return value

    def string_list(self, key: str) -> tuple[str, ...]:
        value = self.data.get(key, [])
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in value
        ):
            raise _invalid(self._key(key), "a list of strings", value)
        return tuple(value)

    def string_dict(self, key: str) -> dict[str, str]:
        value = self.data.get(key, {})
        if not isinstance(value, dict) or any(
            not isinstance(item, str) for item in value.values()
        ):
            raise _invalid(self._key(key), "a table of string values", value)
        return dict(value)

    def path(self, key: str, default: Path, app_root: Path) -> Path:
        value = self.data.get(key)
        if value is None:
            return default
        if not isinstance(value, str):
            raise _invalid(self._key(key), "a string path", value)

        path = Path(value).expanduser()
        if not path.is_absolute():
            path = app_root / path
        return path.resolve()

    def subtable(self, key: str) -> dict[str, Any]:
        value = self.data.get(key, {})
        if not isinstance(value, dict):
            raise _invalid(self._key(key), "a table", value)
        return value


def _section(data: dict[str, Any], name: str) -> _Section:
    return _Section(name, _Section("", data).subtable(name))


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------


def _build_paths(data: dict[str, Any], runtime: AppRuntime) -> PathsConfig:
    section = _section(data, "paths")
    root = runtime.app_root

    return PathsConfig(
        credentials_dir=section.path(
            "credentials_dir", runtime.credentials_dir, root
        ),
        data_dir=section.path("data_dir", runtime.data_dir, root),
        logs_dir=section.path("logs_dir", runtime.logs_dir, root),
        queries_dir=section.path("queries_dir", runtime.queries_dir, root),
        engine_queries_dir=section.path(
            "engine_queries_dir", runtime.engine_queries_dir, root
        ),
        assets_dir=section.path("assets_dir", runtime.assets_dir, root),
    )


def _build_auth(data: dict[str, Any]) -> AuthConfig:
    section = _section(data, "auth")

    return AuthConfig(
        provider=section.string("provider", "sqlserver"),
        connection=section.string("connection", "main"),
        users_table=section.string("users_table", _DEFAULT_USERS_TABLE),
        email_column=section.string("email_column", _DEFAULT_EMAIL_COLUMN),
        password_column=section.string(
            "password_column", _DEFAULT_PASSWORD_COLUMN
        ),
        name_column=section.string("name_column", _DEFAULT_NAME_COLUMN),
        role_column=section.string("role_column", _DEFAULT_ROLE_COLUMN),
        allowed_email_domains=section.string_list("allowed_email_domains"),
        allow_self_registration=section.boolean(
            "allow_self_registration", False
        ),
        default_role=section.string("default_role", "User"),
    )


def _build_roles(data: dict[str, Any]) -> dict[str, int]:
    section = _section(data, "roles")
    roles: dict[str, int] = {}

    for name, level in section.data.items():
        if isinstance(level, bool) or not isinstance(level, int):
            raise _invalid(section._key(name), "an integer", level)
        roles[name] = level

    return roles or dict(DEFAULT_ROLES)


def _build_notifications(data: dict[str, Any]) -> NotificationConfig:
    section = _section(data, "notifications")

    return NotificationConfig(
        smtp_host=section.string("smtp_host", ""),
        smtp_port=section.integer("smtp_port", 587),
        smtp_use_tls=section.boolean("smtp_use_tls", True),
        sender=section.string("sender", ""),
        subject_prefix=section.string("subject_prefix", "[Scrava]"),
        default_recipients=section.string_list("default_recipients"),
        always_cc=section.string_list("always_cc"),
    )


def _build_branding(data: dict[str, Any]) -> BrandingConfig:
    section = _section(data, "branding")
    defaults = BrandingConfig()

    return BrandingConfig(
        name=section.string("name", defaults.name),
        logo=section.string("logo", defaults.logo),
        page_title=section.string("page_title", defaults.page_title),
        primary_color=section.string("primary_color", defaults.primary_color),
        background_color=section.string(
            "background_color", defaults.background_color
        ),
        secondary_background_color=section.string(
            "secondary_background_color", defaults.secondary_background_color
        ),
        text_color=section.string("text_color", defaults.text_color),
        shadow_color=section.string("shadow_color", defaults.shadow_color),
        form_glow_color=section.string(
            "form_glow_color", defaults.form_glow_color
        ),
        tab_background_color=section.string(
            "tab_background_color", defaults.tab_background_color
        ),
        tab_selected_background_color=section.string(
            "tab_selected_background_color",
            defaults.tab_selected_background_color,
        ),
    )


def _build_integrations(
    data: dict[str, Any],
) -> dict[str, IntegrationConfig]:
    section = _section(data, "integrations")
    integrations: dict[str, IntegrationConfig] = {}

    for name, value in section.data.items():
        key = section._key(name)
        if not isinstance(value, dict):
            raise _invalid(key, "a table", value)

        enabled = value.get("enabled", True)
        if not isinstance(enabled, bool):
            raise _invalid(f"{key}.enabled", "a boolean", enabled)

        options = {
            option: option_value
            for option, option_value in value.items()
            if option != "enabled"
        }
        integrations[name] = IntegrationConfig(enabled=enabled, options=options)

    return integrations


def _build_services(data: dict[str, Any]) -> dict[str, ServiceConfig]:
    section = _section(data, "services")
    services: dict[str, ServiceConfig] = {}

    for name, value in section.data.items():
        key = section._key(name)
        if not isinstance(value, dict):
            raise _invalid(key, "a table", value)

        service = _Section(key, value)

        command = value.get("command", [])
        if not isinstance(command, list) or any(
            not isinstance(part, str) for part in command
        ):
            raise _invalid(f"{key}.command", "a list of strings", command)

        cwd = value.get("cwd")
        if cwd is not None and not isinstance(cwd, str):
            raise _invalid(f"{key}.cwd", "a string", cwd)

        health = value.get("health")
        if health is not None and not isinstance(health, dict):
            raise _invalid(f"{key}.health", "a table", health)

        services[name] = ServiceConfig(
            command=list(command),
            cwd=cwd,
            env=service.string_dict("env"),
            health=health,
            enabled=service.boolean("enabled", True),
        )

    return services


# ---------------------------------------------------------------------------
# Public loader
# ---------------------------------------------------------------------------


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if not path.is_file():
        raise ConfigError(f"Configuration path is not a file: '{path}'")

    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            f"Cannot parse configuration file '{path}': {exc}"
        ) from exc
    except OSError as exc:
        raise ConfigError(
            f"Cannot read configuration file '{path}': {exc}"
        ) from exc


def load_config(
    path: str | Path | None = None,
    app_root: str | Path | None = None,
) -> AppConfig:
    """Load and validate ``scrava.toml``.

    ``path`` wins over the default ``<app_root>/config/scrava.toml``. ``app_root`` is
    resolved through :func:`scrava_core.runtime.resolve_runtime`, so the
    ``SCRAVA_HOME`` environment variable and the current directory are honoured
    in that order when no explicit root is given.

    Unknown top-level sections are ignored so newer configuration files remain
    readable by older cores. Unknown keys inside a known section are ignored as
    well; known keys are strictly type-checked.
    """
    runtime = resolve_runtime(app_root=app_root, config_path=path)
    data = _read_toml(runtime.config_path)
    app_section = _section(data, "app")

    return AppConfig(
        app_name=app_section.string("name", "Scrava"),
        environment=app_section.string("environment", "local"),
        paths=_build_paths(data, runtime),
        auth=_build_auth(data),
        roles=_build_roles(data),
        notifications=_build_notifications(data),
        branding=_build_branding(data),
        integrations=_build_integrations(data),
        services=_build_services(data),
        profile_package=app_section.string(
            "profile_package", "scrava_profile"
        ),
    )
