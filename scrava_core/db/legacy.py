"""Generic SQL Server engine and user-authentication helpers (legacy API).

This is the core replacement for the old ``Modules/DBConection.py``. It keeps
the historical ``query_*`` helpers, the ``get_user_data``/``get_users_mails``
auth helpers and the module-level ``conn_str`` that the publishing repository
uses in its temporary ``_connect()``. New code should prefer
:class:`scrava_core.db.ConnectionManager`.

Credentials live in ``<credentials_dir>/User Local.env``, resolved through
:func:`scrava_core.runtime.resolve_runtime`; the file is loaded with
``override=False`` so real process variables always win. Importing this module
reads the ``.env`` file to build ``conn_str`` but never opens a connection.
"""

from __future__ import annotations

import os
import warnings

import pandas as pd
import pyodbc
from dotenv import dotenv_values

from scrava_core.runtime import resolve_runtime

__all__ = [
    "CREDENTIALS_ENV_FILE",
    "credentials_path",
    "conn_str",
    "get_user_data",
    "get_users_mails",
    "query_update",
    "query_bulk_insert",
    "query_select",
    "read_db_to_dataframe",
    "query_delete",
]

CREDENTIALS_ENV_FILE = "User Local.env"

# pandas emite un UserWarning al usar la conexión pyodbc directamente en read_sql_query
# (sugiere cambiar a SQLAlchemy). Es solo un aviso y no afecta el resultado:
# lo silenciamos aquí para no ensuciar la consola. El resto de warnings se mantienen.
warnings.filterwarnings(
    "ignore",
    message=r"pandas only supports SQLAlchemy connectable.*",
    category=UserWarning,
)


def credentials_path():
    """Absolute path of the credentials file for the current deployment."""
    return resolve_runtime().credentials_dir / CREDENTIALS_ENV_FILE


dotenv_path = credentials_path()
_FILE_ENV = dotenv_values(dotenv_path) if dotenv_path.exists() else {}
# Leer credenciales sin mutar os.environ: las otras conexiones usan los mismos
# nombres (DB_SERVER/DB_NAME/...) y no deben pisarse entre si.
server = os.getenv("DB_SERVER") or _FILE_ENV.get("DB_SERVER")
database = os.getenv("DB_NAME") or _FILE_ENV.get("DB_NAME")
username = os.getenv("DB_USER") or _FILE_ENV.get("DB_USER")
password = os.getenv("DB_PASS") or _FILE_ENV.get("DB_PASS")

conn_str = (
    f"Driver={{ODBC Driver 17 for SQL Server}};"
    f"SERVER={server};DATABASE={database};UID={username};PWD={password};"
    f"Encrypt=yes;TrustServerCertificate=yes"
)


# ---------------------------------------------------------------------------
# Las consultas del dominio Publishing (Category_links, Stores, Products,
# Unlinked_publication y ProductPublication) viven ahora en el perfil:
# scrava_profile/modules/publishing/repository.py.
# Aquí solo queda el motor DB genérico y las consultas de auth.
# ---------------------------------------------------------------------------


#------------------------------- DB Operations ---------------------------------
def get_user_data(userMail):
    conn=pyodbc.connect(conn_str)
    cursor=conn.cursor()
    query="SELECT PasswordHash FROM Usuarios WHERE userMail=?"
    cursor.execute(query, (userMail,))
    row=cursor.fetchone()
    cursor.close()
    conn.close()
    if row:
        return row[0].encode('utf-8')
    return None

def query_update(query, params):
    try:
        conn=pyodbc.connect(conn_str)
        cursor=conn.cursor()
        cursor.execute(query, params)
        conn.commit()
        cursor.close()
        conn.close()
        return True
    except Exception as e:
        print(e)
        return False

def query_bulk_insert(query, params_list):
    """Ejecuta una inserción masiva usando executemany. Retorna el número de filas insertadas."""
    try:
        conn = pyodbc.connect(conn_str)
        cursor = conn.cursor()
        cursor.executemany(query, params_list)
        conn.commit()
        affected_rows = len(params_list) if cursor.rowcount == -1 else cursor.rowcount
        cursor.close()
        conn.close()
        return affected_rows
    except Exception as e:
        print(f"Error en bulk insert: {e}")
        return 0
    
def query_select(query,params):
    try:
        conn=pyodbc.connect(conn_str)
        cursor=conn.cursor()
        cursor.execute(query, params)
        rows=cursor.fetchall()
        cursor.close()
        conn.close()
        return rows
    except Exception as e:
        print(e)
        return None
    
def read_db_to_dataframe(query, params=()):
    try:
        conn = pyodbc.connect(conn_str)
        df = pd.read_sql_query(query, conn, params=params)
        conn.close()
        return df
    except Exception as e:
        print(e)
        return pd.DataFrame()
    
def query_delete(query, params):
    try:
        conn = pyodbc.connect(conn_str)
        cursor = conn.cursor()
        cursor.execute(query, params)
        conn.commit()  # importante para guardar los cambios
        affected_rows = cursor.rowcount
        cursor.close()
        conn.close()
        return affected_rows
    except Exception as e:
        print("Error en query_delete:", e)
        return None

def get_users_mails():
    query = "SELECT userMail FROM Usuarios"
    rows = query_select(query, ())
    return [row[0] for row in rows] if rows else []
