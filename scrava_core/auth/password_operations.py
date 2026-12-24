"""Password and user management helpers (legacy API).

This is the core replacement for the old ``Modules/PasswordOperations.py``. It
uses the generic engine in :mod:`scrava_core.db.legacy` for the ``Usuarios``
table and reads the allowed email domains from ``scrava.toml`` through
:func:`scrava_core.config.load_config`. New code should use
:class:`scrava_core.auth.AuthService` instead.
"""

from __future__ import annotations

import bcrypt

from scrava_core.config import load_config
from scrava_core.db import legacy as db

__all__ = [
    "check_password",
    "change_password",
    "create_user",
]


def _allowed_email_domains():
    return load_config().auth.allowed_email_domains


def _validate_email_domain(email):
    domains = _allowed_email_domains()
    if not domains:
        return True, ""

    normalized = str(email).strip().lower()
    for domain in domains:
        suffix = "@" + str(domain).strip().lower().lstrip("@")
        if normalized.endswith(suffix):
            return True, ""

    allowed = ", ".join(
        "@" + str(domain).strip().lstrip("@") for domain in domains
    )
    return False, f"El correo debe pertenecer a uno de los dominios permitidos: {allowed}"


def check_password(username,password):
    try:
        # Aquí deberías implementar la lógica para verificar el usuario y la contraseña
        passwordBytes = password.encode('utf-8')
        stored_hash = db.get_user_data(username)
        if stored_hash is None:
            return False
        result = bcrypt.checkpw(passwordBytes, stored_hash)
        if result:
            return True
        return False
    except Exception as e:
        print(e)
        return False

def change_password(username, old_password, new_password):
    if not check_password(username, old_password):
        return False, "La contraseña actual es incorrecta."
    
    try:
        new_password_bytes = new_password.encode('utf-8')
        salt = bcrypt.gensalt()
        hashed = bcrypt.hashpw(new_password_bytes, salt).decode("utf-8")
        query = "UPDATE Usuarios SET PasswordHash=? WHERE userMail=?"
        if db.query_update(query, (hashed, username)):
            return True, "Contraseña cambiada exitosamente."
        else:
            return False, "Error al actualizar la contraseña en la base de datos."
    except Exception as e:
        print(e)
        return False, "Error inesperado al cambiar la contraseña."

def create_user(email, password, Nombre, user_role):
    try:
        domain_ok, domain_error = _validate_email_domain(email)
        if not domain_ok:
            return False, domain_error
        # Verificar si el usuario ya existe
        existing_user = db.query_select("SELECT * FROM Usuarios WHERE userMail=?", (email,))
        if existing_user:
            return False, "El usuario ya existe."
        
        password_bytes = password.encode('utf-8')
        salt = bcrypt.gensalt()
        hashed = bcrypt.hashpw(password_bytes, salt).decode("utf-8")
        query = "INSERT INTO Usuarios (userMail, PasswordHash, Usuario, RolUsuario) VALUES (?, ?, ?, ?)"
        if db.query_update(query, (email, hashed, Nombre, user_role)):
            return True, "Usuario creado exitosamente."
        else:
            return False, "Error al crear el usuario en la base de datos."
    except Exception as e:
        print(e)
        return False, "Error inesperado al crear el usuario."