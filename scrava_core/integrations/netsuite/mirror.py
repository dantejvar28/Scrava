import pyodbc
import pandas as pd
import os
import re
import time
import warnings
from dotenv import dotenv_values
from pathlib import Path
from datetime import datetime

from scrava_core.integrations.netsuite import query_constructor as qc
from scrava_core.runtime import resolve_runtime
import uuid

"""
This module provides functions to establish connections to both the NetSuite and local server databases using credentials stored in .env files. 
It includes functions to load credentials, construct connection strings, and get database connections for both environments.
Your SQLServer Credentials should be stored in .env files and should have admin access to the databases
"""



def _quote_identifier(identifier):
    return f"[{str(identifier).replace(']', ']]')}]"

def _nullability_clause(null_ok_value):
    if pd.isna(null_ok_value):
        return "NULL"
    if isinstance(null_ok_value, bool):
        return "NULL" if null_ok_value else "NOT NULL"

    normalized = str(null_ok_value).strip().lower()
    return "NULL" if normalized in ('1', 'true', 't', 'yes', 'y') else "NOT NULL"

def _normalize_column_name(column_name):
    return str(column_name).strip().strip("[]`\"")


_SYSTEM_REGISTER_ID_SQL_TYPE = "VARCHAR(100)"
_SYSTEM_REGISTER_OPERATION_MAX_LENGTH = 100
_PK_LOCK_TIMEOUT_MS = 15000
_PK_MAX_KEY_BYTES = 900
_PK_AUTO_FIX_MAX_ROWS = 250000


def _split_sql_type_declaration(sql_type):
    """
    Splits a SQL type declaration into (base_type, params_text).
    Examples:
        "VARCHAR(255)" -> ("varchar", "255")
        "decimal(18,2)" -> ("decimal", "18,2")
        "varchar" -> ("varchar", "")
    """
    raw = str(sql_type or "").strip().lower()
    if not raw:
        return "", ""

    raw = re.sub(r"\s+", "", raw)
    match = re.match(r"^([a-z0-9_]+)(?:\((.*)\))?$", raw)
    if not match:
        return raw, ""

    base_type = match.group(1)
    params = (match.group(2) or "").strip()
    return base_type, params


def _are_sql_types_equivalent(server_type, query_type):
    """
    Compares server/query SQL types while tolerating missing length/precision on the
    server side (INFORMATION_SCHEMA.DATA_TYPE only returns the base type).
    """
    server_base, server_params = _split_sql_type_declaration(server_type)
    query_base, query_params = _split_sql_type_declaration(query_type)

    if not server_base or not query_base:
        return server_base == query_base

    if server_base != query_base:
        return False

    # For base-type-only server metadata, treat VARCHAR vs VARCHAR(255) as equivalent.
    if not server_params or not query_params:
        return True

    return server_params == query_params


def _estimated_pk_column_bytes(data_type, char_max_length, numeric_precision):
    base_type = str(data_type or "").strip().lower()

    if base_type in {"nvarchar", "nchar"}:
        if char_max_length in (None, -1):
            return None
        return int(char_max_length) * 2
    if base_type in {"varchar", "char", "varbinary", "binary"}:
        if char_max_length in (None, -1):
            return None
        return int(char_max_length)

    fixed_sizes = {
        "bit": 1,
        "tinyint": 1,
        "smallint": 2,
        "int": 4,
        "bigint": 8,
        "real": 4,
        "float": 8,
        "money": 8,
        "smallmoney": 4,
        "date": 3,
        "smalldatetime": 4,
        "datetime": 8,
        "datetime2": 8,
        "time": 5,
        "datetimeoffset": 10,
        "uniqueidentifier": 16,
    }
    if base_type in fixed_sizes:
        return fixed_sizes[base_type]

    if base_type in {"decimal", "numeric"}:
        precision = int(numeric_precision or 18)
        if precision <= 9:
            return 5
        if precision <= 19:
            return 9
        if precision <= 28:
            return 13
        return 17

    # Unknown types are ignored in byte estimation to avoid false negatives.
    return 0


def _validate_pk_key_size(columns_meta, pk_columns):
    total_bytes = 0
    for col in pk_columns:
        row = columns_meta.get(col)
        if row is None:
            continue
        data_type = str(row[1]).strip().lower()
        char_max_length = row[2]
        numeric_precision = row[3]

        estimated_bytes = _estimated_pk_column_bytes(data_type, char_max_length, numeric_precision)
        if estimated_bytes is None:
            return (
                False,
                f"Error defining primary key: la columna '{col}' de tipo {data_type}(MAX) no puede usarse en una PK.",
            )
        total_bytes += int(estimated_bytes)

    if total_bytes > _PK_MAX_KEY_BYTES:
        return (
            False,
            f"Error defining primary key: tamaño estimado de clave {total_bytes} bytes supera el máximo de {_PK_MAX_KEY_BYTES} bytes en SQL Server.",
        )

    return True, ""


def _get_table_row_count(table_name):
    _, local_server_connection = get_connection()
    query = """
    SELECT SUM(ps.row_count)
    FROM sys.dm_db_partition_stats ps
    WHERE ps.object_id = OBJECT_ID(?)
      AND ps.index_id IN (0, 1)
    """

    with local_server_connection as conn:
        cursor = conn.cursor()
        cursor.execute(query, (table_name,))
        row = cursor.fetchone()
        cursor.close()

    if not row or row[0] is None:
        return 0
    return int(row[0])

def _get_server_table_columns(table_name):
    _, local_server_connection = get_connection()
    query = """
    SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, ORDINAL_POSITION
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_NAME = ?
    ORDER BY ORDINAL_POSITION
    """

    with local_server_connection as conn:
        cursor = conn.cursor()
        cursor.execute(query, (table_name,))
        rows = cursor.fetchall()
        cursor.close()

    return [
        {
            "column_name": str(row[0]).strip(),
            "data_type": str(row[1]).strip(),
            "is_nullable": str(row[2]).strip().upper() == 'YES',
            "ordinal_position": int(row[3]),
        }
        for row in rows
    ]

def get_table_column_names(table_name):
    """
    Public wrapper returning the physical column names of a table currently on the server,
    ordered by ORDINAL_POSITION. Used by the UI to offer real mirror columns for PK selection
    instead of relying on the (possibly incomplete/unsaved) query definition.
    """
    return [col["column_name"] for col in _get_server_table_columns(table_name)]

def _resolve_netsuite_query_text(netsuite_query):
    if isinstance(netsuite_query, (str, Path)):
        potential_path = Path(netsuite_query)
        if potential_path.exists() and potential_path.is_file():
            return potential_path.read_text(encoding="utf-8")
        return str(netsuite_query)
    return str(netsuite_query)

def preview_mirror_schema_sync(netsuite_query, mirror_table_name):
    query = _resolve_netsuite_query_text(netsuite_query)
    safe_table_name = str(mirror_table_name).strip()
    staging_table_name = f"{safe_table_name}_Staging"

    if not verify_if_exists_on_server(safe_table_name):
        return {"status": "error", "message": f"La tabla mirror '{safe_table_name}' no existe en el servidor."}

    netsuite_schema_df = map_netsuite_datatypes(get_columns_data_types_from_netsuite(query=query))
    if not isinstance(netsuite_schema_df, pd.DataFrame):
        return {"status": "error", "message": str(netsuite_schema_df)}

    if netsuite_schema_df.empty:
        return {"status": "error", "message": "La query no devolvió metadata de columnas para sincronizar."}

    netsuite_rows = []
    netsuite_lookup = {}
    for row in netsuite_schema_df.itertuples(index=False):
        normalized_name = _normalize_column_name(getattr(row, 'column_name', ''))
        if not normalized_name:
            continue
        normalized_key = normalized_name.lower()
        row_info = {
            "column_name": normalized_name,
            "data_type": str(getattr(row, 'data_type', '')).strip(),
            "null_ok": getattr(row, 'null_ok', True),
        }
        netsuite_lookup[normalized_key] = row_info
        netsuite_rows.append(row_info)

    mirror_columns = _get_server_table_columns(safe_table_name)
    if not mirror_columns:
        return {"status": "error", "message": f"La tabla mirror '{safe_table_name}' no tiene columnas accesibles en INFORMATION_SCHEMA."}

    mirror_lookup = {
        _normalize_column_name(col['column_name']).lower(): col
        for col in mirror_columns
    }
    protected_columns = {'systemid'}
    pk_columns = [_normalize_column_name(col) for col in get_pk_columns_from_table(safe_table_name)]
    pk_lookup = {col.lower() for col in pk_columns}

    add_columns = [
        row_info
        for row_info in netsuite_rows
        if row_info['column_name'].lower() not in mirror_lookup
    ]
    remove_candidates = [
        col['column_name']
        for col in mirror_columns
        if _normalize_column_name(col['column_name']).lower() not in netsuite_lookup
        and _normalize_column_name(col['column_name']).lower() not in protected_columns
    ]
    blocked_pk_columns = [col for col in remove_candidates if col.lower() in pk_lookup]
    removable_columns = [col for col in remove_candidates if col.lower() not in pk_lookup]

    type_mismatches = []
    for mirror_col in mirror_columns:
        mirror_key = _normalize_column_name(mirror_col['column_name']).lower()
        netsuite_col = netsuite_lookup.get(mirror_key)
        if not netsuite_col:
            continue
        if not _are_sql_types_equivalent(mirror_col['data_type'], netsuite_col['data_type']):
            type_mismatches.append({
                "column_name": mirror_col['column_name'],
                "server_type": mirror_col['data_type'],
                "query_type": netsuite_col['data_type'],
                "query_null_ok": bool(netsuite_col.get('null_ok', True)),
                "server_is_nullable": bool(mirror_col.get('is_nullable', True)),
            })

    return {
        "status": "ok",
        "table_name": safe_table_name,
        "staging_table_name": staging_table_name,
        "add_columns": add_columns,
        "removable_columns": removable_columns,
        "blocked_pk_columns": blocked_pk_columns,
        "pk_columns": pk_columns,
        "type_mismatches": type_mismatches,
        "has_changes": bool(add_columns or removable_columns or blocked_pk_columns or type_mismatches),
    }

def sync_mirror_schema(netsuite_query, mirror_table_name, drop_removed_columns=False):
    started_at = time.perf_counter()
    preview = preview_mirror_schema_sync(netsuite_query, mirror_table_name)
    if preview.get("status") != "ok":
        return preview

    blocked_pk_columns = preview.get("blocked_pk_columns", [])
    if blocked_pk_columns:
        return {
            "status": "error",
            "message": (
                "No se puede sincronizar porque la query ya no incluye columnas PK del mirror: "
                f"{', '.join(blocked_pk_columns)}."
            ),
            **preview,
        }

    add_columns = preview.get("add_columns", [])
    removable_columns = preview.get("removable_columns", [])
    type_mismatches = preview.get("type_mismatches", [])
    safe_table_name = preview["table_name"]
    staging_table_name = preview["staging_table_name"]
    existing_table_lookup = {
        safe_table_name: verify_if_exists_on_server(safe_table_name),
        staging_table_name: verify_if_exists_on_server(staging_table_name),
    }

    if not existing_table_lookup.get(staging_table_name, False):
        current_schema_df = map_netsuite_datatypes(get_columns_data_types_from_netsuite(query=_resolve_netsuite_query_text(netsuite_query)))
        if isinstance(current_schema_df, pd.DataFrame):
            create_staging_table_on_server(safe_table_name, current_schema_df)
            existing_table_lookup[staging_table_name] = verify_if_exists_on_server(staging_table_name)

    _, local_server_connection = get_connection()
    applied_additions = []
    applied_removals = []
    applied_type_changes = []
    target_columns_lookup = {}
    target_nullable_lookup = {}

    for target_table in (safe_table_name, staging_table_name):
        if existing_table_lookup.get(target_table, False):
            table_columns = _get_server_table_columns(target_table)
            target_columns_lookup[target_table] = {
                _normalize_column_name(col["column_name"]).lower()
                for col in table_columns
            }
            target_nullable_lookup[target_table] = {
                _normalize_column_name(col["column_name"]).lower(): bool(col.get("is_nullable", True))
                for col in table_columns
            }
        else:
            target_columns_lookup[target_table] = set()
            target_nullable_lookup[target_table] = {}

    with local_server_connection as conn:
        cursor = conn.cursor()
        try:
            for column in add_columns:
                column_name = column["column_name"]
                column_type = str(column["data_type"]).strip()
                for target_table in (safe_table_name, staging_table_name):
                    if not existing_table_lookup.get(target_table, False):
                        continue
                    if column_name.lower() in target_columns_lookup.get(target_table, set()):
                        continue
                    add_query = (
                        f"ALTER TABLE {_quote_identifier(target_table)} "
                        f"ADD {_quote_identifier(column_name)} {column_type} NULL"
                    )
                    cursor.execute(add_query)
                    target_columns_lookup.setdefault(target_table, set()).add(column_name.lower())
                applied_additions.append(column_name)

            if drop_removed_columns:
                for column_name in removable_columns:
                    for target_table in (safe_table_name, staging_table_name):
                        if not existing_table_lookup.get(target_table, False):
                            continue
                        if column_name.lower() not in target_columns_lookup.get(target_table, set()):
                            continue
                        drop_query = (
                            f"ALTER TABLE {_quote_identifier(target_table)} "
                            f"DROP COLUMN {_quote_identifier(column_name)}"
                        )
                        cursor.execute(drop_query)
                        target_columns_lookup.setdefault(target_table, set()).discard(column_name.lower())
                        target_nullable_lookup.setdefault(target_table, {}).pop(column_name.lower(), None)
                    applied_removals.append(column_name)

            for mismatch in type_mismatches:
                column_name = _normalize_column_name(mismatch.get("column_name", ""))
                target_type = str(mismatch.get("query_type", "")).strip()
                if not column_name or not target_type:
                    continue

                for target_table in (safe_table_name, staging_table_name):
                    if not existing_table_lookup.get(target_table, False):
                        continue
                    if column_name.lower() not in target_columns_lookup.get(target_table, set()):
                        continue

                    is_nullable = target_nullable_lookup.get(target_table, {}).get(column_name.lower(), True)
                    nullability_clause = "NULL" if is_nullable else "NOT NULL"
                    alter_query = (
                        f"ALTER TABLE {_quote_identifier(target_table)} "
                        f"ALTER COLUMN {_quote_identifier(column_name)} {target_type} {nullability_clause}"
                    )
                    cursor.execute(alter_query)

                applied_type_changes.append(f"{column_name} -> {target_type}")

            cursor.close()
        except Exception:
            cursor.close()
            raise

    return {
        "status": "ok",
        "message": "Esquema del mirror sincronizado correctamente.",
        "added_columns": applied_additions,
        "removed_columns": applied_removals,
        "altered_columns": applied_type_changes,
        "execution_seconds": round(time.perf_counter() - started_at, 2),
        **preview,
    }

# ===== Cargar credenciales =====
def get_credentials_paths():
    credentials_dir = resolve_runtime().credentials_dir
    Netsuite_env_path = credentials_dir / "NetSuiteCredentials.env"
    local_server_env_path = credentials_dir / "NetsuiteLink.env"
    return Netsuite_env_path, local_server_env_path

def LoadDotEnv(path,engine="SQLserver"):
    """
    Returns: server | database | username | password
    .env file should have the following variables:
    DB_SERVER=your_server
    DB_NAME=your_database
    DB_USER=your_username
    DB_PASS=your_password
    Returns the credentials read from the .env file at the specified path.
    The file is parsed without touching os.environ, because DB_* names are
    shared with the other database connections.
    """
    
    values = dotenv_values(dotenv_path=path)
    if engine == "Netsuite":
        return (
            values.get("NETSUITE_DSN"),
            values.get("NETSUITE_USER"),
            values.get("NETSUITE_PASSWORD"),
        )
    elif engine == "SQLserver":
        return (
            values.get("DB_SERVER"),
            values.get("DB_NAME"),
            values.get("DB_USER"),
            values.get("DB_PASS"),
        )
    else:
        return "Error" 

def construct_connection_string(engine, **credentials):
    """
    Constructs a connection string for SQL Server using the provided credentials.
    Returns the connection string.
    """
    if engine == "Netsuite":
        dsn = credentials["dsn"]
        user = credentials["user"]
        password_netsuite = credentials["password_netsuite"]
        conn_str = f"DSN={dsn};UID={user};PWD={password_netsuite}"
        return conn_str
    if engine == "SQLserver":
        server = credentials["server"]
        database = credentials["database"]
        username = credentials["username"]
        password = credentials["password"]
        conn_str = (
            "Driver={ODBC Driver 17 for SQL Server};"
            f"SERVER={server};DATABASE={database};UID={username};PWD={password};"
            "Encrypt=yes;TrustServerCertificate=yes;"
        )
        return conn_str
    raise ValueError(f"Unsupported engine: {engine}")

def get_connection():
    """
    Returns: Netsuite_connection, local_server_connection
    Establishes a connection to both the NetSuite and local server databases using credentials loaded from their respective .env files.
     - Loads credentials for both databases using LoadDotEnv and get_credentials_paths.
    Returns a connection objects for NetSuite and local server databases.
    """
    Netsuite_env_path, local_server_env_path = get_credentials_paths()
    
    netsuite_dsn, netsuite_user, netsuite_password = LoadDotEnv(Netsuite_env_path, "Netsuite")
    sql_server, sql_database, sql_user, sql_password = LoadDotEnv(local_server_env_path, "SQLserver")

    netsuite_connection = pyodbc.connect(
        construct_connection_string(
            engine="Netsuite",
            dsn=netsuite_dsn,
            user=netsuite_user,
            password_netsuite=netsuite_password,
        ),
        autocommit=True,
    )
    local_server_connection = pyodbc.connect(
        construct_connection_string(
            engine="SQLserver",
            server=sql_server,
            database=sql_database,
            username=sql_user,
            password=sql_password,
        )
    )
    return netsuite_connection, local_server_connection


def get_local_server_connection():
    """
    Returns a connection to the local SQL Server database only.
    """
    _, local_server_env_path = get_credentials_paths()
    sql_server, sql_database, sql_user, sql_password = LoadDotEnv(local_server_env_path, "SQLserver")

    return pyodbc.connect(
        construct_connection_string(
            engine="SQLserver",
            server=sql_server,
            database=sql_database,
            username=sql_user,
            password=sql_password,
        )
    )

def verify_if_exists_on_server(table_name):
    """
    Verifies if a table with the specified name exists on the local server database.
    Returns True if the table exists, False otherwise.
    """
    _, local_server_connection = get_connection()
    query = f"SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = ?"
    with local_server_connection as conn:
        result = pd.read_sql(query, conn, params=(table_name,))
        return not result.empty

def verify_if_exists_on_netsuite(table_name):
    """
    Verifies if a table with the specified name exists on the NetSuite database.
    Returns True if the table exists, False otherwise.
    """
    netsuite_connection, _ = get_connection()
    with netsuite_connection as conn:
        cursor = conn.cursor()
        normalized_table_name = str(table_name).strip().lower()
        cursor.tables(table=table_name)
        rows = cursor.fetchall()
        cursor.close()

        for row in rows:
            row_table_name = getattr(row, "table_name", None)
            if row_table_name is None and len(row) >= 3:
                row_table_name = row[2]

            if str(row_table_name).strip().lower() == normalized_table_name:
                return True

        return False

def create_table_on_server(table_name, columns_schema_df, add_system_register_fk=True, user=None):
    """
    Creates a new table on the local server database with the specified name and schema based on the provided DataFrame.
    The function generates a CREATE TABLE statement based on the DataFrame's columns and their data types, then executes it to create the table.
    """
    if 'column_name' not in columns_schema_df.columns or 'data_type' not in columns_schema_df.columns:
        raise ValueError("columns_schema_df must include 'column_name' and 'data_type' columns")

    # Keep only required fields and include nullability metadata when available.
    required_cols = ['column_name', 'data_type']
    if 'null_ok' in columns_schema_df.columns:
        required_cols.append('null_ok')

    schema_rows = columns_schema_df[required_cols].dropna(subset=['column_name', 'data_type']).copy()
    if schema_rows.empty:
        raise ValueError("No valid column definitions found to create the table")

    def _build_column_definition(row):
        nullable = _nullability_clause(getattr(row, 'null_ok', None))
        return f"{_quote_identifier(row.column_name)} {str(row.data_type).strip()} {nullable}"

    table_name_lower = str(table_name).strip().lower()
    is_system_register_table = table_name_lower in ('systemregister', 'systemregistry')

    # Add SystemID column in non-system tables if not already present.
    has_system_id = schema_rows['column_name'].astype(str).str.strip().str.lower().eq('systemid').any()
    if not is_system_register_table and not has_system_id:
        system_row = {'column_name': 'SystemID', 'data_type': 'NVARCHAR(MAX)'}
        if 'null_ok' in schema_rows.columns:
            system_row['null_ok'] = False
        schema_rows = pd.concat([schema_rows, pd.DataFrame([system_row])], ignore_index=True)

    # Force SystemID type for mirror/staging tables to NVARCHAR(MAX).
    if not is_system_register_table:
        system_id_mask = schema_rows['column_name'].astype(str).str.strip().str.lower().eq('systemid')
        schema_rows.loc[system_id_mask, 'data_type'] = 'NVARCHAR(MAX)'

    columns_with_types = ", ".join(
        _build_column_definition(row)
        for row in schema_rows.itertuples(index=False)
    )

    _, local_server_connection = get_connection()
    if add_system_register_fk and not is_system_register_table:
        ensure_system_registry_table_compatible()

    fk_clause = ""
    if add_system_register_fk and not is_system_register_table:
        # SystemID is NVARCHAR(MAX) in mirror/staging; SQL Server cannot enforce
        # FK to SystemRegister.SystemID (VARCHAR(100)), so skip this FK.
        fk_clause = ""

    create_table_query = f"CREATE TABLE {_quote_identifier(table_name)} ({columns_with_types}{fk_clause})"
    
    with local_server_connection as conn:
        conn.execute(create_table_query)
        register_system_operation(user,table_name,"Table Creation")

def create_staging_table_on_server(base_table_name, columns_schema_df, suffix="_Staging"):
    """
    Creates a staging table on the local server with the same schema as the base table,
    but without foreign key constraints. Intended for bulk loads before UPSERT/MERGE.
    """
    staging_table_name = f"{str(base_table_name).strip()}{suffix}"

    if verify_if_exists_on_server(staging_table_name):
        return f"Staging table '{staging_table_name}' already exists on the local server."

    create_table_on_server(
        table_name=staging_table_name,
        columns_schema_df=columns_schema_df,
        add_system_register_fk=False,
    )
    ensure_systemid_text_type_on_server(staging_table_name)
    return f"Staging table '{staging_table_name}' created successfully on the local server."

def ensure_systemid_text_type_on_server(table_name):
    """
    Ensures SystemID column exists as NVARCHAR(MAX) for mirror/staging tables.
    This keeps batch IDs text-based and avoids NULL coercion issues on inserts.
    """
    _, local_server_connection = get_connection()
    metadata_query = """
    SELECT DATA_TYPE, IS_NULLABLE
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_NAME = ? AND COLUMN_NAME = 'SystemID'
    """

    with local_server_connection as conn:
        cursor = conn.cursor()
        cursor.execute(metadata_query, (table_name,))
        row = cursor.fetchone()

        if row is None:
            cursor.close()
            return

        current_type = str(row[0]).strip().lower()
        is_nullable = str(row[1]).strip().upper() == 'YES'

        if current_type != 'nvarchar':
            nullability_clause = 'NULL' if is_nullable else 'NOT NULL'
            alter_query = (
                f"ALTER TABLE [{str(table_name).replace(']', ']]')}] "
                f"ALTER COLUMN [SystemID] NVARCHAR(MAX) {nullability_clause}"
            )
            cursor.execute(alter_query)

        cursor.close()

def select_netsuite_data(query):
    """
    Executes a SELECT query on the NetSuite database and returns the results as a DataFrame.
    The function establishes a connection to the NetSuite database, executes the provided query, and returns the results in a DataFrame format.
    """
    netsuite_connection, _ = get_connection()
    with netsuite_connection as conn:
        #use pyodbc to execute the query and return the results as a DataFrame
        return pd.read_sql(query, conn)
    
def get_columns_data_types_from_netsuite(query):
    """
    Retrieves the column names and data types of a specified table from the NetSuite database and returns them as a DataFrame.
    The function executes a query to get the column information for the specified table and returns it in a DataFrame format.
    """
    netsuite_connection, _ = get_connection()

    data_types = []
    normalized_query = query.strip().rstrip(";").strip()
    query_with_no_rows = f"SELECT * FROM ({normalized_query}) AS subquery WHERE 1=0"

    with netsuite_connection as conn:
        cursor = conn.cursor()
        # Some NetSuite SQL dialects reject wrapped subqueries with a generic
        # S1000/[400] driver error instead of ProgrammingError (e.g. complex
        # queries with many CASE/CONCAT expressions). Reintentar con la query
        # original para poder seguir leyendo la metadata de columnas.
        try:
            cursor.execute(query_with_no_rows)
        except pyodbc.Error:
            cursor.execute(normalized_query)

        if cursor.description is None:
            cursor.close()
            raise ValueError(
                "La query no devolvió metadata de columnas al ejecutarse en NetSuite."
            )

        for col in cursor.description:
            column_info = {
                "column_name": col[0],
                "data_type": col[1],
                "display_size": col[2],
                "internal_size": col[3],
                "precision": col[4],
                "scale": col[5],
                "null_ok": col[6],
            }
            data_types.append(column_info)
        cursor.close()
    return pd.DataFrame(data_types)
    
def map_netsuite_datatypes(df_columns_types):
    """
    Maps Netsuite data types to SQL Server data types based on the information in the provided DataFrame. 
    The information in the dataframe includes column_name, data_type, display_size, internal_size, precision, scale, and null_ok.
    The function uses this information to determine the appropriate SQL Server data type for each column and returns a 
    DataFrame with the mapped data types.
    """
    if 'data_type' not in df_columns_types.columns:
        return ("Input DataFrame must contain a 'data_type' column for mapping.")
    if 'column_name' not in df_columns_types.columns:
        return ("Input DataFrame must contain a 'column_name' column for mapping.")
    
    df_columns_types = df_columns_types.copy()

    # pyodbc metadata may provide Python type objects (e.g., <class 'str'>),
    # strings, or nulls; normalize everything to a safe lowercase text value.
    df_columns_types['data_type'] = (
        df_columns_types['data_type']
        .apply(lambda value: getattr(value, '__name__', str(value)) if pd.notna(value) else '')
        .astype(str)
        .str.replace("<class '", "", regex=False)
        .str.replace("'>", "", regex=False)
        .str.strip()
        .str.lower()
    )
    try:
        df_columns_types['data_type'] = df_columns_types.apply(
            lambda row:
                'VARCHAR(255)' if row['data_type'] in ('str', 'string') else
                'BIGINT' if row['data_type'] in ('int',) else
                'FLOAT' if row['data_type'] in ('float',) else
                'DATETIME' if row['data_type'] in ('datetime', 'datetime.datetime', 'date') else
                'BIT' if row['data_type'] in ('bool',) else
                'VARCHAR(MAX)' if row['data_type'] in ('object',) else
                'VARCHAR(255)',
            axis=1
        )
    except Exception as e:
        return f"Error during data type mapping (maybe there is some data type not recognized): {e}"
    
    return df_columns_types

def get_netsuite_data(query):
    """Executes a NetSuite query and returns the results as a DataFrame."""
    try:
        netsuite_connection, _ = get_connection()
        with netsuite_connection as conn:
            df = pd.read_sql(query, conn)
            return df
    except Exception as e:
        print("Error connecting to NetSuite or executing query:", e)
        return pd.DataFrame()

def get_pk_columns_from_table(table_name):
    """
    Retrieves the primary key column names for a specified table from the local server database.
    Returns an empty list [] if the table has no primary key defined.
    """
    _, local_server_connection = get_connection()
    query = """
    SELECT KU.COLUMN_NAME
    FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS AS TC
    JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE AS KU
        ON TC.CONSTRAINT_TYPE = 'PRIMARY KEY'
        AND TC.CONSTRAINT_NAME = KU.CONSTRAINT_NAME
        AND KU.TABLE_NAME = ?
    """
    with local_server_connection as conn:
        cursor = conn.cursor()
        cursor.execute(query, (table_name,))
        rows = cursor.fetchall()
        cursor.close()
        return [row[0] for row in rows]
        
def sql_link_table_creator(netsuite_query, mirror_table_name,user=None):
    """
    Receives a Netsuite Query Path.
    Creates a mirror table on the local server database based on the schema of the results from a NetSuite query.
    The function retrieves the column names and data types from the NetSuite query results, maps the NetSuite data types to SQL Server data types, 
    checks if a table with the specified name already exists on the local server, and creates a new table with the appropriate schema if it does not exist.
    Also creates a foreign key relationship with the SystemRegister table if the created table is not the SystemRegister itself.
    At last it creates a record on QueryCorrespondence table with the mirror table name and the corresponding query.
    Returns a message indicating whether the table was created or already exists.
    """
    if isinstance(netsuite_query, (str, Path)):
        potential_path = Path(netsuite_query)
        if potential_path.exists() and potential_path.is_file():
            query = potential_path.read_text(encoding="utf-8")
            correspondence_query_reference = str(potential_path)
        else:
            query = str(netsuite_query)
            correspondence_query_reference = str(netsuite_query)
    else:
        query = str(netsuite_query)
        correspondence_query_reference = str(netsuite_query)

    columns_schema_df = get_columns_data_types_from_netsuite(query=query)
    mapped_columns_schema_df = map_netsuite_datatypes(columns_schema_df)
    
    table_creation_message = ""
    if not verify_if_exists_on_server(mirror_table_name):
        create_table_on_server(mirror_table_name, mapped_columns_schema_df,user=user)
        table_creation_message = f"Table '{mirror_table_name}' created successfully on the local server."
    else:
        table_creation_message = f"Table '{mirror_table_name}' already exists on the local server."

    staging_creation_message = create_staging_table_on_server(mirror_table_name, mapped_columns_schema_df)

    if not verify_if_exists_on_server("QueryCorrespondence"):
        create_correspondence_query_to_table()
        insert_into_correspondence_table(mirror_table_name, correspondence_query_reference)
    else:
        _, local_server_connection = get_connection()
        insert_into_correspondence_table(mirror_table_name, correspondence_query_reference)

    return f"{table_creation_message} {staging_creation_message}"

def check_system_reg_table_exists(table_name="SystemRegister"):
    """
    Checks if the system register table exists on the local server database.
    Returns True if the table exists, False otherwise.
    """
    return verify_if_exists_on_server(table_name)


def ensure_system_registry_table_compatible():
    """
    Ensures SystemRegister exists and that SystemID can be used as PK/index.
    SQL Server does not allow VARCHAR(MAX)/NVARCHAR(MAX) for PK columns.
    """
    if not check_system_reg_table_exists('SystemRegister'):
        return create_system_registry_table()

    _, local_server_connection = get_connection()
    metadata_query = """
    SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_NAME = 'SystemRegister' AND COLUMN_NAME = 'SystemID'
    """

    with local_server_connection as conn:
        cursor = conn.cursor()
        cursor.execute(metadata_query)
        row = cursor.fetchone()

        if row is None:
            cursor.close()
            return "Error: 'SystemRegister' existe pero no tiene la columna 'SystemID'."

        current_type = str(row[0]).strip().lower()
        current_length = row[1]
        is_nullable = str(row[2]).strip().upper() == 'YES'

        needs_type_fix = (
            current_type not in ('varchar', 'nvarchar')
            or current_length in (None, -1)
            or int(current_length) > 100
        )

        if needs_type_fix:
            cursor.execute("SELECT MAX(LEN(CAST([SystemID] AS VARCHAR(MAX)))) FROM [SystemRegister]")
            max_len_row = cursor.fetchone()
            max_len = int(max_len_row[0]) if max_len_row and max_len_row[0] is not None else 0
            if max_len > 100:
                cursor.close()
                return (
                    "Error: no se puede convertir SystemRegister.SystemID a VARCHAR(100) "
                    f"porque hay valores de longitud {max_len}."
                )

        if needs_type_fix or is_nullable:
            cursor.execute(
                f"ALTER TABLE [SystemRegister] ALTER COLUMN [SystemID] {_SYSTEM_REGISTER_ID_SQL_TYPE} NOT NULL"
            )

        existing_pk_columns = [_normalize_column_name(col).lower() for col in get_pk_columns_from_table('SystemRegister')]
        if len(existing_pk_columns) == 0:
            cursor.execute("ALTER TABLE [SystemRegister] ADD PRIMARY KEY ([SystemID])")
        elif 'systemid' not in existing_pk_columns:
            cursor.close()
            return (
                "Error: 'SystemRegister' ya tiene una PK distinta y no incluye 'SystemID'. "
                "Revisa la PK actual antes de continuar."
            )

        cursor.close()

    return "'SystemRegister' verificado y compatible."

def create_system_registry_table():
    """
    Creates the 'SystemRegister' table on the local server database if it does not already exist.
    Returns a message indicating whether the table was created or already exists.
    """
    if not check_system_reg_table_exists('SystemRegister'):
        _, local_server_connection = get_connection()
        create_table_query = """
        CREATE TABLE [SystemRegister] (
            [SystemID] VARCHAR(100) NOT NULL PRIMARY KEY,
            [Usuario] VARCHAR(255) NULL,
            [Fecha] DATE NULL,
            [Hora] TIME NULL,
            [TableName] VARCHAR(255) NULL,
            [Operation] VARCHAR(100) NULL
        )
        """
        with local_server_connection as conn:
            conn.execute(create_table_query)
        return "'SystemRegister' table created successfully on the local server."
    else:
        return "'SystemRegister' table already exists on the local server."

def create_correspondence_query_to_table():
    """
    Creates a table in db in case that this does not exist, the table will have the following columns: ID,TableName, CorrespondingQuery,UpdateBehavior. Update behavior will contain a JSON
    with the behavior that the mirror table should have when an update is performed.
    """
    _, local_server_connection = get_connection()
    create_table_query = """
    CREATE TABLE [QueryCorrespondence] (
        [ID] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
        [TableName] VARCHAR(255) NOT NULL,
        [CorrespondingQuery] VARCHAR(MAX) NOT NULL,
        [UpdateBehavior] VARCHAR(MAX) NULL
    )
    """
    try:
        if not verify_if_exists_on_server("QueryCorrespondence"):
            with local_server_connection as conn:
                conn.execute(create_table_query)
                return "'QueryCorrespondence' table created successfully on the local server."
        else:
            return "'QueryCorrespondence' table already exists on the local server."
    except Exception as e:
        return f"Error during table creation: {e}"
    
def insert_data_on_staging_table(df, base_table_name):
    """
    Inserts data from a DataFrame into the staging table on the local server database.
    The function truncates the staging table, constructs an INSERT statement based on the DataFrame's columns, and executes it to load the data into the staging table.
    """
    system_insert_id=f"SYS_STG_INSERT{uuid.uuid4().hex[:8]}_date_{pd.Timestamp.now().strftime('%Y%m%d%H%M%S')}"
    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame")

    _, local_server_connection = get_connection()
    staging_table_name = f"{str(base_table_name).strip()}_Staging"

    if not verify_if_exists_on_server(staging_table_name):
        raise ValueError(f"Staging table '{staging_table_name}' does not exist on the local server.")

    # Backward compatibility for already-created staging tables with wrong SystemID type.
    ensure_systemid_text_type_on_server(staging_table_name)

    if df.empty:
        print("Empty DataFrame - staging table will not be loaded.")
        return 0

    sanitized_df = df.copy()
    sanitized_df = sanitized_df.replace([pd.NA, float('inf'), float('-inf')], None)

    # Read real SQL column metadata to coerce values before executemany.
    schema_query = """
    SELECT COLUMN_NAME, DATA_TYPE
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_NAME = ?
    ORDER BY ORDINAL_POSITION
    """

    with local_server_connection as conn:
        schema_cursor = conn.cursor()
        schema_cursor.execute(schema_query, (staging_table_name,))
        schema_rows = schema_cursor.fetchall()
        schema_cursor.close()

    if not schema_rows:
        raise ValueError(f"No se encontró metadata de columnas para la tabla '{staging_table_name}'.")

    sql_columns = [row[0] for row in schema_rows]
    sql_types_by_column = {row[0]: str(row[1]).strip().lower() for row in schema_rows}

    # Keep only columns that exist in SQL table and align order to avoid RPC parameter mismatches.
    common_columns = [col for col in sql_columns if col in sanitized_df.columns]
    if 'SystemID' in sql_columns and 'SystemID' not in common_columns:
        common_columns.append('SystemID')

    if not common_columns:
        raise ValueError(
            f"Ninguna columna del DataFrame existe en '{staging_table_name}'. "
            f"Columnas DF: {list(sanitized_df.columns)}"
        )

    # Populate SystemID as text for this batch when the staging table defines it.
    if 'SystemID' in common_columns:
        system_id_value = system_insert_id
        if 'SystemID' not in sanitized_df.columns:
            sanitized_df['SystemID'] = system_id_value
        else:
            missing_system_id_mask = sanitized_df['SystemID'].apply(
                lambda value: pd.isna(value) or (isinstance(value, str) and not value.strip())
            )
            sanitized_df.loc[missing_system_id_mask, 'SystemID'] = system_id_value

    sanitized_df = sanitized_df.reindex(columns=common_columns).copy()

    float_types = {'float', 'real'}
    decimal_types = {'decimal', 'numeric', 'money', 'smallmoney'}
    int_types = {'bigint', 'int', 'smallint', 'tinyint'}
    bit_types = {'bit'}
    datetime_types = {'date', 'datetime', 'datetime2', 'smalldatetime', 'time', 'datetimeoffset'}

    def _normalize_text_number(value):
        if value is None or pd.isna(value):
            return None
        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                return None
            return normalized.replace(',', '.')
        return value

    for col in common_columns:
        sql_type = sql_types_by_column.get(col, '')
        series = sanitized_df[col].apply(_normalize_text_number)

        if sql_type in float_types or sql_type in decimal_types:
            series = pd.to_numeric(series, errors='coerce')
        elif sql_type in int_types:
            series = pd.to_numeric(series, errors='coerce').round(0)
        elif sql_type in bit_types:
            series = series.apply(
                lambda x: None if x is None else (
                    1 if str(x).strip().lower() in {'1', 'true', 't', 'yes', 'y'}
                    else 0 if str(x).strip().lower() in {'0', 'false', 'f', 'no', 'n'}
                    else None
                )
            )
        elif sql_type in datetime_types:
            series = pd.to_datetime(series, errors='coerce')

        sanitized_df[col] = series

    sanitized_df = sanitized_df.where(pd.notna(sanitized_df), None)

    def _quote_identifier(identifier):
        return f"[{str(identifier).replace(']', ']]')}]"

    columns = sanitized_df.columns.tolist()
    quoted_columns = ", ".join(_quote_identifier(column) for column in columns)
    placeholders = ", ".join(["?"] * len(columns))

    truncate_query = f"TRUNCATE TABLE {_quote_identifier(staging_table_name)}"
    insert_query = (
        f"INSERT INTO {_quote_identifier(staging_table_name)} ({quoted_columns}) "
        f"VALUES ({placeholders})"
    )

    def _to_db_value(value):
        # pyodbc expects None for SQL NULL; NaN/NaT can break numeric RPC params.
        if pd.isna(value):
            return None
        # Convert numpy scalar values to native Python scalars.
        if hasattr(value, "item"):
            try:
                return value.item()
            except Exception:
                return value
        return value

    records = [
        tuple(_to_db_value(value) for value in row)
        for row in sanitized_df.itertuples(index=False, name=None)
    ]

    with local_server_connection as conn:
        cursor = conn.cursor()
        try:
            cursor.execute(truncate_query)
            cursor.executemany(insert_query, records)
        except pyodbc.Error as e:
            error_message = str(e)
            parameter_match = re.search(r"Parameter\s+(\d+)", error_message, flags=re.IGNORECASE)
            if parameter_match:
                parameter_position = int(parameter_match.group(1)) - 1
                if 0 <= parameter_position < len(columns):
                    error_column = columns[parameter_position]
                    raise ValueError(
                        f"Error al insertar en staging. Columna problemática: '{error_column}' "
                        f"(parámetro {parameter_position + 1}). Detalle driver: {error_message}"
                    ) from e
            raise
        finally:
            cursor.close()

    print(f"{len(records)} rows inserted into '{staging_table_name}'.")
    return len(records)
    
def upsert_from_staging_to_main(
    table_name, pk_columns=None, 
    key_column=None, 
    df=None, 
    user=None, 
    operation="Upsert Data", 
    allow_deletions=False, 
    cleanup_unmatched=False, 
    date_column=None, 
    days_back=60
    ):
    """
    Upserts data from staging to main table.

    Supported usages:
    1) New flow (recommended):
       upsert_from_staging_to_main(table_name="MyTable", pk_columns=["ID"]) -> MERGE from MyTable_Staging into MyTable.
    2) Backward compatible flow:
       upsert_from_staging_to_main(table_name="MyTable", key_column="ID", df=<DataFrame>)
       builds a parameterized UPSERT query from a DataFrame.
    
    Args:
        table_name: Name of the target table.
        pk_columns: Primary key column(s) for the MERGE.
        key_column: Backward compatibility - single PK column.
        df: Optional DataFrame for backward compatibility mode.
        user: User performing the operation (for audit).
        operation: Operation description (default: "Upsert Data").
        allow_deletions: If True, adds WHEN NOT MATCHED BY SOURCE THEN DELETE to MERGE.
                        Useful for full-sync scenarios where rows not in staging should be deleted.
                        Default: False (safe - preserves unmatched rows).
        cleanup_unmatched: If True, deletes records from main that aren't in staging.
                          If date_column is provided, deletes unmatched records within the
                          date period. If date_column is None, falls back to a full deletion
                          (WHEN NOT MATCHED BY SOURCE THEN DELETE), useful for complete refreshes.
                          Runs AFTER MERGE, before staging truncate. Default: False.
        date_column: DateTime column name to filter deletion period (e.g., "FechaActualizacion").
                    Optional. Only used if cleanup_unmatched=True.
        days_back: How many days back to look for unmatched deletions (default: 60).
                  Only used if cleanup_unmatched=True and date_column is provided.
    """
    local_server_connection = get_local_server_connection()

    # Backward compatibility with previous signature that used a DataFrame.
    if df is not None:
        resolved_pk = key_column
        if resolved_pk is None and pk_columns is not None:
            if isinstance(pk_columns, (list, tuple)):
                if len(pk_columns) == 0:
                    raise ValueError("pk_columns está vacío.")
                resolved_pk = pk_columns[0]
            else:
                resolved_pk = pk_columns

        if not resolved_pk:
            raise ValueError("Debes proporcionar key_column o pk_columns para el UPSERT con DataFrame.")

        # QueryConstructor signature: upsert_query_constructor(df, table_name, pk_column)
        upsert_query = qc.upsert_query_constructor(df, table_name, resolved_pk)
        with local_server_connection as conn:
            cursor = conn.cursor()
            cursor.execute(upsert_query)
            cursor.close()
        return "UPSERT ejecutado correctamente desde DataFrame."

    resolved_pk_columns = pk_columns if pk_columns is not None else key_column
    if resolved_pk_columns is None:
        raise ValueError("Debes proporcionar pk_columns o key_column para realizar MERGE desde staging.")

    if isinstance(resolved_pk_columns, str):
        resolved_pk_columns = [resolved_pk_columns]
    elif isinstance(resolved_pk_columns, tuple):
        resolved_pk_columns = list(resolved_pk_columns)

    resolved_pk_columns = [str(col).strip() for col in resolved_pk_columns if str(col).strip()]
    if len(resolved_pk_columns) == 0:
        raise ValueError("No hay columnas PK válidas para realizar MERGE.")

    safe_table_name = str(table_name).strip()
    safe_staging_table_name = f"{safe_table_name}_Staging"

    def _quote_identifier(identifier):
        return f"[{str(identifier).replace(']', ']]')}]"

    def _fetch_columns(connection, target_table):
        query = """
        SELECT COLUMN_NAME
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_NAME = ?
        ORDER BY ORDINAL_POSITION
        """
        cursor = connection.cursor()
        cursor.execute(query, (target_table,))
        rows = cursor.fetchall()
        cursor.close()
        return [str(row[0]).strip() for row in rows]

    with local_server_connection as conn:
        main_columns = _fetch_columns(conn, safe_table_name)
        staging_columns = _fetch_columns(conn, safe_staging_table_name)

        if not main_columns:
            raise ValueError(f"No se encontraron columnas para la tabla principal '{safe_table_name}'.")
        if not staging_columns:
            raise ValueError(f"No se encontraron columnas para la tabla staging '{safe_staging_table_name}'.")

        common_columns = [col for col in main_columns if col in staging_columns]
        if not common_columns:
            raise ValueError(
                f"No hay columnas en común entre '{safe_table_name}' y '{safe_staging_table_name}'."
            )

        missing_pk = [pk for pk in resolved_pk_columns if pk not in common_columns]
        if missing_pk:
            raise ValueError(
                f"Las columnas PK {missing_pk} no existen en ambas tablas ({safe_table_name} y {safe_staging_table_name})."
            )

        on_clause = " AND ".join(
            f"target.{_quote_identifier(pk)} = source.{_quote_identifier(pk)}"
            for pk in resolved_pk_columns
        )

        update_columns = [col for col in common_columns if col not in resolved_pk_columns]
        update_clause = ", ".join(
            f"target.{_quote_identifier(col)} = source.{_quote_identifier(col)}"
            for col in update_columns
        )

        insert_columns_sql = ", ".join(_quote_identifier(col) for col in common_columns)
        insert_values_sql = ", ".join(f"source.{_quote_identifier(col)}" for col in common_columns)

        merge_query = f"""
        MERGE INTO {_quote_identifier(safe_table_name)} AS target
        USING {_quote_identifier(safe_staging_table_name)} AS source
        ON {on_clause}
        """

        if update_clause:
            merge_query += f"\nWHEN MATCHED THEN\n    UPDATE SET {update_clause}"

        merge_query += (
            f"\nWHEN NOT MATCHED BY TARGET THEN\n"
            f"    INSERT ({insert_columns_sql})\n"
            f"    VALUES ({insert_values_sql})"
        )
        
        # If cleanup is requested without a date_column, there is no period to filter by:
        # fall back to a full deletion of unmatched records (complete-refresh scenario).
        effective_allow_deletions = allow_deletions or (cleanup_unmatched and not date_column)

        # Add deletion clause if allow_deletions is True
        if effective_allow_deletions:
            merge_query += "\nWHEN NOT MATCHED BY SOURCE THEN\n    DELETE"
        
        merge_query += ";"

        cursor = None
        try:
            cursor = conn.cursor()
            cursor.execute(f"SET LOCK_TIMEOUT {_PK_LOCK_TIMEOUT_MS}")
            cursor.execute(merge_query)
            cursor.close()

            # Clean up unmatched records within period if requested.
            # When cleanup is requested without a date_column, deletion was already
            # handled by the full-deletion MERGE clause above.
            if cleanup_unmatched and date_column:
                conn.commit()
                cleanup_result = delete_unmatched_in_period(
                    table_name=safe_table_name,
                    staging_table=safe_staging_table_name,
                    pk_columns=resolved_pk_columns,  # Support single or composite PKs
                    date_column=date_column,
                    days_back=days_back,
                    user=user,
                    check_indexes=True  # Verify indexes before execution
                )

                if cleanup_result.get("status") == "error":
                    raise ValueError(f"Cleanup failed: {cleanup_result.get('message')}")
                elif cleanup_result.get("status") == "warning":
                    print(f"Warning: {cleanup_result.get('message')}")

            #clear staging table after merge and cleanup
            cursor = conn.cursor()
            cursor.execute(f"TRUNCATE TABLE {_quote_identifier(safe_staging_table_name)}")
            cursor.close()
            conn.commit()
            result = True
        except pyodbc.Error as e:
            error_message = str(e)
            result = False
            raise ValueError(f"Error al ejecutar MERGE: {error_message}") from e
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    pass

    register_system_operation(user,table_name,operation)
    
    return result

def _ensure_index_exists(cursor, table_name, columns, index_name_hint):
    """
    Verifica si existe un índice utilizable sobre las columnas dadas
    (como primera columna, al menos). No crea nada automáticamente:
    solo informa si falta, para que la creación sea una decisión manual
    (crear índices sobre tablas de 300M+ filas sin supervisión puede
    causar bloqueos largos y consumo de espacio inesperado).
    
    Returns:
        bool: True si parece existir un índice adecuado, False si no.
    """
    first_col = columns[0]
    check_query = """
    SELECT COUNT(*)
    FROM sys.index_columns ic
    JOIN sys.indexes i ON ic.object_id = i.object_id AND ic.index_id = i.index_id
    JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id
    WHERE ic.object_id = OBJECT_ID(?)
      AND ic.key_ordinal = 1
      AND c.name = ?
    """
    cursor.execute(check_query, (table_name, first_col))
    count = cursor.fetchone()[0]
    return count > 0


def resolve_mirror_column_reference(query_text, column_reference):
    """
    Mapea la referencia de una columna desde el contexto de la query al nombre
    real que usa la tabla espejo/staging local:
      - Si la columna tiene un alias definido, ese es el nombre real.
      - Si no tiene alias, se usa el nombre físico sin el prefijo de tabla
        (ej: 'TR.TRANDATE' -> 'TRANDATE').
    Si no puede resolverse, devuelve la referencia tal cual.
    """
    reference = str(column_reference or "").strip()
    if not reference:
        return ""

    try:
        columns, *_ = qc.DisassembleQuery(query_text)
    except Exception:
        return reference

    normalized = reference.lower()
    for col in columns or []:
        alias = str(col.get("alias") or "").strip()
        if alias and alias.lower() == normalized:
            return alias
    for col in columns or []:
        physical = str(col.get("column") or "").strip()
        if physical and physical.lower() == normalized:
            alias = str(col.get("alias") or "").strip()
            if alias:
                return alias
            return physical.rsplit(".", 1)[-1].strip()
    return reference


def ensure_index_on_table(table_name, columns, index_name=None, user=None):
    """
    Crea un índice NONCLUSTERED sobre las columnas indicadas si no existe ya un
    índice utilizable (con primera columna clave igual a columns[0]).

    Es el índice que necesita la limpieza de sobrantes por período: sin un índice
    cuyo primer campo sea la columna de fecha, delete_unmatched_in_period se
    saltea por seguridad (check_indexes=True) para evitar full scans en tablas
    grandes.

    Returns:
        str: mensaje descriptivo del resultado.
    """
    safe_table_name = str(table_name or "").strip()
    if not safe_table_name:
        return "Nombre de tabla inválido."

    if isinstance(columns, str):
        columns = [columns]
    clean_columns = [str(col).strip().strip("[]`\"") for col in (columns or []) if str(col).strip()]
    if not clean_columns:
        return "No se indicaron columnas para el índice."

    if not verify_if_exists_on_server(safe_table_name):
        return f"La tabla '{safe_table_name}' no existe en el servidor local."

    with get_local_server_connection() as conn:
        cursor = conn.cursor()

        existing_query = """
        SELECT COLUMN_NAME
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_NAME = ?
        """
        cursor.execute(existing_query, (safe_table_name,))
        existing_cols = {str(row[0]).strip() for row in cursor.fetchall()}
        missing = [col for col in clean_columns if col not in existing_cols]
        if missing:
            cursor.close()
            return f"La tabla '{safe_table_name}' no tiene las columnas: {missing}."

        if _ensure_index_exists(cursor, safe_table_name, clean_columns, "cleanup_idx"):
            cursor.close()
            return (
                f"Ya existe un índice utilizable con '{clean_columns[0]}' "
                f"como primera columna en '{safe_table_name}'."
            )

        default_name = f"IX_{safe_table_name}_{'_'.join(clean_columns)}"
        final_name = (str(index_name or "").strip() or default_name)[:128]

        name_check_query = """
        SELECT COUNT(*) FROM sys.indexes
        WHERE object_id = OBJECT_ID(?) AND name = ?
        """
        cursor.execute(name_check_query, (safe_table_name, final_name))
        if cursor.fetchone()[0] > 0:
            final_name = f"{final_name}_{uuid.uuid4().hex[:6]}"

        quoted_cols = ", ".join(_quote_identifier(col) for col in clean_columns)
        cursor.execute(
            f"CREATE NONCLUSTERED INDEX {_quote_identifier(final_name)} "
            f"ON {_quote_identifier(safe_table_name)} ({quoted_cols})"
        )
        cursor.close()

    register_system_operation(
        user or "System",
        safe_table_name,
        f"Ensure index {final_name} on ({', '.join(clean_columns)})",
    )
    return (
        f"Índice '{final_name}' creado sobre ({', '.join(clean_columns)}) "
        f"en '{safe_table_name}'."
    )


def delete_unmatched_in_period(
    table_name,
    staging_table,
    pk_columns,
    date_column,
    days_back=60,
    user=None,
    check_indexes=True,
):
    """
    Deletes records from main table that:
    - Exist in main table but NOT in staging table
    - Have a date within the last N days (in date_column)
    
    Optimized for large datasets (100M+) using LEFT JOIN + batch DELETE.
    Supports single-column or composite primary keys.
    
    Args:
        table_name: Main table name (e.g., "Facturas")
        staging_table: Staging table name (e.g., "Facturas_Staging")
        pk_columns: PK column name (str) or list of columns for composite PK
                    (e.g., "FacturaID" or ["FacturaID", "Sucursal"])
        date_column: DateTime column to filter by period (e.g., "FechaActualizacion")
        days_back: How many days back to look for deletions (default: 60)
        user: User performing the operation (for audit)
        check_indexes: If True, verifies that adequate indexes exist on
                        date_column (main table) and pk_columns (staging)
                        before running, and returns a warning instead if missing
                        (avoids full scans on huge tables)
    
    Returns:
        Dictionary with deletion summary: {"status": "ok"/"warning"/"error", "deleted_count": N, "message": "..."}
    """
    local_server_connection = get_local_server_connection()

    safe_table_name = str(table_name).strip()
    safe_staging_table = str(staging_table).strip()
    safe_date_column = str(date_column).strip()
    
    # Normalize pk_columns to list, supporting single or composite PK
    if isinstance(pk_columns, str):
        pk_columns = [pk_columns]
    safe_pk_columns = [str(c).strip() for c in pk_columns]
    
    pk_select_list = ", ".join(f"m.[{c}]" for c in safe_pk_columns)
    pk_temp_cols = ", ".join(f"[{c}]" for c in safe_pk_columns)
    join_condition = " AND ".join(
        f"s.[{c}] = m.[{c}]" for c in safe_pk_columns
    )
    delete_join_condition = " AND ".join(
        f"t.[{c}] = dc.[{c}]" for c in safe_pk_columns
    )
    
    try:
        with local_server_connection as conn:
            cursor = conn.cursor()
            cursor.execute(f"SET LOCK_TIMEOUT {_PK_LOCK_TIMEOUT_MS}")
            total_deleted = 0
            
            # Step 0: Index verification (optional but recommended)
            if check_indexes:
                main_ok = _ensure_index_exists(
                    cursor, safe_table_name, [safe_date_column], "date_idx"
                )
                staging_ok = _ensure_index_exists(
                    cursor, safe_staging_table, safe_pk_columns, "pk_idx"
                )
                if not main_ok or not staging_ok:
                    missing = []
                    if not main_ok:
                        missing.append(
                            f"'{safe_table_name}' on column '{safe_date_column}'"
                        )
                    if not staging_ok:
                        missing.append(
                            f"'{safe_staging_table}' on column(s) {safe_pk_columns}"
                        )
                    cursor.close()
                    result = {
                        "status": "warning",
                        "deleted_count": 0,
                        "message": (
                            "Missing indexes on: "
                            + "; ".join(missing)
                            + ". Operation could be extremely slow on large tables. "
                            "Create indexes first, or call with check_indexes=False to force execution."
                        ),
                    }
                    conn.commit()
                    register_system_operation(
                        user,
                        safe_table_name,
                        f"Delete Unmatched Period ({days_back} days) - WARNING: Missing indexes. Operation skipped.",
                    )
                    return result
            
            # Step 1: Materialize candidates into temp table using SELECT INTO
            # so columns inherit real PK data types (avoids nvarchar(max) index error)
            create_temp_query = f"""
            IF OBJECT_ID('tempdb..#DeleteCandidates') IS NOT NULL
                DROP TABLE #DeleteCandidates;

            SELECT {pk_select_list}
            INTO #DeleteCandidates
            FROM {_quote_identifier(safe_table_name)} m
            WHERE 1 = 0;
            """

            cursor.execute(create_temp_query)

            insert_candidates_query = f"""
            INSERT INTO #DeleteCandidates ({pk_temp_cols})
            SELECT {pk_select_list}
            FROM {_quote_identifier(safe_table_name)} m
            WHERE m.[{safe_date_column}] >= DATEADD(DAY, -?, CAST(GETDATE() AS DATE))
              AND NOT EXISTS (
                SELECT 1
                FROM {_quote_identifier(safe_staging_table)} s WITH (NOLOCK)
                WHERE {join_condition}
              );
            """

            cursor.execute(insert_candidates_query, (int(days_back),))
            
            # Create clustered index on temp table (if type allows it)
            try:
                cursor.execute(f"""
                    IF NOT EXISTS (
                        SELECT 1 FROM sys.columns
                        WHERE object_id = OBJECT_ID('tempdb..#DeleteCandidates')
                          AND (max_length = -1 OR system_type_id IN (34, 35, 99))
                    )
                    CREATE CLUSTERED INDEX IX_DC ON #DeleteCandidates ({pk_temp_cols})
                """)
            except Exception:
                pass  # Non-indexable type — temp table scan still fast enough
            
            # Step 2: Count candidates
            cursor.execute("SELECT COUNT(*) FROM #DeleteCandidates")
            candidate_count = cursor.fetchone()[0]
            
            if candidate_count == 0:
                cursor.close()
                result = {
                    "status": "ok",
                    "deleted_count": 0,
                    "message": (
                        f"No unmatched records to delete from '{safe_table_name}' "
                        f"within the last {days_back} days."
                    ),
                }
            else:
                # Delete in batches to avoid long locks
                batch_size = 50000
                while True:
                    delete_batch_query = f"""
                    DELETE TOP ({batch_size}) t
                    FROM {_quote_identifier(safe_table_name)} t
                    JOIN #DeleteCandidates dc ON {delete_join_condition}
                    """
                    cursor.execute(delete_batch_query)
                    batch_deleted = cursor.rowcount
                    total_deleted += batch_deleted
                    
                    if batch_deleted < batch_size:
                        break
                
                cursor.execute("DROP TABLE #DeleteCandidates")
                cursor.close()
                
                result = {
                    "status": "ok",
                    "deleted_count": total_deleted,
                    "message": (
                        f"Deleted {total_deleted} unmatched records from '{safe_table_name}' "
                        f"within the last {days_back} days "
                        f"(processed in {(total_deleted + batch_size - 1) // batch_size} batches)."
                    ),
                }

            conn.commit()
            register_system_operation(
                user,
                safe_table_name,
                f"Delete Unmatched Period ({days_back} days) - {total_deleted} rows",
            )

            return result
    
    except Exception as e:
        error_msg = f"Error al eliminar sobrantes: {str(e)}"
        register_system_operation(
            user,
            safe_table_name,
            f"Delete Unmatched Period ({days_back} days) - ERROR: {error_msg}",
        )
        return {"status": "error", "message": error_msg}


def get_netsuite_data(netsuite_query):
    """
    Executes a NetSuite query and returns the results as a DataFrame.
    The function establishes a connection to the NetSuite database, executes the provided query, and returns the results in a DataFrame format.
    """
    try:
        netsuite_connection, _ = get_connection()
        with netsuite_connection as conn:
            df = pd.read_sql(netsuite_query, conn)
            return df
    except Exception as e:
        print("Error al conectar o ejecutar consulta:", e)
        return pd.DataFrame()

def get_correspondence_table_data():
    """
    Retrieves the data from the 'QueryCorrespondence' table on the local server database and returns it as a DataFrame.
    The function executes a query to get all records from the 'QueryCorrespondence' table and returns the results in a DataFrame format.
    """
    local_server_connection = get_local_server_connection()
    query = "SELECT * FROM QueryCorrespondence"
    with local_server_connection as conn:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r"pandas only supports SQLAlchemy connectable.*",
                category=UserWarning,
            )
            df = pd.read_sql(query, conn)
        return df    

def delete_mirror_and_staging_tables(table_name):
    """
    Deletes the mirror and staging tables with the specified name from the local server database.
    The function executes DROP TABLE statements to remove both the mirror and staging tables from the local server database.
    Returns a message indicating whether the tables were deleted or if any errors occurred.
    And also deletes the record from QueryCorrespondence table that corresponds to the deleted tables.
    """
    _, local_server_connection = get_connection()
    mirror_table_query = f"DROP TABLE IF EXISTS [{str(table_name).strip()}]"
    staging_table_query = f"DROP TABLE IF EXISTS [{str(table_name).strip()}_Staging]"

    with local_server_connection as conn:
        try:
            conn.execute(mirror_table_query)
            conn.execute(staging_table_query)
            conn.execute(mirror_table_query)
            conn.execute(staging_table_query)
            delete_query = f"DELETE FROM QueryCorrespondence WHERE TableName = ?"
            conn.execute(delete_query, (table_name,))
            return f"Tables '{table_name}' and '{table_name}_Staging' deleted successfully from the local server."
        except Exception as e:
            return f"Error deleting tables: {e}"

def insert_into_correspondence_table(table_name, query_path):
    """
    Inserts a new record into the 'QueryCorrespondence' table with the specified table name and query path.
    The function executes an INSERT statement to add a new record to the 'QueryCorrespondence' table with the provided values.
    """
    _, local_server_connection = get_connection()
    insert_query = f"INSERT INTO QueryCorrespondence (TableName, CorrespondingQuery) VALUES (?, ?)"
    with local_server_connection as conn:
        conn.execute(insert_query, (table_name, query_path))

def get_query_real_path(query_name):
    """
    Returns the real path of a query file given its name by searching the data on correspondence table.
    """
    correspondence_df = get_correspondence_table_data()
    matching_row = correspondence_df[
        correspondence_df["TableName"].astype(str).str.strip().str.lower()
        == str(query_name).strip().lower()
    ]
    if not matching_row.empty:
        raw_reference = str(matching_row.iloc[0]["CorrespondingQuery"] or "").strip()
        if not raw_reference:
            return f"Query path for table '{query_name}' is empty."

        candidate_path = Path(raw_reference)
        if candidate_path.exists() and candidate_path.is_file():
            normalized_parts = [part.lower() for part in candidate_path.parts]
            category = "Main" if "main" in normalized_parts else "User" if "user" in normalized_parts else "Other"
            return candidate_path, category

        engine_queries_dir = resolve_runtime().engine_queries_dir

        normalized_reference = raw_reference.replace("\\", "/").strip("/")
        lowered_reference = normalized_reference.lower()
        if "queries/enginequeries/" in lowered_reference:
            normalized_reference = normalized_reference.split("queries/enginequeries/", 1)[1]

        path_candidates = [
            engine_queries_dir / normalized_reference,
            engine_queries_dir / "Main" / Path(normalized_reference).name,
            engine_queries_dir / "User" / Path(normalized_reference).name,
        ]

        for real_path in path_candidates:
            if real_path.exists() and real_path.is_file():
                normalized_parts = [part.lower() for part in real_path.parts]
                category = "Main" if "main" in normalized_parts else "User" if "user" in normalized_parts else "Other"
                return real_path, category

        return f"No query file found for table '{query_name}' using reference: {raw_reference}"
    else:
        return f"No query found for table name: {query_name}"
    
def verify_sql_table_has_pk(table_name):
    """
    Verifies if a specified table on the local server database has a primary key defined.
    The function executes a query to check for the existence of a primary key constraint on the specified table and returns True if a primary key is found, False otherwise.
    """
    pk_columns = get_pk_columns_from_table(table_name)
    if len(pk_columns) > 0:
        return True
    else:
        return False

def define_pk_column(table_name, column_name, sync_staging_pk=True, max_staging_rows_for_auto_sync=_PK_AUTO_FIX_MAX_ROWS):
    """
    Defines a primary key (simple or composite) on one or more columns for a specified table.
    Accepts column_name as a string or list of strings.
    - Validates each column exists.
    - For nullable columns: verifies no NULL values exist, then converts to NOT NULL.
    - For composite PKs: validates no duplicate row combinations exist.
    - Creates the PRIMARY KEY constraint.
    - Optionally syncs PK to staging table when sync_staging_pk=True.
    Returns a descriptive message string (starts with 'Error' on failure).
    """
    _, local_server_connection = get_connection()

    def _normalize_column(raw):
        return str(raw).strip().split(".")[-1].strip().strip("[]`\"")

    def _quote(identifier):
        return f"[{str(identifier).replace(']', ']]')}]"

    def _build_data_type_clause(row):
        data_type = str(row[0]).strip().lower()
        char_max_length = row[1]
        numeric_precision = row[2]
        numeric_scale = row[3]
        datetime_precision = row[4]

        if data_type in {"varchar", "nvarchar", "char", "nchar", "binary", "varbinary"}:
            if char_max_length is None:
                return data_type
            if int(char_max_length) == -1:
                return f"{data_type}(MAX)"
            return f"{data_type}({int(char_max_length)})"
        if data_type in {"decimal", "numeric"}:
            if numeric_precision is None:
                return data_type
            if numeric_scale is None:
                return f"{data_type}({int(numeric_precision)})"
            return f"{data_type}({int(numeric_precision)},{int(numeric_scale)})"
        if data_type in {"datetime2", "datetimeoffset", "time"} and datetime_precision is not None:
            return f"{data_type}({int(datetime_precision)})"
        return data_type

    # Normalize input to list
    if isinstance(column_name, str):
        pk_columns = [_normalize_column(column_name)]
    elif isinstance(column_name, (list, tuple)):
        if len(column_name) == 0:
            return "Error defining primary key: no se recibió ninguna columna para PK."
        pk_columns = [_normalize_column(c) for c in column_name]
    else:
        return "Error defining primary key: tipo de columna no soportado."

    pk_columns = [c for c in pk_columns if c]
    if not pk_columns:
        return "Error defining primary key: el nombre de columna PK está vacío."

    normalized_table_name = str(table_name).strip()
    safe_table_name = normalized_table_name.replace(']', ']]')
    metadata_query = """
    SELECT
        COLUMN_NAME,
        DATA_TYPE,
        CHARACTER_MAXIMUM_LENGTH,
        NUMERIC_PRECISION,
        NUMERIC_SCALE,
        DATETIME_PRECISION,
        IS_NULLABLE
    FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_NAME = ? AND COLUMN_NAME = ?
    """

    try:
        with local_server_connection as conn:
            cursor = conn.cursor()
            try:
                cursor.execute(f"SET LOCK_TIMEOUT {_PK_LOCK_TIMEOUT_MS}")

                columns_meta = {}
                for col in pk_columns:
                    cursor.execute(metadata_query, (normalized_table_name, col))
                    row = cursor.fetchone()
                    if row is None:
                        return (
                            f"Error defining primary key: la columna '{col}' "
                            f"no existe en la tabla '{normalized_table_name}'."
                        )
                    columns_meta[col] = row

                is_valid_size, size_error_message = _validate_pk_key_size(columns_meta, pk_columns)
                if not is_valid_size:
                    return size_error_message

                # Validate and fix nullability for each PK column
                for col, row in columns_meta.items():
                    is_nullable = str(row[6]).strip().upper() == "YES"
                    if is_nullable:
                        null_count_query = (
                            f"SELECT COUNT(1) FROM {_quote(safe_table_name)} "
                            f"WHERE {_quote(col)} IS NULL"
                        )
                        cursor.execute(null_count_query)
                        null_count = int(cursor.fetchone()[0])
                        if null_count > 0:
                            return (
                                f"Error defining primary key: la columna '{col}' tiene "
                                f"{null_count} valores NULL. Una PK no permite NULL. "
                                "Completa o elimina esos NULL antes de crear la PK."
                            )
                        data_type_clause = _build_data_type_clause(row[1:])
                        cursor.execute(
                            f"ALTER TABLE {_quote(safe_table_name)} "
                            f"ALTER COLUMN {_quote(col)} {data_type_clause} NOT NULL"
                        )

                # Validate there are no duplicate combinations (also applies to single-column PK).
                pk_cols_sql = ", ".join(_quote(c) for c in pk_columns)
                dup_query = (
                    f"SELECT COUNT(1) FROM ("
                    f"SELECT {pk_cols_sql}, COUNT(1) AS cnt "
                    f"FROM {_quote(safe_table_name)} "
                    f"GROUP BY {pk_cols_sql} "
                    f"HAVING COUNT(1) > 1"
                    f") AS duplicates"
                )
                cursor.execute(dup_query)
                dup_count = int(cursor.fetchone()[0])
                if dup_count > 0:
                    return (
                        f"Error defining primary key: la combinación de columnas "
                        f"({', '.join(pk_columns)}) tiene {dup_count} combinaciones duplicadas. "
                        "Una PK requiere unicidad en sus columnas."
                    )

                # Create the PRIMARY KEY constraint
                pk_cols_clause = ", ".join(_quote(c) for c in pk_columns)
                cursor.execute(
                    f"ALTER TABLE {_quote(safe_table_name)} ADD PRIMARY KEY NONCLUSTERED ({pk_cols_clause})"
                )
                # Commit now: releases the Sch-M lock before the staging/mirror sync below
                # opens its own connection, so this table doesn't stay locked for its duration.
                conn.commit()
            finally:
                cursor.close()
    except Exception as e:
        error_text = str(e)
        if "Lock request time out period exceeded" in error_text:
            return (
                "Error defining primary key: timeout de lock al intentar crear la PK. "
                "Reintenta con menor carga o en ventana de mantenimiento."
            )
        return f"Error defining primary key: {e}"

    pk_label = ', '.join(pk_columns)
    message = f"Primary key defined on ({pk_label}) for table '{table_name}'."

    # From here on the PK transaction above is already committed and closed, so any
    # failure in the staging/mirror sync below is reported as a warning and cannot
    # roll back or block on the PK that was already created.
    base_table_name = str(table_name).strip()
    if sync_staging_pk and not base_table_name.lower().endswith("_staging"):
        staging_table_name = f"{base_table_name}_Staging"
        try:
            if verify_if_exists_on_server(staging_table_name):
                staging_pk_columns = [
                    _normalize_column_name(col)
                    for col in get_pk_columns_from_table(staging_table_name)
                ]
                normalized_main_pk = [
                    _normalize_column_name(col).lower()
                    for col in pk_columns
                ]
                normalized_staging_pk = [
                    _normalize_column_name(col).lower()
                    for col in staging_pk_columns
                ]

                if normalized_staging_pk != normalized_main_pk:
                    if staging_pk_columns:
                        staging_pk_result = change_pk(staging_table_name, pk_columns)
                        if str(staging_pk_result).lower().startswith("error"):
                            message += (
                                f" Warning: could not align PK on staging '{staging_table_name}': "
                                f"{staging_pk_result}"
                            )
                        else:
                            message += f" PK synchronized on staging table '{staging_table_name}'."
                    else:
                        staging_pk_result = define_pk_column(
                            staging_table_name,
                            pk_columns,
                            sync_staging_pk=False,
                            max_staging_rows_for_auto_sync=max_staging_rows_for_auto_sync,
                        )
                        if str(staging_pk_result).lower().startswith("error"):
                            message += (
                                f" Warning: could not define PK on staging '{staging_table_name}': "
                                f"{staging_pk_result}"
                            )
                        else:
                            message += f" PK also defined on staging table '{staging_table_name}'."
        except Exception as e:
            message += f" Warning: could not sync PK on staging '{staging_table_name}': {e}"

    # If invoked on a staging table, keep main table PK aligned as well.
    if sync_staging_pk and base_table_name.lower().endswith("_staging"):
        mirror_table_name = base_table_name[:-8]
        try:
            if mirror_table_name and verify_if_exists_on_server(mirror_table_name):
                mirror_pk_columns = [
                    _normalize_column_name(col)
                    for col in get_pk_columns_from_table(mirror_table_name)
                ]
                normalized_target_pk = [
                    _normalize_column_name(col).lower()
                    for col in pk_columns
                ]
                normalized_mirror_pk = [
                    _normalize_column_name(col).lower()
                    for col in mirror_pk_columns
                ]

                if normalized_mirror_pk != normalized_target_pk:
                    if mirror_pk_columns:
                        mirror_pk_result = change_pk(mirror_table_name, pk_columns)
                        if str(mirror_pk_result).lower().startswith("error"):
                            message += (
                                f" Warning: could not align PK on mirror '{mirror_table_name}': "
                                f"{mirror_pk_result}"
                            )
                        else:
                            message += f" PK synchronized on mirror table '{mirror_table_name}'."
                    else:
                        mirror_pk_result = define_pk_column(
                            mirror_table_name,
                            pk_columns,
                            sync_staging_pk=False,
                            max_staging_rows_for_auto_sync=max_staging_rows_for_auto_sync,
                        )
                        if str(mirror_pk_result).lower().startswith("error"):
                            message += (
                                f" Warning: could not define PK on mirror '{mirror_table_name}': "
                                f"{mirror_pk_result}"
                            )
                        else:
                            message += f" PK also defined on mirror table '{mirror_table_name}'."
        except Exception as e:
            message += f" Warning: could not sync PK on mirror '{mirror_table_name}': {e}"

    return message


def ensure_staging_tables_pk_alignment(user=None, auto_fix_missing_pk=False, max_rows_for_auto_fix=_PK_AUTO_FIX_MAX_ROWS):
    """
    Ensures existing staging tables have the same PK as their main tables.
    Intended to run during component verification at startup.

    Behavior:
    - Reads table names from QueryCorrespondence.
        - For each main table with PK and existing staging table:
            - If staging has no PK, by default reports warning only.
            - If auto_fix_missing_pk=True, creates PK only for small enough staging tables.
            - If staging has a different PK, reports a warning (no destructive changes).
    """
    if not verify_if_exists_on_server("QueryCorrespondence"):
        return {
            "status": "ok",
            "checked": 0,
            "fixed": 0,
            "warnings": [],
            "errors": [],
            "message": "QueryCorrespondence no existe; no hay tablas para verificar.",
        }

    correspondence_df = get_correspondence_table_data()
    if not isinstance(correspondence_df, pd.DataFrame) or correspondence_df.empty:
        return {
            "status": "ok",
            "checked": 0,
            "fixed": 0,
            "warnings": [],
            "errors": [],
            "message": "No hay tablas en QueryCorrespondence para verificar PK de staging.",
        }

    checked = 0
    fixed = 0
    warnings_list = []
    errors_list = []

    table_names = (
        correspondence_df["TableName"]
        .dropna()
        .astype(str)
        .str.strip()
        .tolist()
    )
    unique_table_names = []
    seen = set()
    for name in table_names:
        lowered = name.lower()
        if not name or lowered in seen:
            continue
        seen.add(lowered)
        unique_table_names.append(name)

    for main_table in unique_table_names:
        staging_table = f"{main_table}_Staging"

        if not verify_if_exists_on_server(main_table):
            warnings_list.append(f"Tabla principal '{main_table}' no existe.")
            continue

        if not verify_if_exists_on_server(staging_table):
            warnings_list.append(f"Tabla staging '{staging_table}' no existe.")
            continue

        main_pk = [_normalize_column_name(col) for col in get_pk_columns_from_table(main_table)]
        if not main_pk:
            warnings_list.append(f"Tabla principal '{main_table}' no tiene PK definida.")
            continue

        checked += 1
        staging_pk = [_normalize_column_name(col) for col in get_pk_columns_from_table(staging_table)]
        normalized_main_pk = [col.lower() for col in main_pk]
        normalized_staging_pk = [col.lower() for col in staging_pk]

        if not staging_pk:
            if not auto_fix_missing_pk:
                warnings_list.append(
                    f"Tabla staging '{staging_table}' sin PK. Se omite creación automática en inicio para evitar bloqueos."
                )
                continue

            row_count = _get_table_row_count(staging_table)
            if row_count > int(max_rows_for_auto_fix):
                warnings_list.append(
                    f"Tabla staging '{staging_table}' sin PK y con {row_count} filas. "
                    f"Se omite auto-fix (> {max_rows_for_auto_fix}) para evitar locks prolongados."
                )
                continue

            fix_result = define_pk_column(staging_table, main_pk)
            if str(fix_result).lower().startswith("error"):
                errors_list.append(
                    f"No se pudo crear PK en '{staging_table}' con {main_pk}: {fix_result}"
                )
            else:
                fixed += 1
        elif normalized_staging_pk != normalized_main_pk:
            warnings_list.append(
                f"PK distinta en '{staging_table}'. Main={main_pk}, Staging={staging_pk}."
            )

    status = "ok" if not errors_list else "warning"
    summary = (
        f"Verificación PK staging completada. Revisadas: {checked}, "
        f"corregidas: {fixed}, warnings: {len(warnings_list)}, errores: {len(errors_list)}."
    )

    register_system_operation(
        user,
        "QueryCorrespondence",
        f"Staging PK Alignment - checked={checked}, fixed={fixed}, warnings={len(warnings_list)}, errors={len(errors_list)}",
    )

    return {
        "status": status,
        "checked": checked,
        "fixed": fixed,
        "warnings": warnings_list,
        "errors": errors_list,
        "message": summary,
    }
    
def get_update_behavior(table_name):
    """
    Retrieves the update behavior for a specified table from the 'QueryCorrespondence' table on the local server database.
    The function executes a query to get the 'UpdateBehavior' value for the specified table from the 'QueryCorrespondence' table and returns it.
    If no record is found for the specified table, it returns None.
    """
    _, local_server_connection = get_connection()
    query = "SELECT UpdateBehavior FROM QueryCorrespondence WHERE TableName = ?"
    with local_server_connection as conn:
        cursor = conn.cursor()
        cursor.execute(query, (table_name,))
        row = cursor.fetchone()
        cursor.close()
        if row:
            return row[0]
        else:
            return None

def change_update_behavior(table_name, new_behavior):
    """
    Updates the 'UpdateBehavior' value for a specified table in the 'QueryCorrespondence' table on the local server database.
    The function executes an UPDATE statement to set the 'UpdateBehavior' value for the specified table in the 'QueryCorrespondence' table.
    Returns a message indicating whether the update was successful or if any errors occurred.
    """
    _, local_server_connection = get_connection()
    update_query = "UPDATE QueryCorrespondence SET UpdateBehavior = ? WHERE TableName = ?"
    with local_server_connection as conn:
        try:
            conn.execute(update_query, (new_behavior, table_name))
            return f"Update behavior for table '{table_name}' updated successfully."
        except Exception as e:
            return f"Error updating behavior: {e}"

def clear_update_behavior(table_name):
    """
    Elimina el UpdateBehavior (configuración de scheduling) de QueryCorrespondence
    para la tabla indicada, dejando el campo en NULL. El scheduler la deja de
    programar en el próximo reload.
    """
    _, local_server_connection = get_connection()
    update_query = "UPDATE QueryCorrespondence SET UpdateBehavior = NULL WHERE TableName = ?"
    with local_server_connection as conn:
        try:
            conn.execute(update_query, (table_name,))
            return f"Configuración de scheduling para '{table_name}' eliminada."
        except Exception as e:
            return f"Error eliminando la configuración de scheduling: {e}"

def drop_cleanup_indexes(table_name, date_column=None, user=None):
    """
    Elimina los índices de limpieza de sobrantes creados por la herramienta:
      - IX_{tabla}_CLEANUP_PERIOD (creado desde QueriesAdmin)
      - IX_{tabla}_{columna} (creado automáticamente por el scheduler)
    Solo borra índices con ese convenio de nombres; no toca PKs ni índices manuales.
    Si no se indica date_column, busca columnas de tipo fecha de la tabla para cubrir
    los índices que pudo crear el scheduler sobre la columna de período.
    """
    safe_table_name = str(table_name or "").strip()
    if not safe_table_name:
        return "Nombre de tabla inválido."
    if not verify_if_exists_on_server(safe_table_name):
        return f"La tabla '{safe_table_name}' no existe en el servidor local."

    candidate_names = {f"IX_{safe_table_name}_CLEANUP_PERIOD"[:128]}
    column_name = str(date_column or "").strip().strip("[]`\"")
    if column_name:
        candidate_names.add(f"IX_{safe_table_name}_{column_name}"[:128])

    with get_local_server_connection() as conn:
        cursor = conn.cursor()

        # Además de la columna indicada, barrer siempre las columnas de tipo fecha:
        # cubre índices creados por el scheduler sobre la columna de período
        # resuelta (ej: 'IX_tabla_TRANDATE') aunque la config guarde 'TR.TRANDATE'.
        date_types_query = """
        SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_NAME = ?
          AND DATA_TYPE IN ('date', 'datetime', 'datetime2', 'smalldatetime')
        """
        cursor.execute(date_types_query, (safe_table_name,))
        for row in cursor.fetchall():
            candidate_names.add(f"IX_{safe_table_name}_{str(row[0]).strip()}"[:128])

        dropped = []
        errors = []
        for index_name in sorted(candidate_names):
            check_query = """
            SELECT COUNT(*) FROM sys.indexes
            WHERE object_id = OBJECT_ID(?) AND name = ?
            """
            cursor.execute(check_query, (safe_table_name, index_name))
            if cursor.fetchone()[0] == 0:
                continue
            try:
                cursor.execute(
                    f"DROP INDEX {_quote_identifier(index_name)} "
                    f"ON {_quote_identifier(safe_table_name)}"
                )
                dropped.append(index_name)
            except pyodbc.Error as e:
                errors.append(f"{index_name}: {str(e)[:200]}")
        cursor.close()

    if errors:
        register_system_operation(
            user or "System",
            safe_table_name,
            f"Drop cleanup indexes - PARTIAL ERROR: {'; '.join(errors)}",
        )
        return f"Error al eliminar algunos índices: {'; '.join(errors)}"
    if dropped:
        register_system_operation(
            user or "System",
            safe_table_name,
            f"Drop cleanup indexes: {', '.join(dropped)}",
        )
        return f"Índices de limpieza eliminados en '{safe_table_name}': {', '.join(dropped)}."
    return f"No había índices de limpieza para eliminar en '{safe_table_name}'."

# --------------- get data from sql server----------------------

def get_sql_server_data(sql_query):
    """
    Executes a SQL query on the local server database and returns the results as a DataFrame.
    The function establishes a connection to the local server database, executes the provided SQL query, and returns the results in a DataFrame format.
    """
    try:
        _, local_server_connection = get_connection()
        with local_server_connection as conn:
            df = pd.read_sql(sql_query, conn)
            return df
    except Exception as e:
        print("Error al conectar o ejecutar consulta:", e)
        return pd.DataFrame()    

def register_system_operation(user,table_name,operation):
    """
    Registers an operation performed on the local server database in the 'SystemRegister' table.
    The function executes an INSERT statement to add a new record to the 'SystemRegister' table with the provided user, table name, and operation details.
    The audit write is best-effort: failures are reported by print and never propagate,
    so a registry problem cannot mask the original error of the operation being audited.
    """
    operation_text = "" if operation is None else str(operation)
    if len(operation_text) > _SYSTEM_REGISTER_OPERATION_MAX_LENGTH:
        operation_text = operation_text[:_SYSTEM_REGISTER_OPERATION_MAX_LENGTH]

    insert_query = "INSERT INTO SystemRegister (SystemID,Usuario, Fecha, Hora, TableName, Operation) VALUES (?, ?, ?, ?, ?, ?)"
    system_id = f"SYS_OP_{uuid.uuid4().hex[:8]}_date_{pd.Timestamp.now().strftime('%Y%m%d%H%M%S')}"
    current_date = datetime.now().date()
    current_time = datetime.now().time()
    try:
        local_server_connection = get_local_server_connection()
        with local_server_connection as conn:
            conn.execute(insert_query, (system_id, user, current_date, current_time, table_name, operation_text))
    except Exception as e:
        print(f"Error al registrar la operacion en SystemRegister: {e}")
        
def delete_mirror_table(table_name):
    """
    Deletes the mirror table with the specified name from the local server database.
    The function executes a DROP TABLE statement to remove the mirror table from the local server database.
    Returns a message indicating whether the table was deleted or if any errors occurred.
    """
    _, local_server_connection = get_connection()
    mirror_table_query = f"DROP TABLE IF EXISTS [{str(table_name).strip()}]"
    stagging_table_query = f"DROP TABLE IF EXISTS [{str(table_name).strip()}_Staging]"
    with local_server_connection as conn:
        try:
            conn.execute(mirror_table_query)
            conn.execute(stagging_table_query)
            delete_query_correspondence_record(table_name)
            return f"Mirror table '{table_name}' and its staging table deleted successfully from the local server."
        except Exception as e:
            return f"Error deleting mirror table: {e}"

def delete_query_correspondence_record(table_name):
    """
    Deletes the record corresponding to the specified table name from the 'QueryCorrespondence' table on the local server database.
    The function executes a DELETE statement to remove the record for the specified table from the 'QueryCorrespondence' table.
    Returns a message indicating whether the record was deleted or if any errors occurred.
    """
    _, local_server_connection = get_connection()
    delete_query = f"DELETE FROM QueryCorrespondence WHERE TableName = ?"
    with local_server_connection as conn:
        try:
            conn.execute(delete_query, (table_name,))
            return f"Record for table '{table_name}' deleted successfully from 'QueryCorrespondence'."
        except Exception as e:
            return f"Error deleting record from 'QueryCorrespondence': {e}"
        
def change_table_name_on_query_correspondance_table(old_table_name, new_table_name):
    """
    Changes the name of a table in the local server database and updates the corresponding record in the 'QueryCorrespondence' table.
    The function executes a sp_rename statement to rename the table and an UPDATE statement to change the table name in 'QueryCorrespondence'.
    Returns a message indicating whether the table name was changed successfully or if any errors occurred.
    """
    _, local_server_connection = get_connection()
    rename_query = f"EXEC sp_rename '{old_table_name}', '{new_table_name}'"
    update_correspondence_query = f"UPDATE QueryCorrespondence SET TableName = ? WHERE TableName = ?"
    with local_server_connection as conn:
        try:
            conn.execute(rename_query)
            conn.execute(update_correspondence_query, (new_table_name, old_table_name))
            return f"Table name changed from '{old_table_name}' to '{new_table_name}' successfully."
        except Exception as e:
            return f"Error changing table name: {e}"

def rename_query_file_and_update_correspondence(old_query_path, new_query_path, table_name):
    """
    Renames a query file on the filesystem and updates the corresponding record in the 'QueryCorrespondence' table.
    The function renames the query file from old_query_path to new_query_path and updates the CorrespondingQuery field in 'QueryCorrespondence'.
    Returns a message indicating whether the query file was renamed and the correspondence updated successfully or if any errors occurred.
    """
    _, local_server_connection = get_connection()
    update_correspondence_query = f"UPDATE QueryCorrespondence SET CorrespondingQuery = ? WHERE TableName = ?"
    try:
        # Rename the query file on the filesystem
        old_path = Path(old_query_path)
        new_path = Path(new_query_path)
        if not old_path.exists():
            return f"Error: Old query file '{old_query_path}' does not exist."
        if new_path.exists():
            return f"Error: New query file '{new_query_path}' already exists."
        old_path.rename(new_path)

        # Update the CorrespondingQuery field in QueryCorrespondence
        with local_server_connection as conn:
            conn.execute(update_correspondence_query, (str(new_path), table_name))
            return f"Query file renamed from '{old_query_path}' to '{new_query_path}' and correspondence updated successfully."
    except Exception as e:
        return f"Error renaming query file or updating correspondence: {e}"
     
def change_table_and_stagging_name(old_table_name, new_table_name):
    """
    Changes the name of a mirror table and its corresponding staging table in the local server database.
    The function executes sp_rename statements to rename both the mirror and staging tables.
    Returns a message indicating whether the table names were changed successfully or if any errors occurred.
    """
    _, local_server_connection = get_connection()
    rename_mirror_query = f"EXEC sp_rename '{old_table_name}', '{new_table_name}'"
    rename_staging_query = f"EXEC sp_rename '{old_table_name}_Staging', '{new_table_name}_Staging'"
    with local_server_connection as conn:
        try:
            conn.execute(rename_mirror_query)
            conn.execute(rename_staging_query)
            change_table_name_on_query_correspondance_table(old_table_name, new_table_name)
            return f"Mirror table and staging table names changed from '{old_table_name}' to '{new_table_name}' successfully."
        except Exception as e:
            return f"Error changing mirror and staging table names: {e}"
        
def _compute_pk_change_plan(existing_pk_columns, new_pk_columns):
    """Return the new PK list and the columns to restore to NULL when they leave the key."""
    normalized_existing = [
        str(col).strip().split(".")[-1].strip().strip("[]`\"")
        for col in (existing_pk_columns or [])
        if str(col).strip()
    ]
    normalized_new = [
        str(col).strip().split(".")[-1].strip().strip("[]`\"")
        for col in (new_pk_columns or [])
        if str(col).strip()
    ]
    normalized_existing = list(dict.fromkeys(normalized_existing))
    normalized_new = list(dict.fromkeys(normalized_new))
    existing_set = {col.lower() for col in normalized_existing}
    new_set = {col.lower() for col in normalized_new}
    columns_to_restore_nullable = [
        col for col in normalized_existing if col.lower() not in new_set
    ]
    return normalized_new, columns_to_restore_nullable


def change_pk(table_name, new_pk_columns, sync_staging_pk=True):
    """
    Changes the primary key of a specified table in the local server database.
    The function drops the existing primary key constraint and creates a new primary key constraint with the specified columns.
    Returns a message indicating whether the primary key was changed successfully or if any errors occurred.
    """
    _, local_server_connection = get_connection()

    def _normalize_column(raw):
        return str(raw).strip().split(".")[-1].strip().strip("[]`\"")

    def _quote(identifier):
        return f"[{str(identifier).replace(']', ']]')}]"

    def _build_data_type_clause(row):
        data_type = str(row[0]).strip().lower()
        char_max_length = row[1]
        numeric_precision = row[2]
        numeric_scale = row[3]
        datetime_precision = row[4]

        if data_type in {"varchar", "nvarchar", "char", "nchar", "binary", "varbinary"}:
            if char_max_length is None:
                return data_type
            if int(char_max_length) == -1:
                return f"{data_type}(MAX)"
            return f"{data_type}({int(char_max_length)})"
        if data_type in {"decimal", "numeric"}:
            if numeric_precision is None:
                return data_type
            if numeric_scale is None:
                return f"{data_type}({int(numeric_precision)})"
            return f"{data_type}({int(numeric_precision)},{int(numeric_scale)})"
        if data_type in {"datetime2", "datetimeoffset", "time"} and datetime_precision is not None:
            return f"{data_type}({int(datetime_precision)})"
        return data_type

    safe_table_name = _normalize_column(table_name)
    if not safe_table_name:
        return "Error changing primary key: table_name vacío o inválido."

    if isinstance(new_pk_columns, str):
        normalized_pk_columns = [_normalize_column(new_pk_columns)]
    elif isinstance(new_pk_columns, (list, tuple, set)):
        normalized_pk_columns = [_normalize_column(col) for col in new_pk_columns]
    else:
        return "Error changing primary key: new_pk_columns debe ser string o lista/tupla/set."

    # Remove empty/duplicate columns while preserving order.
    normalized_pk_columns = [col for col in normalized_pk_columns if col]
    normalized_pk_columns = list(dict.fromkeys(normalized_pk_columns))

    current_pk_columns = [
        _normalize_column(col)
        for col in get_pk_columns_from_table(safe_table_name)
    ]
    normalized_pk_columns, columns_to_restore_nullable = _compute_pk_change_plan(
        current_pk_columns,
        normalized_pk_columns,
    )

    with local_server_connection as conn:
        cursor = conn.cursor()
        try:
            cursor.execute(f"SET LOCK_TIMEOUT {_PK_LOCK_TIMEOUT_MS}")
            metadata_query = """
            SELECT
                COLUMN_NAME,
                DATA_TYPE,
                CHARACTER_MAXIMUM_LENGTH,
                NUMERIC_PRECISION,
                NUMERIC_SCALE,
                DATETIME_PRECISION,
                IS_NULLABLE
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_NAME = ? AND COLUMN_NAME = ?
            """

            constraint = cursor.execute("""
               SELECT name
               FROM sys.key_constraints
               WHERE type = 'PK' AND parent_object_id = OBJECT_ID(?)                     
            """, (safe_table_name,)).fetchone()
            if constraint:
                pk_name = constraint[0]
                cursor.execute(
                    f"ALTER TABLE {_quote(safe_table_name)} DROP CONSTRAINT {_quote(pk_name)}"
                )

            columns_meta = {}
            for col in normalized_pk_columns:
                cursor.execute(metadata_query, (safe_table_name, col))
                row = cursor.fetchone()
                if row is None:
                    return (
                        f"Error changing primary key: la columna '{col}' no existe en la "
                        f"tabla '{safe_table_name}'."
                    )
                columns_meta[col] = row

            if normalized_pk_columns:
                is_valid_size, size_error_message = _validate_pk_key_size(columns_meta, normalized_pk_columns)
                if not is_valid_size:
                    return size_error_message.replace("defining", "changing")

            for col in columns_to_restore_nullable:
                cursor.execute(metadata_query, (safe_table_name, col))
                row = cursor.fetchone()
                if row is None:
                    continue
                data_type_clause = _build_data_type_clause(row[1:])
                cursor.execute(
                    f"ALTER TABLE {_quote(safe_table_name)} "
                    f"ALTER COLUMN {_quote(col)} {data_type_clause} NULL"
                )

            for col, row in columns_meta.items():
                is_nullable = str(row[6]).strip().upper() == "YES"
                if is_nullable:
                    cursor.execute(
                        f"SELECT COUNT(1) FROM {_quote(safe_table_name)} WHERE {_quote(col)} IS NULL"
                    )
                    null_count = int(cursor.fetchone()[0])
                    if null_count > 0:
                        return (
                            f"Error changing primary key: la columna '{col}' tiene {null_count} "
                            "valores NULL. Una PK no permite NULL."
                        )

                    data_type_clause = _build_data_type_clause(row[1:])
                    cursor.execute(
                        f"ALTER TABLE {_quote(safe_table_name)} "
                        f"ALTER COLUMN {_quote(col)} {data_type_clause} NOT NULL"
                    )

            if normalized_pk_columns:
                pk_cols_sql = ", ".join(_quote(c) for c in normalized_pk_columns)
                dup_query = (
                    f"SELECT COUNT(1) FROM ("
                    f"SELECT {pk_cols_sql}, COUNT(1) AS cnt "
                    f"FROM {_quote(safe_table_name)} "
                    f"GROUP BY {pk_cols_sql} "
                    f"HAVING COUNT(1) > 1"
                    f") AS duplicates"
                )
                cursor.execute(dup_query)
                dup_count = int(cursor.fetchone()[0])
                if dup_count > 0:
                    return (
                        f"Error changing primary key: la combinación ({', '.join(normalized_pk_columns)}) "
                        f"tiene {dup_count} combinaciones duplicadas."
                    )

            if normalized_pk_columns:
                cols = ", ".join(_quote(col) for col in normalized_pk_columns)
                cursor.execute(
                    f"ALTER TABLE {_quote(safe_table_name)} "
                    f"ADD PRIMARY KEY NONCLUSTERED ({cols})"
                )
            conn.commit()

            if sync_staging_pk and not safe_table_name.lower().endswith("_staging"):
                staging_table_name = f"{safe_table_name}_Staging"
                if verify_if_exists_on_server(staging_table_name):
                    staging_pk_result = change_pk(
                        staging_table_name,
                        normalized_pk_columns,
                        sync_staging_pk=False,
                    )
                    if str(staging_pk_result).lower().startswith("error"):
                        return (
                            f"Primary key for table '{safe_table_name}' changed successfully to columns: "
                            f"{normalized_pk_columns}; warning: could not sync staging PK - {staging_pk_result}"
                        )

            if normalized_pk_columns:
                return (
                    f"Primary key for table '{safe_table_name}' changed successfully to columns: "
                    f"{normalized_pk_columns}."
                )

            return (
                f"Primary key for table '{safe_table_name}' removed successfully."
            )
        except Exception as e:
            if "Lock request time out period exceeded" in str(e):
                return (
                    "Error changing primary key: timeout de lock al intentar cambiar la PK. "
                    "Reintenta con menor carga o en ventana de mantenimiento."
                )
            return f"Error changing primary key: {e}"
        finally:
            cursor.close()

def select_data_from_scravalink_table(table_name, columns="*", where_clause=None):
    """
    Reads data from a ScravaLink mirror table on the local SQL Server and returns it as a DataFrame.
    `columns` is a comma-separated column list (default "*"). `where_clause` is appended raw; use only trusted input.
    Returns an empty DataFrame on error.
    """
    try:
        _, local_server_connection = get_connection()
        query = f"SELECT {columns} FROM {_quote_identifier(table_name)}"
        if where_clause:
            query += f" WHERE {where_clause}"
        with local_server_connection as conn:
            return pd.read_sql(query, conn)
    except Exception as e:
        print(f"Error selecting data from ScravaLink table '{table_name}': {e}")
        return pd.DataFrame()
    
def get_last_update_from_table(table_name:str):
    query=f"""
        SELECT TOP 1 *
        FROM SystemRegister
        WHERE TableName='{table_name}'
        ORDER BY
            TRY_CONVERT(date, Fecha, 103) DESC,
            TRY_CONVERT(time, Hora) DESC;
    """
    
    try: 
        conn=get_local_server_connection()
        return pd.read_sql(query,conn)
    except Exception as e:
        print(f"Error, Cannot get last update error: {e}")
        return pd.DataFrame()