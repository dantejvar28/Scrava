"""Contract tests for the public :mod:`scrava_core.api` surface.

The API module is what profiles are allowed to import. These tests guard the
list of exported names, keep it duplicate-free and verify that importing it
does not drag in Streamlit or pyodbc.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import scrava_core
import scrava_core.api as api
import scrava_core.auth.base as auth_base
import scrava_core.auth.sqlserver as auth_sqlserver
import scrava_core.config as config
import scrava_core.db.connections as db_connections
import scrava_core.db.migrations as db_migrations
import scrava_core.events as events
import scrava_core.integrations.netsuite as netsuite
import scrava_core.logging as logging_module
import scrava_core.navigation as navigation
import scrava_core.notifications as notifications
import scrava_core.profile as profile
import scrava_core.recipes as recipes
import scrava_core.registry.operations as registry_operations
import scrava_core.registry.pages as registry_pages
import scrava_core.runtime as runtime
import scrava_core.ui.theme as theme
import scrava_core.validation as validation

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_all_names_are_strings_and_unique():
    assert all(isinstance(name, str) and name for name in api.__all__)
    assert len(api.__all__) == len(set(api.__all__))


@pytest.mark.parametrize("name", api.__all__)
def test_every_exported_name_is_resolvable(name):
    assert hasattr(api, name), f"scrava_core.api is missing '{name}'"


def test_key_symbols_are_the_expected_objects():
    expected = {
        # Foundation.
        "AppConfig": config.AppConfig,
        "AppRuntime": runtime.AppRuntime,
        "ConfigError": config.ConfigError,
        "configure_logging": logging_module.configure_logging,
        "ensure_directories": runtime.ensure_directories,
        "load_config": config.load_config,
        "resolve_runtime": runtime.resolve_runtime,
        # Profile manifests.
        "load_profile": profile.load_profile,
        "ProfileError": profile.ProfileError,
        "ProfileManifest": profile.ProfileManifest,
        "profile_package_dir": profile.profile_package_dir,
        "resolve_profile_path": profile.resolve_profile_path,
        "validate_profile": profile.validate_profile,
        # Registry.
        "discover_operations": registry_operations.discover_operations,
        "discover_pages": registry_pages.discover_pages,
        "OperationSpec": registry_operations.OperationSpec,
        "PageSpec": registry_pages.PageSpec,
        "resolve_page_id": registry_pages.resolve_page_id,
        # Navigation.
        "LOGIN_SESSION_KEYS": navigation.LOGIN_SESSION_KEYS,
        "initialize_session": navigation.initialize_session,
        "set_page": navigation.set_page,
        # UI theme.
        "apply_theme": theme.apply_theme,
        "build_theme_css": theme.build_theme_css,
        "logo_data_uri": theme.logo_data_uri,
        # Database.
        "ConnectionConfig": db_connections.ConnectionConfig,
        "ConnectionManager": db_connections.ConnectionManager,
        "apply_migrations": db_migrations.apply_migrations,
        "Migration": db_migrations.Migration,
        # Auth.
        "AuthService": auth_base.AuthService,
        "SqlServerAuthProvider": auth_sqlserver.SqlServerAuthProvider,
        "hash_password": auth_base.hash_password,
        "User": auth_base.User,
        # Events and notifications.
        "event_bus": events.event_bus,
        "notificable": events.notificable,
        "register_notification_listeners": events.register_notification_listeners,
        "reload_notification_listeners": events.reload_notification_listeners,
        "get_project_notification_events": events.get_project_notification_events,
        "enviar_correo_sistema": notifications.enviar_correo_sistema,
        "send_to_default_recipients": notifications.send_to_default_recipients,
        "get_notifications": notifications.get_notifications,
        "crear_tabla_notificaciones": notifications.crear_tabla_notificaciones,
        # Recipes.
        "store": recipes.store,
        "transform": recipes.transform,
        # Validation.
        "validate_csv": validation.validate_csv,
        "is_valid_table_name": validation.is_valid_table_name,
        # Integrations.
        "netsuite": netsuite,
    }

    for name, expected_object in expected.items():
        assert name in api.__all__, f"'{name}' is missing from __all__"
        assert getattr(api, name) is expected_object, name


def test_version_is_reexported():
    assert api.__version__ == scrava_core.__version__
    assert "__version__" in api.__all__


def test_importing_the_api_does_not_import_streamlit_or_pyodbc():
    code = (
        "import sys\n"
        "import scrava_core.api\n"
        "print(int('streamlit' in sys.modules), int('pyodbc' in sys.modules))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "0 0", result.stdout
