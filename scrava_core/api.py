"""Public API of the Scrava core.

Profiles should depend only on this module::

    from scrava_core.api import ConnectionManager, load_config, resolve_runtime

Internal modules are implementation details and may move between minor
versions. Everything listed in :data:`__all__` is part of the public contract;
importing this module has no side effects (no database connection, no
Streamlit runtime and no configuration file is read).
"""

from __future__ import annotations

from scrava_core import __version__
from scrava_core.auth import (
    AuthError,
    AuthProvider,
    AuthService,
    EmailDomainNotAllowed,
    InvalidCredentials,
    SqlServerAuthProvider,
    User,
    UserAlreadyExists,
    UserNotFound,
    hash_password,
    verify_password,
)
from scrava_core.config import AppConfig, ConfigError, load_config
from scrava_core.db import (
    ConnectionConfig,
    ConnectionManager,
    Migration,
    applied_versions,
    apply_migrations,
    baseline_existing_schema,
    build_connection_string,
    discover_migrations,
    ensure_schema_migrations,
    load_connections,
    mask_connection_string,
    masked_connection_string,
)
from scrava_core.events import (
    event_bus,
    get_project_notification_events,
    notificable,
    register_notification_listeners,
    reload_notification_listeners,
)
from scrava_core.integrations import netsuite
from scrava_core.logging import configure_logging
from scrava_core.navigation import (
    LOGIN_SESSION_KEYS,
    clear_page_state,
    consume_login_transition,
    get_current_page,
    get_last_rendered_page,
    initialize_session,
    mark_login_transition,
    set_last_rendered_page,
    set_page,
)
from scrava_core.notifications import (
    crear_tabla_notificaciones,
    enviar_correo_sistema,
    get_notifications,
    send_to_default_recipients,
)
from scrava_core.profile import (
    ProfileError,
    ProfileManifest,
    load_profile,
    profile_package_dir,
    resolve_profile_path,
    validate_profile,
)
from scrava_core.recipes import store, transform
from scrava_core.registry import (
    OperationRegistryError,
    OperationSpec,
    PageRegistryError,
    PageSpec,
    discover_operations,
    discover_operations_from_modules,
    discover_pages,
    discover_pages_from_modules,
    get_operation,
    pages_for_level,
    resolve_page_id,
)
from scrava_core.runtime import AppRuntime, ensure_directories, resolve_runtime
from scrava_core.ui import apply_theme, build_theme_css, get_theme_colors, logo_data_uri
from scrava_core.validation import is_valid_table_name, validate_csv

__all__ = [
    # Foundation: version, runtime, configuration and logging.
    "__version__",
    "AppConfig",
    "AppRuntime",
    "ConfigError",
    "configure_logging",
    "ensure_directories",
    "load_config",
    "resolve_runtime",
    # Profile manifests.
    "load_profile",
    "ProfileError",
    "ProfileManifest",
    "profile_package_dir",
    "resolve_profile_path",
    "validate_profile",
    # Page and operation registries.
    "discover_operations",
    "discover_operations_from_modules",
    "discover_pages",
    "discover_pages_from_modules",
    "get_operation",
    "OperationRegistryError",
    "OperationSpec",
    "PageRegistryError",
    "pages_for_level",
    "PageSpec",
    "resolve_page_id",
    # Navigation and session state.
    "clear_page_state",
    "consume_login_transition",
    "get_current_page",
    "get_last_rendered_page",
    "initialize_session",
    "LOGIN_SESSION_KEYS",
    "mark_login_transition",
    "set_last_rendered_page",
    "set_page",
    # UI and theme.
    "apply_theme",
    "build_theme_css",
    "get_theme_colors",
    "logo_data_uri",
    # Database connections and migrations.
    "applied_versions",
    "apply_migrations",
    "baseline_existing_schema",
    "build_connection_string",
    "ConnectionConfig",
    "ConnectionManager",
    "discover_migrations",
    "ensure_schema_migrations",
    "load_connections",
    "mask_connection_string",
    "masked_connection_string",
    "Migration",
    # Authentication and users.
    "AuthError",
    "AuthProvider",
    "AuthService",
    "EmailDomainNotAllowed",
    "hash_password",
    "InvalidCredentials",
    "SqlServerAuthProvider",
    "User",
    "UserAlreadyExists",
    "UserNotFound",
    "verify_password",
    # Events and notifications.
    "crear_tabla_notificaciones",
    "enviar_correo_sistema",
    "event_bus",
    "get_notifications",
    "get_project_notification_events",
    "notificable",
    "register_notification_listeners",
    "reload_notification_listeners",
    "send_to_default_recipients",
    # Ingestion recipes.
    "store",
    "transform",
    # Validation helpers.
    "is_valid_table_name",
    "validate_csv",
    # Integrations.
    "netsuite",
]
