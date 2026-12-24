"""Core authentication: provider contract, service rules and SQL Server store.

Profiles use :class:`AuthService` (directly or through ``scrava_core.api.auth``)
and never contain SQL for the user table.
"""

from __future__ import annotations

from scrava_core.auth.base import (
    MAX_PASSWORD_BYTES,
    AuthError,
    AuthProvider,
    AuthService,
    EmailDomainNotAllowed,
    InvalidCredentials,
    User,
    UserAlreadyExists,
    UserNotFound,
    hash_password,
    verify_password,
)
from scrava_core.auth.sqlserver import SqlServerAuthProvider, ensure_users_table

__all__ = [
    "MAX_PASSWORD_BYTES",
    "AuthError",
    "InvalidCredentials",
    "UserNotFound",
    "UserAlreadyExists",
    "EmailDomainNotAllowed",
    "User",
    "AuthProvider",
    "AuthService",
    "hash_password",
    "verify_password",
    "SqlServerAuthProvider",
    "ensure_users_table",
]
