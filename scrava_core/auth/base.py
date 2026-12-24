"""Authentication contracts shared by every core auth provider.

The core defines a small provider protocol plus a service that owns the rules
which are deployment independent: allowed email domains, the role ladder and
password hashing. Storage lives in a provider (for example
:mod:`scrava_core.auth.sqlserver`).

Passwords are always hashed with bcrypt. Plain-text passwords are never stored
and never written to logs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Protocol, runtime_checkable

import bcrypt

from scrava_core.config import DEFAULT_ROLES, AppConfig, AuthConfig

__all__ = [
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
]

#: bcrypt only considers the first 72 bytes of a password.
MAX_PASSWORD_BYTES = 72


class AuthError(Exception):
    """Base error for authentication and user management."""


class InvalidCredentials(AuthError):
    """Raised when an email/password pair does not authenticate."""


class UserNotFound(AuthError):
    """Raised when a user does not exist."""


class UserAlreadyExists(AuthError):
    """Raised when creating a user whose email is already registered."""


class EmailDomainNotAllowed(AuthError):
    """Raised when an email does not belong to an allowed domain."""


@dataclass(frozen=True)
class User:
    """A user as exposed to profiles.

    ``level`` is the numeric access level derived from the role ladder; it is
    ``0`` when the role is not part of the configured ladder.
    """

    email: str
    username: str
    role: str
    level: int = 0
    active: bool = True


@runtime_checkable
class AuthProvider(Protocol):
    """Storage contract for authentication providers."""

    def authenticate(self, email: str, password: str) -> User: ...

    def get_user(self, email: str) -> User: ...

    def list_users(self) -> list[User]: ...

    def list_user_emails(self) -> list[str]: ...

    def create_user(
        self, email: str, password: str, username: str, role: str
    ) -> User: ...

    def change_password(
        self, email: str, old_password: str, new_password: str
    ) -> None: ...

    def set_role(self, email: str, role: str) -> User: ...


# ---------------------------------------------------------------------------
# Password helpers
# ---------------------------------------------------------------------------


def hash_password(password: str) -> str:
    """Return a bcrypt hash for ``password``."""
    if not isinstance(password, str) or not password:
        raise AuthError("Password must be a non-empty string")
    raw = password.encode("utf-8")
    if len(raw) > MAX_PASSWORD_BYTES:
        raise AuthError(
            f"Password must be at most {MAX_PASSWORD_BYTES} bytes long"
        )
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    """Return whether ``password`` matches a bcrypt ``hashed`` value.

    Malformed or empty hashes return ``False`` instead of raising so a corrupt
    row behaves like a wrong password.
    """
    if not isinstance(password, str) or not password:
        return False
    if not isinstance(hashed, str) or not hashed:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


def _normalize_domain(domain: str) -> str:
    return str(domain).strip().lower().lstrip("@")


@dataclass(frozen=True)
class _Role:
    name: str
    level: int


class AuthService:
    """Apply deployment auth rules on top of an :class:`AuthProvider`.

    The service validates allowed domains, resolves the role ladder from
    configuration and exposes bcrypt helpers. The provider still decides how
    users are stored and hashes passwords for writes.
    """

    def __init__(
        self,
        provider: AuthProvider,
        config: AppConfig | AuthConfig | None = None,
        roles: Mapping[str, int] | None = None,
    ) -> None:
        self.provider = provider

        resolved_roles: Mapping[str, int]
        if isinstance(config, AppConfig):
            # Full app configuration carries both the auth section and the
            # deployment's role ladder.
            self.config = config.auth
            resolved_roles = roles if roles is not None else config.roles
        else:
            self.config = config or AuthConfig()
            resolved_roles = roles if roles is not None else DEFAULT_ROLES

        self._roles: dict[str, int] = {}
        for name, level in resolved_roles.items():
            if isinstance(level, bool) or not isinstance(level, int):
                raise AuthError(f"Invalid level for role '{name}': expected an integer")
            self._roles[str(name)] = level
        if not self._roles:
            raise AuthError("At least one role must be configured")

        self._domains = tuple(
            _normalize_domain(domain)
            for domain in self.config.allowed_email_domains
            if _normalize_domain(domain)
        )

    # -- roles --------------------------------------------------------------

    @property
    def roles(self) -> dict[str, int]:
        """A copy of the configured role ladder."""
        return dict(self._roles)

    @property
    def allowed_email_domains(self) -> tuple[str, ...]:
        return self._domains

    def resolve_role(self, role: str | int) -> tuple[str, int]:
        """Return the canonical ``(name, level)`` for a role name or level."""
        if isinstance(role, bool):
            raise AuthError(f"Unknown role: {role!r}")

        if isinstance(role, int):
            matches = [
                _Role(name, level)
                for name, level in self._roles.items()
                if level == role
            ]
            if not matches:
                raise AuthError(f"Unknown role level: {role}")
            return matches[0].name, matches[0].level

        if not isinstance(role, str) or not role.strip():
            raise AuthError(f"Unknown role: {role!r}")

        wanted = role.strip().casefold()
        for name, level in self._roles.items():
            if name.casefold() == wanted:
                return name, level

        raise AuthError(
            f"Unknown role '{role}'. Configured roles: "
            f"{', '.join(sorted(self._roles, key=lambda name: self._roles[name], reverse=True))}"
        )

    def canonical_role(self, role: str | int) -> str:
        return self.resolve_role(role)[0]

    def role_level(self, role: str | int) -> int:
        return self.resolve_role(role)[1]

    def has_min_role(self, role: str | int, minimum: str | int) -> bool:
        """Return whether ``role`` is at or above ``minimum`` in the ladder."""
        return self.role_level(role) >= self.role_level(minimum)

    # -- email --------------------------------------------------------------

    def validate_email(self, email: str) -> str:
        """Validate format and allowed domain, returning the trimmed email."""
        if not isinstance(email, str):
            raise AuthError(f"Invalid email address: {email!r}")

        normalized = email.strip()
        local, separator, domain = normalized.rpartition("@")
        if (
            not separator
            or not local
            or not domain
            or any(character.isspace() for character in normalized)
            or "@" in local
            or "." in (domain[0], domain[-1])
        ):
            raise AuthError(f"Invalid email address: '{email}'")

        if self._domains and domain.casefold() not in self._domains:
            raise EmailDomainNotAllowed(
                f"Email domain '{domain}' is not allowed. "
                f"Allowed domains: {', '.join(self._domains)}"
            )

        return normalized

    # -- password helpers ---------------------------------------------------

    hash_password = staticmethod(hash_password)
    verify_password = staticmethod(verify_password)

    # -- provider delegation ------------------------------------------------

    def authenticate(self, email: str, password: str) -> User:
        return self.provider.authenticate(self.validate_email(email), password)

    def get_user(self, email: str) -> User:
        return self.provider.get_user(self.validate_email(email))

    def list_users(self) -> list[User]:
        return self.provider.list_users()

    def list_user_emails(self) -> list[str]:
        return self.provider.list_user_emails()

    def create_user(
        self,
        email: str,
        password: str,
        username: str,
        role: str,
    ) -> User:
        if not isinstance(username, str) or not username.strip():
            raise AuthError("Username must be a non-empty string")
        validated_email = self.validate_email(email)
        canonical_role = self.canonical_role(role)
        # Validate the password before the provider hashes it.
        hash_password(password)
        return self.provider.create_user(
            validated_email, password, username.strip(), canonical_role
        )

    def change_password(
        self, email: str, old_password: str, new_password: str
    ) -> None:
        validated_email = self.validate_email(email)
        hash_password(new_password)
        self.provider.change_password(validated_email, old_password, new_password)

    def set_role(self, email: str, role: str) -> User:
        return self.provider.set_role(
            self.validate_email(email), self.canonical_role(role)
        )
