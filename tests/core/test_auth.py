"""Unit tests for the auth contract, bcrypt helpers and SQL Server provider."""

from __future__ import annotations

import pytest

from scrava_core.auth.base import (
    AuthError,
    AuthService,
    EmailDomainNotAllowed,
    InvalidCredentials,
    User,
    UserAlreadyExists,
    UserNotFound,
    hash_password,
    verify_password,
)
from scrava_core.auth.sqlserver import (
    SqlServerAuthProvider,
    ensure_users_table,
    quote_identifier,
)
from scrava_core.config import AuthConfig


ROLES = {"Admin": 100, "SectorHead": 75, "User": 1}


class FakeProvider:
    def __init__(self):
        self.calls: list[tuple] = []
        self.user = User("user@example.com", "User", "User", 1, True)

    def authenticate(self, email, password):
        self.calls.append(("authenticate", email, password))
        return self.user

    def get_user(self, email):
        self.calls.append(("get_user", email))
        return self.user

    def list_users(self):
        self.calls.append(("list_users",))
        return [self.user]

    def list_user_emails(self):
        self.calls.append(("list_user_emails",))
        return [self.user.email]

    def create_user(self, email, password, username, role):
        self.calls.append(("create_user", email, password, username, role))
        return User(email, username, role, ROLES.get(role, 0))

    def change_password(self, email, old_password, new_password):
        self.calls.append(("change_password", email, old_password, new_password))

    def set_role(self, email, role):
        self.calls.append(("set_role", email, role))
        return User(email, "User", role, ROLES.get(role, 0))


class FakeManager:
    def __init__(self, rows=None, rowcount=1):
        self.rows = list(rows or [])
        self.rowcount = rowcount
        self.select_calls: list[tuple] = []
        self.execute_calls: list[tuple] = []

    def select(self, name, sql, params=()):
        self.select_calls.append((name, sql, params))
        return list(self.rows)

    def execute(self, name, sql, params=()):
        self.execute_calls.append((name, sql, params))
        return self.rowcount


EMPTY_AUTH_CONFIG = AuthConfig()


def provider(manager, **kwargs):
    return SqlServerAuthProvider(manager, EMPTY_AUTH_CONFIG, **kwargs)


# ---------------------------------------------------------------------------
# Password helpers
# ---------------------------------------------------------------------------


def test_hash_and_verify_password_roundtrip():
    hashed = hash_password("correct horse battery staple")

    assert hashed != "correct horse battery staple"
    assert hashed.startswith("$2")
    assert verify_password("correct horse battery staple", hashed) is True
    assert verify_password("wrong", hashed) is False
    assert verify_password("anything", "not-a-bcrypt-hash") is False
    assert verify_password("anything", "") is False


def test_hash_password_rejects_empty_and_overlong_values():
    with pytest.raises(AuthError, match="non-empty"):
        hash_password("")
    with pytest.raises(AuthError, match="72 bytes"):
        hash_password("x" * 73)


# ---------------------------------------------------------------------------
# AuthService: domains, roles, delegation
# ---------------------------------------------------------------------------


def test_role_ladder_resolution_is_case_insensitive_and_numeric():
    service = AuthService(FakeProvider(), roles=ROLES)

    assert service.resolve_role("admin") == ("Admin", 100)
    assert service.resolve_role("SECTORHEAD") == ("SectorHead", 75)
    assert service.resolve_role(1) == ("User", 1)
    assert service.canonical_role("admin") == "Admin"
    assert service.role_level("SectorHead") == 75
    assert service.has_min_role("Admin", "SectorHead") is True
    assert service.has_min_role("User", "SectorHead") is False
    assert service.roles == ROLES

    with pytest.raises(AuthError, match="Unknown role"):
        service.resolve_role("Intern")
    with pytest.raises(AuthError, match="Unknown role level"):
        service.resolve_role(999)


def test_allowed_email_domain_validation():
    service = AuthService(
        FakeProvider(),
        AuthConfig(allowed_email_domains=("ceven.com",)),
        roles=ROLES,
    )

    assert service.validate_email(" person@ceven.com ") == "person@ceven.com"
    with pytest.raises(EmailDomainNotAllowed, match="other.com"):
        service.validate_email("person@other.com")
    with pytest.raises(AuthError, match="Invalid email"):
        service.validate_email("not-an-email")


def test_empty_allowed_domains_accepts_any_valid_domain():
    service = AuthService(FakeProvider(), roles=ROLES)

    assert service.validate_email("person@anywhere.test") == "person@anywhere.test"


def test_create_user_validates_domain_and_canonicalizes_role():
    fake = FakeProvider()
    service = AuthService(
        fake,
        AuthConfig(allowed_email_domains=("ceven.com",)),
        roles=ROLES,
    )

    user = service.create_user("new@ceven.com", "secret", " New User ", "admin")

    assert user.role == "Admin"
    assert fake.calls == [
        ("create_user", "new@ceven.com", "secret", "New User", "Admin")
    ]


def test_create_user_rejects_bad_domain_and_unknown_role_before_storage():
    fake = FakeProvider()
    service = AuthService(
        fake,
        AuthConfig(allowed_email_domains=("ceven.com",)),
        roles=ROLES,
    )

    with pytest.raises(EmailDomainNotAllowed):
        service.create_user("new@other.com", "secret", "New", "User")
    with pytest.raises(AuthError, match="Unknown role"):
        service.create_user("new@ceven.com", "secret", "New", "Intern")
    assert fake.calls == []


def test_service_delegates_authentication_and_propagates_invalid_credentials():
    fake = FakeProvider()
    service = AuthService(fake, roles=ROLES)

    assert service.authenticate("user@example.com", "secret") == fake.user
    assert fake.calls[0] == ("authenticate", "user@example.com", "secret")

    class RejectingProvider(FakeProvider):
        def authenticate(self, email, password):
            raise InvalidCredentials("Invalid email or password.")

    with pytest.raises(InvalidCredentials):
        AuthService(RejectingProvider(), roles=ROLES).authenticate(
            "user@example.com", "wrong"
        )


def test_service_change_password_and_set_role_delegate():
    fake = FakeProvider()
    service = AuthService(fake, roles=ROLES)

    service.change_password("user@example.com", "old", "new-secret")
    service.set_role("user@example.com", "sectorhead")

    assert fake.calls == [
        ("change_password", "user@example.com", "old", "new-secret"),
        ("set_role", "user@example.com", "SectorHead"),
    ]


# ---------------------------------------------------------------------------
# SqlServerAuthProvider
# ---------------------------------------------------------------------------


def stored_hash(password: str) -> str:
    return hash_password(password)


def test_authenticate_reads_parameterized_sql_and_returns_user():
    hashed = stored_hash("secret")
    manager = FakeManager(rows=[("user@ceven.com", "Demo", "Admin", hashed)])
    auth = provider(manager, roles=ROLES)

    user = auth.authenticate(" user@ceven.com ", "secret")

    assert user == User("user@ceven.com", "Demo", "Admin", 100, True)
    name, sql, params = manager.select_calls[0]
    assert name == "main"
    assert sql == (
        "SELECT [userMail], [Usuario], [RolUsuario], [PasswordHash] "
        "FROM [Usuarios] WHERE [userMail] = ?"
    )
    assert params == ("user@ceven.com",)
    assert manager.execute_calls == []


def test_authenticate_rejects_wrong_password_and_unknown_email():
    hashed = stored_hash("secret")
    manager = FakeManager(rows=[("user@ceven.com", "Demo", "User", hashed)])
    auth = provider(manager)

    with pytest.raises(InvalidCredentials):
        auth.authenticate("user@ceven.com", "wrong")
    with pytest.raises(InvalidCredentials):
        auth.authenticate("user@ceven.com", "")

    manager.rows = []
    with pytest.raises(InvalidCredentials):
        auth.authenticate("missing@ceven.com", "secret")


def test_authenticate_respects_configured_active_column():
    hashed = stored_hash("secret")
    inactive = [("user@ceven.com", "Demo", "User", 0, hashed)]
    active = [("user@ceven.com", "Demo", "User", 1, hashed)]
    auth = provider(FakeManager(rows=inactive), active_column="Active")

    with pytest.raises(InvalidCredentials):
        auth.authenticate("user@ceven.com", "secret")

    manager = FakeManager(rows=active)
    auth = provider(manager, active_column="Active")
    assert auth.authenticate("user@ceven.com", "secret").active is True
    assert "[Active]" in manager.select_calls[0][1]


def test_without_active_column_every_user_is_active():
    hashed = stored_hash("secret")
    manager = FakeManager(rows=[("user@ceven.com", "Demo", "User", hashed)])
    auth = provider(manager)

    user = auth.get_user("user@ceven.com")

    assert user.active is True
    assert "[Active]" not in manager.select_calls[0][1]


def test_get_user_raises_user_not_found():
    auth = provider(FakeManager(rows=[]))

    with pytest.raises(UserNotFound, match="missing@ceven.com"):
        auth.get_user("missing@ceven.com")


def test_list_users_and_emails_filter_active_rows():
    hashed = stored_hash("secret")
    manager = FakeManager(
        rows=[("user@ceven.com", "Demo", "User", 1, hashed)]
    )
    auth = provider(manager, active_column="Active")

    users = auth.list_users()
    emails = auth.list_user_emails()

    assert users == [User("user@ceven.com", "Demo", "User", 0, True)]
    assert emails == ["user@ceven.com"]
    assert manager.select_calls[0][1].endswith("WHERE [Active] = 1")
    assert manager.select_calls[1][1] == (
        "SELECT [userMail] FROM [Usuarios] WHERE [Active] = 1"
    )


def test_create_user_hashes_password_and_uses_parameters():
    manager = FakeManager(rows=[])
    auth = provider(manager, roles=ROLES)

    user = auth.create_user("new@ceven.com", "secret", " New ", "admin")

    assert user == User("new@ceven.com", "New", "Admin", 100, True)
    name, sql, params = manager.execute_calls[0]
    assert name == "main"
    assert sql == (
        "INSERT INTO [Usuarios] "
        "([userMail], [PasswordHash], [Usuario], [RolUsuario]) "
        "VALUES (?, ?, ?, ?)"
    )
    assert params[0] == "new@ceven.com"
    assert params[1] != "secret"
    assert verify_password("secret", params[1]) is True
    assert params[2:] == ("New", "Admin")


def test_create_user_rejects_duplicates_and_unknown_roles():
    hashed = stored_hash("secret")
    manager = FakeManager(rows=[("new@ceven.com", "Demo", "User", hashed)])
    auth = provider(manager, roles=ROLES)

    with pytest.raises(UserAlreadyExists):
        auth.create_user("new@ceven.com", "secret", "New", "User")
    assert manager.execute_calls == []

    with pytest.raises(AuthError, match="Unknown role"):
        auth.create_user("other@ceven.com", "secret", "New", "Intern")
    assert manager.execute_calls == []


def test_create_user_includes_active_column_when_configured():
    manager = FakeManager(rows=[])
    auth = provider(manager, active_column="Active")

    auth.create_user("new@ceven.com", "secret", "New", "User")

    _, sql, params = manager.execute_calls[0]
    assert "[Active]" in sql
    assert sql.count("?") == 5
    assert params[-1] is True


def test_change_password_verifies_old_hash_and_updates_with_parameter():
    hashed = stored_hash("old-secret")
    manager = FakeManager(rows=[("user@ceven.com", "Demo", "User", hashed)])
    auth = provider(manager)

    auth.change_password("user@ceven.com", "old-secret", "new-secret")

    name, sql, params = manager.execute_calls[0]
    assert name == "main"
    assert sql == (
        "UPDATE [Usuarios] SET [PasswordHash] = ? WHERE [userMail] = ?"
    )
    assert params[1] == "user@ceven.com"
    assert verify_password("new-secret", params[0]) is True


def test_change_password_rejects_wrong_old_password_without_updating():
    hashed = stored_hash("old-secret")
    manager = FakeManager(rows=[("user@ceven.com", "Demo", "User", hashed)])
    auth = provider(manager)

    with pytest.raises(InvalidCredentials, match="Current password"):
        auth.change_password("user@ceven.com", "wrong", "new-secret")

    assert manager.execute_calls == []


def test_set_role_updates_with_parameters_and_returns_user():
    hashed = stored_hash("secret")
    manager = FakeManager(rows=[("user@ceven.com", "Demo", "User", hashed)])
    auth = provider(manager, roles=ROLES)

    user = auth.set_role("user@ceven.com", "sectorhead")

    assert user == User("user@ceven.com", "Demo", "SectorHead", 75, True)
    name, sql, params = manager.execute_calls[0]
    assert name == "main"
    assert sql == (
        "UPDATE [Usuarios] SET [RolUsuario] = ? WHERE [userMail] = ?"
    )
    assert params == ("SectorHead", "user@ceven.com")


def test_rowcount_zero_raises_user_not_found_for_updates():
    hashed = stored_hash("secret")
    manager = FakeManager(
        rows=[("user@ceven.com", "Demo", "User", hashed)], rowcount=0
    )
    auth = provider(manager)

    with pytest.raises(UserNotFound):
        auth.change_password("user@ceven.com", "secret", "new-secret")
    with pytest.raises(UserNotFound):
        auth.set_role("user@ceven.com", "Admin")


def test_custom_table_and_columns_are_quoted():
    config = AuthConfig(
        users_table="dbo.Users",
        email_column="Mail",
        password_column="Hash",
        name_column="Name",
        role_column="Role",
    )
    hashed = stored_hash("secret")
    manager = FakeManager(rows=[("user@example.com", "Demo", "User", hashed)])
    auth = SqlServerAuthProvider(manager, config)

    user = auth.get_user("user@example.com")

    assert user == User("user@example.com", "Demo", "User", 0, True)
    assert manager.select_calls[0][1] == (
        "SELECT [Mail], [Name], [Role], [Hash] "
        "FROM [dbo].[Users] WHERE [Mail] = ?"
    )


def test_invalid_identifiers_are_rejected():
    with pytest.raises(AuthError, match="Invalid SQL identifier"):
        quote_identifier("Usuarios; DROP TABLE Usuarios")

    config = AuthConfig(users_table="Usuarios; DROP TABLE Usuarios")
    with pytest.raises(AuthError, match="Invalid SQL identifier"):
        SqlServerAuthProvider(FakeManager(), config)


def test_level_column_overrides_the_role_ladder():
    hashed = stored_hash("secret")
    manager = FakeManager(rows=[("user@ceven.com", "Demo", "User", 42, hashed)])
    auth = provider(manager, level_column="LevelAccess", roles=ROLES)

    assert auth.get_user("user@ceven.com").level == 42
    assert "[LevelAccess]" in manager.select_calls[0][1]


def test_ensure_users_table_skips_create_when_table_exists():
    manager = FakeManager(rows=[(1,)])

    created = ensure_users_table(manager, EMPTY_AUTH_CONFIG)

    assert created is False
    assert len(manager.select_calls) == 1
    assert manager.select_calls[0][0] == "main"
    assert manager.select_calls[0][2] == ("[Usuarios]",)
    assert manager.execute_calls == []


def test_ensure_users_table_creates_missing_table():
    manager = FakeManager(rows=[(0,)])
    config = AuthConfig(
        connection="main",
        users_table="dbo.Users",
        email_column="Mail",
        password_column="Hash",
        name_column="Name",
        role_column="Role",
    )

    created = ensure_users_table(manager, config)

    assert created is True
    assert len(manager.execute_calls) == 1
    conn_name, sql, params = manager.execute_calls[0]
    assert conn_name == "main"
    assert params == ("[dbo].[Users]",)
    assert "CREATE TABLE [dbo].[Users]" in sql
    assert "[Mail] NVARCHAR(255) NOT NULL PRIMARY KEY" in sql
    assert "[Hash] NVARCHAR(255) NOT NULL" in sql
    assert "[Name] NVARCHAR(150) NOT NULL" in sql
    assert "[Role] NVARCHAR(100) NOT NULL" in sql
