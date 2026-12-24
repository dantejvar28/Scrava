"""SQL Server implementation of the core :class:`AuthProvider`.

The provider uses a :class:`scrava_core.db.connections.ConnectionManager` and
the table/column mapping from :class:`scrava_core.config.AuthConfig`. Every
value is passed as a query parameter; identifiers are validated and quoted,
never interpolated from user input.

No connection is opened at import time. The manager opens one per operation
and closes it again, so the provider is safe inside Streamlit reruns and
background jobs.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from scrava_core.auth.base import (
    AuthError,
    AuthProvider,
    InvalidCredentials,
    User,
    UserAlreadyExists,
    UserNotFound,
    hash_password,
    verify_password,
)
from scrava_core.config import AuthConfig
from scrava_core.db.connections import ConnectionManager

__all__ = ["SqlServerAuthProvider", "ensure_users_table"]

_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#@ ]*$")


def quote_identifier(name: str) -> str:
    """Validate and bracket-quote a (possibly schema-qualified) identifier."""
    if not isinstance(name, str) or not name.strip():
        raise AuthError(f"Invalid SQL identifier: {name!r}")

    parts: list[str] = []
    for part in name.strip().split("."):
        candidate = part.strip()
        if candidate.startswith("[") and candidate.endswith("]"):
            candidate = candidate[1:-1].strip()
        if not candidate or not _IDENTIFIER_PATTERN.match(candidate):
            raise AuthError(f"Invalid SQL identifier: {name!r}")
        parts.append(f"[{candidate}]")

    return ".".join(parts)


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off", ""}:
            return False
    return default


def _as_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class SqlServerAuthProvider(AuthProvider):
    """Store users in a SQL Server table.

    Parameters
    ----------
    manager:
        Connection manager that owns the named connection.
    config:
        Table and column mapping. Defaults to ``Usuarios`` /
        ``userMail`` / ``PasswordHash`` / ``Usuario`` / ``RolUsuario``.
    connection:
        Optional connection name override. Defaults to ``config.connection``.
    active_column:
        Optional column that stores the active flag. When omitted every row
        is treated as active.
    level_column:
        Optional numeric access-level column. When omitted the level comes
        from the configured role ladder (``roles``) or is ``0``.
    roles:
        Optional role ladder used to validate roles and fill ``User.level``.
    """

    def __init__(
        self,
        manager: ConnectionManager,
        config: AuthConfig | None = None,
        *,
        connection: str | None = None,
        active_column: str | None = None,
        level_column: str | None = None,
        roles: Mapping[str, int] | None = None,
    ) -> None:
        self.manager = manager
        self.config = config or AuthConfig()
        self.connection = connection or self.config.connection or "main"

        self.table = quote_identifier(self.config.users_table)
        self.email_column = self.config.email_column
        self.password_column = self.config.password_column
        self.username_column = self.config.name_column
        self.role_column = self.config.role_column
        self.active_column = active_column or None
        self.level_column = level_column or None

        self._roles: dict[str, int] = {}
        for name, level in (roles or {}).items():
            if isinstance(level, bool) or not isinstance(level, int):
                raise AuthError(
                    f"Invalid level for role '{name}': expected an integer"
                )
            self._roles[str(name)] = level

        # SELECT column order is fixed so positional row access is safe.
        self._columns = [
            self.email_column,
            self.username_column,
            self.role_column,
        ]
        if self.level_column:
            self._columns.append(self.level_column)
        if self.active_column:
            self._columns.append(self.active_column)
        self._columns.append(self.password_column)
        self._index = {
            column: position for position, column in enumerate(self._columns)
        }

        quoted = ", ".join(quote_identifier(column) for column in self._columns)
        self._select_sql = f"SELECT {quoted} FROM {self.table}"
        self._where_email = f" WHERE {quote_identifier(self.email_column)} = ?"
        self._active_filter = (
            f" WHERE {quote_identifier(self.active_column)} = 1"
            if self.active_column
            else ""
        )

    # -- row helpers --------------------------------------------------------

    @staticmethod
    def _normalize_email(email: str) -> str:
        if not isinstance(email, str) or not email.strip():
            raise AuthError("Email must be a non-empty string")
        return email.strip()

    @staticmethod
    def _value(row: Any, index: int, column: str) -> Any:
        if isinstance(row, Mapping):
            if column in row:
                return row[column]
            lowered = {str(key).lower(): value for key, value in row.items()}
            if column.lower() in lowered:
                return lowered[column.lower()]
        try:
            return row[column]
        except (KeyError, IndexError, TypeError):
            try:
                return row[index]
            except (IndexError, KeyError, TypeError) as exc:
                raise AuthError(
                    f"Cannot read column '{column}' from the auth query result"
                ) from exc

    def _row_to_user(
        self,
        row: Any,
        *,
        role_override: str | None = None,
        level_override: int | None = None,
        active_override: bool | None = None,
    ) -> User:
        if role_override is not None:
            role = role_override
        else:
            role_column = self.role_column
            role = str(
                self._value(row, self._index[role_column], role_column) or ""
            )
        if level_override is not None:
            level = level_override
        elif self.level_column:
            level = _as_int(
                self._value(row, self._index[self.level_column], self.level_column)
            )
        else:
            level = self._roles.get(role, 0)

        if active_override is not None:
            active = active_override
        elif self.active_column:
            active = _as_bool(
                self._value(row, self._index[self.active_column], self.active_column)
            )
        else:
            active = True

        return User(
            email=str(
                self._value(
                    row, self._index[self.email_column], self.email_column
                )
            ).strip(),
            username=str(
                self._value(
                    row,
                    self._index[self.username_column],
                    self.username_column,
                )
                or ""
            ),
            role=role,
            level=level,
            active=active,
        )

    @staticmethod
    def _hash_from_row(row: Any, index: int, column: str) -> str:
        value = SqlServerAuthProvider._value(row, index, column)
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return "" if value is None else str(value)

    def _fetch_row(self, email: str) -> Any | None:
        rows = self.manager.select(
            self.connection, self._select_sql + self._where_email, (email,)
        )
        return rows[0] if rows else None

    def _canonical_role(self, role: str) -> str:
        if not isinstance(role, str) or not role.strip():
            raise AuthError("Role must be a non-empty string")
        candidate = role.strip()
        if not self._roles:
            return candidate

        for name in self._roles:
            if name.casefold() == candidate.casefold():
                return name
        raise AuthError(
            f"Unknown role '{role}'. Configured roles: "
            f"{', '.join(sorted(self._roles, key=lambda name: self._roles[name], reverse=True))}"
        )

    # -- provider API -------------------------------------------------------

    def authenticate(self, email: str, password: str) -> User:
        email = self._normalize_email(email)
        if not isinstance(password, str) or not password:
            raise InvalidCredentials("Invalid email or password.")

        row = self._fetch_row(email)
        if row is None:
            raise InvalidCredentials("Invalid email or password.")

        user = self._row_to_user(row)
        if not user.active:
            raise InvalidCredentials("Invalid email or password.")

        hashed = self._hash_from_row(
            row, self._index[self.password_column], self.password_column
        )
        if not verify_password(password, hashed):
            raise InvalidCredentials("Invalid email or password.")

        return user

    def get_user(self, email: str) -> User:
        email = self._normalize_email(email)
        row = self._fetch_row(email)
        if row is None:
            raise UserNotFound(f"User not found: {email}")
        return self._row_to_user(row)

    def list_users(self) -> list[User]:
        rows = self.manager.select(
            self.connection, self._select_sql + self._active_filter, ()
        )
        return [self._row_to_user(row) for row in rows]

    def list_user_emails(self) -> list[str]:
        columns = quote_identifier(self.email_column)
        sql = f"SELECT {columns} FROM {self.table}{self._active_filter}"
        rows = self.manager.select(self.connection, sql, ())
        return [
            str(self._value(row, 0, self.email_column)).strip() for row in rows
        ]

    def create_user(
        self, email: str, password: str, username: str, role: str
    ) -> User:
        email = self._normalize_email(email)
        if not isinstance(username, str) or not username.strip():
            raise AuthError("Username must be a non-empty string")
        role = self._canonical_role(role)

        if self._fetch_row(email) is not None:
            raise UserAlreadyExists(f"User already exists: {email}")

        hashed = hash_password(password)

        column_names = [
            self.email_column,
            self.password_column,
            self.username_column,
            self.role_column,
        ]
        values: list[Any] = [email, hashed, username.strip(), role]
        if self.active_column:
            column_names.append(self.active_column)
            values.append(True)

        quoted_columns = ", ".join(
            quote_identifier(column) for column in column_names
        )
        placeholders = ", ".join("?" for _ in column_names)
        sql = f"INSERT INTO {self.table} ({quoted_columns}) VALUES ({placeholders})"

        self.manager.execute(self.connection, sql, tuple(values))

        return User(
            email=email,
            username=username.strip(),
            role=role,
            level=self._roles.get(role, 0),
            active=True,
        )

    def change_password(
        self, email: str, old_password: str, new_password: str
    ) -> None:
        email = self._normalize_email(email)
        row = self._fetch_row(email)
        if row is None:
            raise UserNotFound(f"User not found: {email}")

        stored = self._hash_from_row(
            row, self._index[self.password_column], self.password_column
        )
        if not verify_password(old_password, stored):
            raise InvalidCredentials("Current password is incorrect.")

        hashed = hash_password(new_password)
        sql = (
            f"UPDATE {self.table} "
            f"SET {quote_identifier(self.password_column)} = ? "
            f"WHERE {quote_identifier(self.email_column)} = ?"
        )
        affected = self.manager.execute(self.connection, sql, (hashed, email))
        if affected == 0:
            raise UserNotFound(f"User not found: {email}")

    def set_role(self, email: str, role: str) -> User:
        email = self._normalize_email(email)
        role = self._canonical_role(role)

        row = self._fetch_row(email)
        if row is None:
            raise UserNotFound(f"User not found: {email}")

        sql = (
            f"UPDATE {self.table} "
            f"SET {quote_identifier(self.role_column)} = ? "
            f"WHERE {quote_identifier(self.email_column)} = ?"
        )
        affected = self.manager.execute(self.connection, sql, (role, email))
        if affected == 0:
            raise UserNotFound(f"User not found: {email}")

        return self._row_to_user(
            row, role_override=role, level_override=self._roles.get(role, 0)
        )


def ensure_users_table(
    manager: ConnectionManager,
    config: AuthConfig | None = None,
    *,
    connection: str | None = None,
) -> bool:
    """Ensure the configured users table exists in SQL Server.

    Returns ``True`` when the table was created and ``False`` when it already
    existed.
    """
    cfg = config or AuthConfig()
    conn_name = connection or cfg.connection or "main"
    table = quote_identifier(cfg.users_table)
    email_col = quote_identifier(cfg.email_column)
    password_col = quote_identifier(cfg.password_column)
    name_col = quote_identifier(cfg.name_column)
    role_col = quote_identifier(cfg.role_column)

    rows = manager.select(
        conn_name,
        "SELECT CASE WHEN OBJECT_ID(?, N'U') IS NULL THEN 0 ELSE 1 END",
        (table,),
    )
    if rows and int(rows[0][0]) == 1:
        return False

    create_sql = (
        f"IF OBJECT_ID(?, N'U') IS NULL\n"
        f"BEGIN\n"
        f"    CREATE TABLE {table} (\n"
        f"        {email_col} NVARCHAR(255) NOT NULL PRIMARY KEY,\n"
        f"        {password_col} NVARCHAR(255) NOT NULL,\n"
        f"        {name_col} NVARCHAR(150) NOT NULL,\n"
        f"        {role_col} NVARCHAR(100) NOT NULL\n"
        f"    );\n"
        f"END"
    )
    manager.execute(conn_name, create_sql, (table,))
    return True
