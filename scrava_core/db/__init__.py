"""Core database layer: named connections and versioned migrations.

Profiles use :class:`ConnectionManager` through ``scrava_core.api.db`` and
never read ``.env`` files or build connection strings themselves.
"""

from __future__ import annotations

from scrava_core.db.connections import (
    DEFAULT_CONNECTION_NAMES,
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
from scrava_core.db.migrations import (
    MIGRATIONS_TABLE,
    Migration,
    MigrationError,
    applied_versions,
    apply_migrations,
    baseline_existing_schema,
    discover_migrations,
    ensure_schema_migrations,
)

__all__ = [
    "DEFAULT_CONNECTION_NAMES",
    "ConnectionConfig",
    "ConnectionManager",
    "DatabaseError",
    "ConnectionConfigError",
    "ConnectionNotFoundError",
    "load_connections",
    "build_connection_string",
    "mask_connection_string",
    "masked_connection_string",
    "Migration",
    "MigrationError",
    "MIGRATIONS_TABLE",
    "discover_migrations",
    "ensure_schema_migrations",
    "applied_versions",
    "apply_migrations",
    "baseline_existing_schema",
]
