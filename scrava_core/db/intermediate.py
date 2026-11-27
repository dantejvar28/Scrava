"""Intermediate SQL Server staging engine (legacy API).

Generic DDL, staging and MERGE-upsert helpers used to load DataFrames into the
intermediate database. This is the core replacement for the old
``Modules/DBIntermediateNetsuite.py``; it holds no client domain logic.

Credentials live in ``<credentials_dir>/NetsuiteIntermediateDB.env``, resolved
through :func:`scrava_core.runtime.resolve_runtime` and loaded with
``override=False`` so real process variables always win. Importing this module
reads the ``.env`` file but never opens a connection: :func:`get_connection` is
the only entry point that connects.
"""

from __future__ import annotations

import datetime
import json
import numbers
import os
import re
import warnings
from decimal import Decimal
from functools import lru_cache

import numpy as np
import pandas as pd
import pyodbc
from dotenv import dotenv_values

from scrava_core.db.connections import ConnectionManager, load_connections
from scrava_core.runtime import resolve_runtime

warnings.filterwarnings(
    "ignore",
    message="pandas only supports SQLAlchemy connectable.*",
    category=UserWarning,
)

CREDENTIALS_ENV_FILE = "NetsuiteIntermediateDB.env"


# ===== Cargar credenciales =====
def credentials_path():
    """Absolute path of the intermediate DB credentials file."""
    return resolve_runtime().credentials_dir / CREDENTIALS_ENV_FILE


dotenv_path = credentials_path()
_FILE_ENV = dotenv_values(dotenv_path) if dotenv_path.exists() else {}

# Kept for compatibility/diagnostics. Real connections use the named
# ``intermediate`` connection, which loads this env file in isolation.
server = os.getenv("DB_SERVER") or _FILE_ENV.get("DB_SERVER")
database = os.getenv("DB_NAME") or _FILE_ENV.get("DB_NAME")
username = os.getenv("DB_USER") or _FILE_ENV.get("DB_USER")
password = os.getenv("DB_PASS") or _FILE_ENV.get("DB_PASS")

STAGING_SUFFIX = "_stagging"
LOCK_TIMEOUT_MS = 15000

# Columnas administradas por allow_deletions=True: no se toman del DataFrame.
SOFT_DELETE_COLUMNS = ("IS_ACTIVE", "LAST_SEEN_AT")
SOFT_DELETE_DEFINITIONS = {
    "IS_ACTIVE": "BIT NULL",
    "LAST_SEEN_AT": "DATETIME2(7) NULL",
}

PANDAS_TO_SQL_TYPES = {
    "int64": "BIGINT", "int32": "INT", "int16": "SMALLINT", "int8": "TINYINT",
    "uint64": "DECIMAL(20,0)", "uint32": "BIGINT", "uint16": "INT", "uint8": "SMALLINT",
    "float64": "DECIMAL(38,6)", "float32": "FLOAT",
    "bool": "BIT", "boolean": "BIT",
    "object": "NVARCHAR(450)", "str": "NVARCHAR(450)", "string": "NVARCHAR(450)",
    "category": "NVARCHAR(450)",
}

# Prefijos de dtype que se resuelven antes que PANDAS_TO_SQL_TYPES (cubre distintas
# unidades de datetime y variantes entre versiones de pandas). None = no soportado.
_DTYPE_PREFIXES = (
    ("datetime64", "DATETIME2(7)"),
    ("uint", "BIGINT"),
    ("int", "BIGINT"),
    ("float", "DECIMAL(38,6)"),
    ("bool", "BIT"),
    ("str", "NVARCHAR(450)"),
    ("string", "NVARCHAR(450)"),
    ("category", "NVARCHAR(450)"),
)

_SQL_TYPE_FAMILIES = {
    "bigint": "integer", "int": "integer", "smallint": "integer", "tinyint": "integer",
    "decimal": "decimal", "numeric": "decimal", "money": "decimal", "smallmoney": "decimal",
    "float": "float", "real": "float",
    "bit": "bit",
    "char": "text", "nchar": "text", "varchar": "text", "nvarchar": "text",
    "text": "text", "ntext": "text", "xml": "text", "uniqueidentifier": "text",
    "date": "date", "datetime": "datetime", "datetime2": "datetime",
    "smalldatetime": "datetime", "datetimeoffset": "datetime", "time": "time",
    "binary": "binary", "varbinary": "binary", "image": "binary",
}

_FAMILY_COMPATIBILITY = {
    "integer": {"integer", "decimal", "float", "bit"},
    "decimal": {"decimal", "float"},
    "float": {"float", "decimal"},
    "bit": {"bit", "integer", "decimal", "float"},
    "text": {"text"},
    "date": {"date", "datetime"},
    "datetime": {"datetime", "date"},
    "time": {"time"},
    "binary": {"binary"},
}

_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TYPE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_ ]*(\(\s*[0-9A-Za-z_,\s]*\s*\))?$")
_PRIMARY_KEY_PATTERN = re.compile(r"\bPRIMARY\s+KEY\b", re.IGNORECASE)
_NULLABILITY_PATTERN = re.compile(r"\b(NOT\s+NULL|NULL)\s*$", re.IGNORECASE)
_DRIVER_PARAMETER_PATTERN = re.compile(r"Parameter\s+(\d+)", re.IGNORECASE)

# CREATE TABLE a nivel DATABASE habilita crear tablas en cualquier schema, así que
# tiene que contarse por separado del permiso a nivel SCHEMA.
_DB_CREATE_TABLE_QUERY = """
    SELECT CASE WHEN HAS_PERMS_BY_NAME(NULL, 'DATABASE', 'CREATE TABLE') = 1
                THEN 1 ELSE 0 END
"""
# Schemas de usuario (excluye sys/information_schema) con sus permisos reales.
# Sin GROUP BY: sys.schemas.name es único, y SQL Server no permite subconsultas
# dentro de una función de agregado (error 130).
_USER_SCHEMAS_QUERY = """
    SELECT s.name,
           CASE WHEN HAS_PERMS_BY_NAME(s.name, 'SCHEMA', 'CREATE TABLE') = 1
                THEN 1 ELSE 0 END,
           CASE WHEN HAS_PERMS_BY_NAME(s.name, 'SCHEMA', 'ALTER') = 1
                THEN 1 ELSE 0 END,
           CASE WHEN p.name IS NOT NULL THEN 1 ELSE 0 END
    FROM sys.schemas AS s
    LEFT JOIN sys.database_principals AS p
           ON p.principal_id = s.principal_id
          AND p.name = USER_NAME()
    WHERE s.schema_id BETWEEN 5 AND 16383
    ORDER BY s.name
"""
_SCHEMA_ERROR_CODES = {"2760", "229"}
_RESOLVED_SCHEMA = None


class _SchemaUnavailable(Exception):
    """El schema existe pero el usuario no puede crear tablas ahí (2760/229)."""

    def __init__(self, schema, error):
        self.schema = schema
        self.error = error
        super().__init__(str(error))


_FLOAT_TYPES = {"float", "real"}
_DECIMAL_TYPES = {"decimal", "numeric", "money", "smallmoney"}
_INT_TYPES = {"bigint", "int", "smallint", "tinyint"}
_BIT_TYPES = {"bit"}
_DATETIME_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "time", "datetimeoffset"}

@lru_cache(maxsize=1)
def _manager() -> ConnectionManager:
    runtime = resolve_runtime()
    connections = load_connections(
        config_path=runtime.config_path,
        app_root=runtime.app_root,
    )
    return ConnectionManager(connections, runtime)


def get_connection():
    return _manager().connect("intermediate")


# ========================
# 🔹 SELECT Universal
# ========================
def select(table, where=None, params=None, schema_name=None):
    """
    Lee una tabla. Acepta 'Tabla', 'schema.Tabla' o schema_name='schema'.
    Sin schema no se cualifica (resuelve contra el schema por defecto del login).
    """
    query = f"SELECT * FROM {_sql_table_reference(table, schema_name)}"
    if where:
        query += f" WHERE {where}"

    with get_connection() as conn:
        return pd.read_sql(query, conn, params=params)


# ========================
# 🔹 Obtener PK automática
# ========================
def get_primary_key(table, schema_name=None):
    """Columna(s) de PRIMARY KEY de la tabla. Acepta 'schema.tabla' o schema_name."""
    schema, table = _table_reference(table, schema_name)
    with get_connection() as conn:
        return _fetch_primary_key(conn, table, schema)


# =============================
# 🔹 UPDATE / INSERT Universal
# =============================
def save(table, df, key_column=None, update_strategy="upsert",
         input_columns=None, table_columns=None, schema_name=None):
    """
    update_strategy:
        - "update": solo UPDATE si la PK existe
        - "insert": solo INSERT si la PK NO existe
        - "upsert": update si existe, si no insert

    input_columns: lista de columnas del DataFrame a usar
    table_columns: lista equivalente de columnas en la tabla
                   (misma longitud, mapeo posicional)

    schema_name: schema de la tabla. Acepta 'schema.Tabla' como alternativa.
    """

    if df.empty:
        print("DataFrame vacío — sin cambios")
        return 0

    target = _sql_table_reference(table, schema_name)

    if key_column is None:
        key_column = get_primary_key(table, schema_name)

    # ==== Filtro y mapeo de columnas ====
    if input_columns and table_columns:
        if len(input_columns) != len(table_columns):
            raise Exception("input_columns y table_columns deben tener la misma longitud")

        df = df[input_columns].copy()  # solo columnas necesarias
        col_mapping = dict(zip(input_columns, table_columns))
        df.rename(columns=col_mapping, inplace=True)

    with get_connection() as conn:
        cursor = conn.cursor()
        total = 0

        for _, row in df.iterrows():
            key_value = row[key_column]

            cursor.execute(
                f"SELECT COUNT(*) FROM {target} WHERE {key_column}=?",
                (key_value,)
            )
            exists = cursor.fetchone()[0] > 0

            # ===== ESTRATEGIAS =====
            if update_strategy == "update" and not exists:
                #print(f"⏭ Ignorado INSERT para {key_value}")
                continue

            if update_strategy == "insert" and exists:
                #print(f"⏭ Ignorado UPDATE para {key_value}")
                continue

            cols = [c for c in df.columns if c != key_column]

            if exists:  # UPDATE
                set_str = ", ".join([f"{c}=?" for c in cols])
                query = f"UPDATE {target} SET {set_str} WHERE {key_column}=?"
                params = list(row[cols].values) + [key_value]
                cursor.execute(query, params)
                print(f" Update : {target}:{key_value}")

            else:  # INSERT
                col_str = ", ".join(df.columns)
                placeholder = ", ".join(["?"] * len(df.columns))
                query = f"INSERT INTO {target} ({col_str}) VALUES ({placeholder})"
                cursor.execute(query, tuple(row.values))
                print(f" Insert: {target}:{key_value}")

            total += cursor.rowcount

        conn.commit()
        return total


# ========================
# 🔹 DELETE Universal
# ========================
def delete(table, df, key_column=None, schema_name=None):
    """Borra por PK. Acepta 'schema.Tabla' o schema_name='schema'."""
    if df.empty:
        print("DataFrame vacío — sin cambios")
        return 0

    target = _sql_table_reference(table, schema_name)

    if key_column is None:
        key_column = get_primary_key(table, schema_name)

    query = f"DELETE FROM {target} WHERE {key_column}=?"

    with get_connection() as conn:
        cursor = conn.cursor()
        count = 0

        for _, row in df.iterrows():
            cursor.execute(query, (row[key_column],))
            print(f"Delete : {target}:{row[key_column]}")
            count += cursor.rowcount

        conn.commit()
        return count

def execute_custom_query(query, params=None):
    with get_connection() as conn:
        return pd.read_sql(query, conn, params=params)


# ================================
# 🔹 DDL / Stagging / UPSERT
# ================================
def _quote_identifier(identifier):
    return f"[{str(identifier).replace(']', ']]')}]"


def _qualified_name(schema, table):
    return f"{_quote_identifier(schema)}.{_quote_identifier(table)}"


def _unquote_identifier(name):
    """Saca los corchetes de '[MiSchema].[MiTabla]' para poder validar cada parte."""
    return str(name).strip().replace("[", "").replace("]", "")


def _table_reference(table, schema_name=None):
    """
    Normaliza una referencia de tabla a (schema, nombre).

    Acepta 'Tabla', 'schema.Tabla', '[schema].[Tabla]' o schema_name='schema'.
    Sin schema devuelve (None, nombre) y la tabla queda sin cualificar, para no
    cambiar el comportamiento de las llamadas existentes.

    OJO: no soporta nombres de tabla con punto dentro, tipo '[Mi.Tabla]'.
    """
    name = str(table).strip()
    parsed = None
    if "." in name:
        parsed, _, name = name.partition(".")
    # schema_name explícito manda sobre el que venga dentro del nombre de la tabla.
    schema = str(schema_name).strip() if schema_name else parsed
    if schema is not None:
        schema = _validated_identifier(_unquote_identifier(schema), "schema_name")
    return schema, _validated_identifier(_unquote_identifier(name), "table")


def _sql_table_reference(table, schema_name=None):
    schema, name = _table_reference(table, schema_name)
    return _qualified_name(schema, name) if schema else name


def _database_can_create_tables(conn):
    cursor = conn.cursor()
    try:
        cursor.execute(_DB_CREATE_TABLE_QUERY)
        row = cursor.fetchone()
    finally:
        cursor.close()
    return bool(row) and int(row[0]) == 1


def _schema_candidates_from_rows(rows, db_can_create):
    named, owned = [], []
    for row in rows:
        name = str(row[0]).strip()
        can_create, can_alter, is_owner = int(row[1]), int(row[2]), int(row[3])
        if not (can_create or can_alter or is_owner or db_can_create):
            continue
        if is_owner:
            owned.append(name)
        else:
            named.append(name)

    ordered = sorted(named) + sorted(owned)
    return ["dbo"] + [name for name in ordered if name != "dbo"]


def _schema_candidates(conn):
    """
    Schemas donde podría crear tablas, ordenados por preferencia: dbo primero,
    después los que el usuario es dueño, luego el resto por nombre.

    Se devuelven candidatos y no un único schema porque HAS_PERMS_BY_NAME no
    refleja la herencia real: con CREATE TABLE a nivel DATABASE la creación en
    dbo puede fallar igual (2760) si el usuario no puede "usar" ese schema.
    El que sirva se confirma con el CREATE TABLE real.

    Si la consulta de metadatos falla (permisos o versión), no se aborta: se
    devuelve dbo y deja que el CREATE TABLE real decida.
    """
    try:
        db_can_create = _database_can_create_tables(conn)
        cursor = conn.cursor()
        try:
            cursor.execute(_USER_SCHEMAS_QUERY)
            rows = cursor.fetchall()
        finally:
            cursor.close()
    except pyodbc.Error as error:
        print(f"No se pudo leer los permisos por schema ({error}); se prueba dbo.")
        return ["dbo"]

    return _schema_candidates_from_rows(rows, db_can_create)


def _cache_resolved_schema(schema):
    global _RESOLVED_SCHEMA
    _RESOLVED_SCHEMA = schema


def _resolve_schema(conn, schema_name=None):
    """Devuelve el schema a usar, cacheando el resultado del primer análisis."""
    global _RESOLVED_SCHEMA

    if schema_name:
        return _validated_identifier(schema_name, "schema_name")
    if _RESOLVED_SCHEMA:
        return _RESOLVED_SCHEMA

    available = _schema_candidates(conn)
    if not available:
        try:
            db_can_create = "sí" if _database_can_create_tables(conn) else "no"
        except pyodbc.Error:
            db_can_create = "no se pudo verificar"
        raise ValueError(
            f"El usuario '{username}' no tiene permiso para crear tablas en "
            f"'{database}' (schemas de usuario encontrados: {available}).\n"
            f"   CREATE TABLE a nivel base: {db_can_create}\n"
            f"   Pedile a un admin: GRANT SELECT, ALTER ON SCHEMA::<esquema> TO [{username}];\n"
            f"   o creá uno propio: CREATE SCHEMA <nombre> AUTHORIZATION [{username}];"
        )

    _cache_resolved_schema(available[0])
    return available[0]


def _database_can_create_tables_solo_hint():
    try:
        with get_connection() as conn:
            return "sí" if _database_can_create_tables(conn) else "no"
    except pyodbc.Error:
        return "no se pudo verificar"


def _all_schemas_rejected(table_name, candidates, rejected):
    detail = "\n".join(f"   [{schema}]: {error}" for schema, error in rejected)
    hint = (
        f"   CREATE TABLE a nivel base: {_database_can_create_tables_solo_hint()}\n"
        f"   Pedile a un admin:\n"
        f"      GRANT SELECT, ALTER ON SCHEMA::dbo TO [{username}];\n"
        f"      o creá un schema propio: CREATE SCHEMA app AUTHORIZATION [{username}];"
    )
    return ValueError(
        f"No se pudo crear '{table_name}' en ningún schema (probados: {candidates}).\n"
        f"{detail}\n{hint}"
    )


def list_writable_schemas():
    """Schemas candidatos donde el usuario de la .env podría crear tablas."""
    with get_connection() as conn:
        return _schema_candidates(conn)


def list_user_schemas():
    """Diagnóstico: schemas de usuario con sus permisos y si son candidatos."""
    with get_connection() as conn:
        db_can_create = _database_can_create_tables(conn)
        cursor = conn.cursor()
        try:
            cursor.execute(_USER_SCHEMAS_QUERY)
            rows = cursor.fetchall()
        finally:
            cursor.close()

    candidates = set(_schema_candidates_from_rows(rows, db_can_create))
    records = [
        {
            "schema_name": str(row[0]).strip(),
            "create_table": int(row[1]),
            "alter": int(row[2]),
            "owner": int(row[3]),
            "candidate": int(str(row[0]).strip() in candidates),
        }
        for row in rows
    ]
    if not records:
        return pd.DataFrame(
            columns=["schema_name", "create_table", "alter", "owner", "candidate"]
        )
    return pd.DataFrame.from_records(records).sort_values("schema_name")


def _validated_identifier(identifier, label="identificador"):
    normalized = str(identifier).strip()
    if not _IDENTIFIER_PATTERN.match(normalized):
        raise ValueError(
            f"{label} inválido: '{identifier}'. "
            "Solo se permiten letras, números y '_', iniciando con letra o '_'."
        )
    return normalized


def _validated_type(base_type, column_name):
    normalized = re.sub(r"\s+", " ", str(base_type or "").strip())
    if not normalized:
        raise ValueError(f"Falta el tipo SQL de la columna '{column_name}'")
    if not _TYPE_PATTERN.match(normalized):
        raise ValueError(f"Tipo SQL inválido para la columna '{column_name}': '{base_type}'")
    return normalized


def _column_definitions(column_structure, pk_column):
    """
    Normaliza column_structure {columna: "TIPO [NULL|NOT NULL]"} a [(columna, declaración SQL)].
    Las declaraciones PRIMARY KEY del dict se ignoran: la PK la define pk_column.
    """
    if not isinstance(column_structure, dict) or not column_structure:
        raise ValueError("column_structure debe ser un dict no vacío con el formato {columna: tipo_sql}")

    resolved_pk = _validated_identifier(pk_column, "pk_column")
    definitions = []

    for column_name, sql_type in column_structure.items():
        name = _validated_identifier(column_name, "columna")
        raw = re.sub(r"\s+", " ", str(sql_type or "").strip())
        raw = _PRIMARY_KEY_PATTERN.sub("", raw).strip()

        nullability = _NULLABILITY_PATTERN.search(raw)
        base = _NULLABILITY_PATTERN.sub("", raw).strip()
        base = _validated_type(base, name)

        if name.lower() == resolved_pk.lower():
            nullability_text = "NOT NULL"
        elif nullability and nullability.group(0).upper().replace(" ", "") == "NOTNULL":
            nullability_text = "NOT NULL"
        else:
            nullability_text = "NULL" if nullability else ""

        definitions.append((name, f"{base} {nullability_text}".strip()))

    if resolved_pk.lower() not in {name.lower() for name, _ in definitions}:
        raise ValueError(f"pk_column '{pk_column}' no existe en column_structure")

    return definitions, resolved_pk


def _definitions_with_composite_pk(column_structure, pk_columns):
    """Igual que _column_definitions pero con PK compuesta: todas sus columnas van NOT NULL."""
    definitions, _ = _column_definitions(column_structure, pk_columns[0])
    lowered = {name.lower() for name in pk_columns}
    return [
        (
            name,
            f"{declaration} NOT NULL"
            if name.lower() in lowered and "NOT NULL" not in declaration.upper()
            else declaration,
        )
        for name, declaration in definitions
    ]



def _fetch_primary_key(conn, table, schema=None):
    query = """
        SELECT COLUMN_NAME
        FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
        WHERE OBJECTPROPERTY(OBJECT_ID(CONSTRAINT_SCHEMA+'.'+CONSTRAINT_NAME), 'IsPrimaryKey') = 1
        AND TABLE_NAME = ?
    """
    params = [table]
    if schema:
        query += " AND TABLE_SCHEMA = ?"
        params.append(schema)
    query += " ORDER BY ORDINAL_POSITION"

    cursor = conn.cursor()
    try:
        cursor.execute(query, tuple(params))
        rows = cursor.fetchall()
    finally:
        cursor.close()

    if not rows:
        raise Exception(f"No se encontró Primary Key en {table}")
    return str(rows[0][0]).strip()


def _table_exists(conn, table, schema=None):
    query = "SELECT 1 FROM sys.tables WHERE name = ? AND type = 'U'"
    params = [table]
    if schema:
        query += " AND SCHEMA_NAME(schema_id) = ?"
        params.append(schema)

    cursor = conn.cursor()
    try:
        cursor.execute(query, tuple(params))
        return cursor.fetchone() is not None
    finally:
        cursor.close()


def _fetch_columns(conn, table, schema=None):
    query = "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS"
    params = []
    if schema:
        query += " WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?"
        params = [schema, table]
    else:
        query += " WHERE TABLE_NAME = ?"
        params = [table]
    query += " ORDER BY ORDINAL_POSITION"

    cursor = conn.cursor()
    try:
        cursor.execute(query, tuple(params))
        return [
            (str(row[0]).strip(), str(row[1]).strip().lower(), row[2])
            for row in cursor.fetchall()
        ]
    finally:
        cursor.close()


def _schema_error_reason(error):
    """Motivo corto del 2760/229, para no volcar el traceback del driver en consola."""
    message = str(error)
    if "2760" in message:
        return "2760: no existe o no se puede usar"
    if "229" in message:
        return "229: permiso denegado"
    return message.splitlines()[0]


def _is_schema_permission_error(error):
    """2760 = schema inexistente o sin permiso; 229 = permiso denegado al objeto."""
    message = str(error)
    if any(code in message for code in _SCHEMA_ERROR_CODES):
        return True
    return "no tiene permisos para utilizarlo" in message


def _create_table_if_missing(conn, schema, table, definitions, primary_key=None):
    if _table_exists(conn, table, schema):
        return False

    columns_sql = ", ".join(
        f"{_quote_identifier(name)} {declaration}" for name, declaration in definitions
    )
    if primary_key:
        pk_columns = [primary_key] if isinstance(primary_key, str) else list(primary_key)
        key_list = ", ".join(_quote_identifier(name) for name in pk_columns)
        constraint = "PK_" + "_".join(pk_columns) + "_" + table
        columns_sql += (
            f", CONSTRAINT {_quote_identifier(constraint)} PRIMARY KEY ({key_list})"
        )

    cursor = conn.cursor()
    try:
        cursor.execute(f"CREATE TABLE {_qualified_name(schema, table)} ({columns_sql})")
    except pyodbc.Error as error:
        if _is_schema_permission_error(error):
            raise _SchemaUnavailable(schema, error) from error
        raise ValueError(
            f"No se pudo crear la tabla {_qualified_name(schema, table)}: {error}"
        ) from error
    finally:
        cursor.close()
    return True


def _to_db_value(value):
    # pyodbc espera None para SQL NULL; NaN/NaT/inf rompen los parámetros numéricos.
    if value is None:
        return None
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        try:
            return value.item()
        except (AttributeError, ValueError):
            return value
    return value


def _normalize_scalar(value):
    """Normaliza un valor para SQL sin alterar el contenido del texto.

    Solo recorta y convierte los vacios en NULL. Las comas se dejan intactas:
    hay textos legitimos que las usan (titulos, JSON, listas) y reemplazarlas
    por puntos corrompia el dato guardado. La coma decimal se convierte a punto
    unicamente en columnas numericas, ver `_coerce_series`.
    """
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return _to_db_value(value)


def _normalize_numeric(value):
    """Valor de una columna numerica: recorta y convierte la coma decimal a punto."""
    normalized = _normalize_scalar(value)
    if isinstance(normalized, str):
        return normalized.replace(",", ".")
    return normalized


def _coerce_series(series, sql_type):
    values = series.map(_normalize_scalar)
    if sql_type in _FLOAT_TYPES or sql_type in _DECIMAL_TYPES:
        values = pd.to_numeric(series.map(_normalize_numeric), errors="coerce")
    elif sql_type in _INT_TYPES:
        values = pd.to_numeric(series.map(_normalize_numeric), errors="coerce").round(0)
    elif sql_type in _BIT_TYPES:
        values = values.map(
            lambda value: None if value is None else (
                1 if str(value).strip().lower() in {"1", "true", "t", "yes", "y"}
                else 0 if str(value).strip().lower() in {"0", "false", "f", "no", "n"}
                else None
            )
        )
    elif sql_type in _DATETIME_TYPES:
        values = pd.to_datetime(values, errors="coerce")
    return values


def _describe_driver_error(error, columns):
    match = _DRIVER_PARAMETER_PATTERN.search(str(error))
    if not match:
        return str(error)
    position = int(match.group(1)) - 1
    if 0 <= position < len(columns):
        return (
            f"Columna problemática: '{columns[position]}' (parámetro {position + 1}). "
            f"Detalle driver: {error}"
        )
    return str(error)


def _sql_type_for_object_series(series, column_name):
    """
    Las columnas object pueden guardar cualquier cosa. Se mira el primer valor no nulo
    para no mandarle texto a una columna numérica/fecha (típico de df['FECHA'].dt.date).
    """
    sample = series.dropna()
    value = sample.iloc[0] if len(sample) else None

    if isinstance(value, (datetime.date, datetime.datetime)):
        return "DATETIME2(7)"
    if isinstance(value, (bool, np.bool_)):
        return "BIT"
    if isinstance(value, (numbers.Integral, np.integer)):
        return "BIGINT"
    if isinstance(value, (numbers.Real, Decimal, np.floating)):
        return "DECIMAL(38,6)"
    return _nvarchar_for_series(series)


# Anchos para NVARCHAR: se elige el primero que alcanza con el texto más largo de la
# columna, para no dejar tablas con 450 caracteres que después no alcanzan.
_NVARCHAR_BUCKETS = (50, 100, 250, 450, 800, 1500, 3000, 4000)


def _nvarchar_for_series(series):
    """Dimensiona un NVARCHAR a partir del texto más largo de la columna."""
    longest = series.dropna().astype(str).str.len().max()
    if pd.isna(longest):
        return "NVARCHAR(450)"
    needed = int(longest)
    for bucket in _NVARCHAR_BUCKETS:
        if needed <= bucket:
            return f"NVARCHAR({bucket})"
    return "NVARCHAR(MAX)"


def _sql_type_for_series(series, column_name):
    """Infiere el tipo SQL de una columna del DataFrame, dimensionando el texto."""
    sql_type = _base_sql_type_for_series(series, column_name)
    if _sql_type_family(sql_type) == "text":
        return _nvarchar_for_series(series)
    return sql_type


def _base_sql_type_for_series(series, column_name):
    """Inferye el tipo SQL de una columna del DataFrame."""
    dtype_name = str(series.dtype).strip().lower()


    if dtype_name.startswith("datetime64"):
        return "DATETIME2(7)"
    if dtype_name.startswith("timedelta") or dtype_name.startswith("period"):
        raise ValueError(
            f"Tipo de dato no soportado en SQL Server para la columna "
            f"'{column_name}': {series.dtype}"
        )
    if dtype_name == "object":
        return _sql_type_for_object_series(series, column_name)

    for prefix, sql_type in _DTYPE_PREFIXES:
        if dtype_name.startswith(prefix):
            return sql_type

    if dtype_name not in PANDAS_TO_SQL_TYPES:
        raise ValueError(
            f"No se pudo inferir el tipo SQL de la columna '{column_name}' ({series.dtype}). "
            f"Usá type_overrides={{'{column_name}': 'TIPO_SQL'}}."
        )
    return PANDAS_TO_SQL_TYPES[dtype_name]


def _sql_type_family(sql_type):
    return _SQL_TYPE_FAMILIES.get(re.split(r"[\s(]", str(sql_type).strip().lower())[0])


def _families_compatible(dataframe_family, table_family):
    if not dataframe_family or not table_family:
        return True
    if dataframe_family == table_family:
        return True
    return table_family in _FAMILY_COMPATIBILITY.get(dataframe_family, set())


_INT_TYPE_RANGES = {
    "tinyint": (0, 2**8 - 1),
    "smallint": (-(2**15), 2**15 - 1),
    "int": (-(2**31), 2**31 - 1),
    "bigint": (-(2**63), 2**63 - 1),
}


def _fits_integer_column(series, data_type):
    """True si el DataFrame entra en una columna entera sin perder informacion.

    Una columna de IDs que llega como float (porque tiene NaN, por ejemplo
    official_store_id) se infiere DECIMAL. Cargarla en un BIGINT es correcto
    siempre que todos los valores sean enteros y esten dentro del rango.
    """
    boundaries = _INT_TYPE_RANGES.get(str(data_type).strip().lower())
    if boundaries is None:
        return False
    values = pd.to_numeric(series.map(_normalize_numeric), errors="coerce").dropna()
    if values.empty:
        return True
    if not bool((values % 1 == 0).all()):
        return False
    lowest, highest = boundaries
    return bool(((values >= lowest) & (values <= highest)).all())


def _column_structure_from_dataframe(df, pk_column, type_overrides=None):
    """Convierte los dtypes de un DataFrame en {columna: 'TIPO_SQL [NULL|NOT NULL]'}."""
    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame")
    if len(df.columns) == 0:
        raise ValueError("df no tiene columnas")
    if df.empty:
        raise ValueError(
            "df no tiene filas: no se puede inferir el schema de la tabla. "
            "Traé al menos una fila a create_and_load()."
        )

    overrides = {}
    for column, sql_type in (type_overrides or {}).items():
        name = _validated_identifier(column, "columna")
        overrides[name.lower()] = _validated_type(sql_type, name)

    structure = {}
    for column in df.columns:
        name = _validated_identifier(column, "columna")
        override = overrides.get(name.lower())
        structure[name] = override if override else _sql_type_for_series(df[column], name)

    if pk_column.lower() not in {name.lower() for name in structure}:
        raise ValueError(f"pk_column '{pk_column}' no existe en el DataFrame")

    return structure


def _align_dataframe(df, table_columns):
    """Empareja el DataFrame con las columnas de la tabla. Devuelve [(nombre_sql, serie)]."""
    source_columns = {str(col).lower(): col for col in df.columns}
    aligned, missing = [], []

    for name, _, _ in table_columns:
        source = source_columns.get(name.lower())
        if source is None:
            missing.append(name)
        else:
            aligned.append((name, df[source]))

    if missing:
        raise ValueError(f"El DataFrame no tiene las columnas requeridas: {missing}")

    table_names = {name.lower() for name, _, _ in table_columns}
    ignored = [str(col) for col in df.columns if str(col).lower() not in table_names]
    if ignored:
        print(f"Columnas del DataFrame ignoradas: {ignored}")

    return aligned


def _validate_columns_against_table(aligned_columns, table_columns, table):
    """Verifica que los tipos del DataFrame sirvan para las columnas de la tabla."""
    table_metadata = {name: (data_type, length) for name, data_type, length in table_columns}
    problems = []

    for sql_name, series in aligned_columns:
        data_type, char_max_length = table_metadata[sql_name]
        table_family = _sql_type_family(data_type)
        df_family = _sql_type_family(_sql_type_for_series(series, sql_name))

        if not _families_compatible(df_family, table_family):
            if (
                df_family == "decimal"
                and table_family == "integer"
                and _fits_integer_column(series, data_type)
            ):
                continue
            problems.append(
                f"'{sql_name}': el DataFrame trae {df_family} y la columna es {data_type}"
            )
        elif table_family == "text" and char_max_length and char_max_length > 0:
            longest = series.dropna().astype(str).str.len().max()
            if pd.notna(longest) and longest > char_max_length:
                problems.append(
                    f"'{sql_name}': el DataFrame tiene textos de hasta {int(longest)} caracteres "
                    f"y la columna es {data_type}. Ampliala con "
                    f"ALTER TABLE ... ALTER COLUMN {sql_name} NVARCHAR(MAX), "
                    f"o borra la tabla y la recreás con create_and_load()."
                )

    if problems:
        raise ValueError(
            f"El DataFrame no coincide con la tabla '{table}':\n  - " + "\n  - ".join(problems)
        )


def _long_text_columns(aligned_columns, table_columns):
    """Columnas NVARCHAR donde el texto más largo del DataFrame no entra en la tabla.

    Devuelve [(sql_name, longitud_maxima)]. NVARCHAR(MAX) (length -1 o None) nunca
    aparece aca porque no tiene tope real.
    """
    table_metadata = {name: (data_type, length) for name, data_type, length in table_columns}
    long_columns = []
    for sql_name, series in aligned_columns:
        data_type, char_max_length = table_metadata[sql_name]
        if _sql_type_family(data_type) == "text" and char_max_length and char_max_length > 0:
            longest = series.dropna().astype(str).str.len().max()
            if pd.notna(longest) and longest > char_max_length:
                long_columns.append((sql_name, int(longest)))
    return long_columns


def _widen_text_tables(conn, schema, base_name, staging_name, long_columns):
    """Amplia a NVARCHAR(MAX) las columnas que no alcanzan, en base y staging."""
    for column, longest in long_columns:
        for table in (base_name, staging_name):
            cursor = conn.cursor()
            try:
                cursor.execute(
                    f"ALTER TABLE {_qualified_name(schema, table)} "
                    f"ALTER COLUMN {_quote_identifier(column)} NVARCHAR(MAX)"
                )
            finally:
                cursor.close()
        print(
            f"Columna '{column}' ampliada a NVARCHAR(MAX) en {_qualified_name(schema, base_name)} "
            f"(el DataFrame trae textos de hasta {longest} caracteres)."
        )


def _unsupported_value(value):
    """True si pyodbc no puede mandar ese valor (listas, arrays, dicts, sets)."""
    if value is None or value is pd.NA or value is pd.NaT:
        return False
    if isinstance(value, (str, bytes, bool, int, float, Decimal, datetime.date, datetime.time)):
        return False
    if isinstance(value, (numbers.Integral, numbers.Real, np.number)):
        return False
    return True


def _check_bindable(series, name):
    """
    pyodbc no puede bindear secuencias: si encuentra una lista o un array en una celda
    la toma como Table-Valued Parameter y falla con "A TVP's rows must be Sequence objects".
    """
    dtype = str(series.dtype).lower()
    if dtype not in ("object", "str", "string", "category"):
        return

    for value in series:
        if _unsupported_value(value):
            raise ValueError(
                f"La columna '{name}' tiene un valor de tipo {type(value).__name__}, "
                f"que SQL Server no acepta como parámetro.\n"
                f"   Ejemplo: {str(value)[:120]!r}\n"
                f"   Serializalo antes de cargar, por ejemplo:\n"
                f"     df[{name!r}] = df[{name!r}].map("
                f"lambda v: ', '.join(map(str, v)) if isinstance(v, (list, tuple, set)) else v)\n"
                f"   o, para listas de datos, con json:\n"
                f"     df[{name!r}] = df[{name!r}].map("
                f"lambda v: json.dumps(v) if isinstance(v, (list, dict)) else v)"
            )


def _load_dataframe(conn, schema, staging_name, aligned_columns, staging_columns):
    """TRUNCATE + INSERT ... executemany del DataFrame en la tabla staging."""
    target = _qualified_name(schema, staging_name)
    sql_names = {name for name, _, _ in staging_columns}
    staging_types = {name: data_type for name, data_type, _ in staging_columns}
    missing = [name for name, _ in aligned_columns if name not in sql_names]
    if missing:
        raise ValueError(
            f"La tabla staging {target} no tiene las columnas {missing}. "
            f"Recreala con create_and_load()."
        )

    prepared = pd.DataFrame({name: series for name, series in aligned_columns})
    for name, series in aligned_columns:
        prepared[name] = _coerce_series(series, staging_types[name])
        _check_bindable(prepared[name], name)

    records = [
        tuple(_to_db_value(value) for value in row)
        for row in prepared.itertuples(index=False, name=None)
    ]
    if not records:
        print("DataFrame vacío — sin cambios")
        return 0

    columns_sql = ", ".join(_quote_identifier(name) for name in prepared.columns)
    placeholders = ", ".join(["?"] * len(prepared.columns))
    insert_query = (
        f"INSERT INTO {target} ({columns_sql}) VALUES ({placeholders})"
    )

    cursor = conn.cursor()
    try:
        cursor.execute(f"TRUNCATE TABLE {target}")
        cursor.executemany(insert_query, records)
    except pyodbc.Error as error:
        raise ValueError(
            f"Error al insertar en {target}. "
            f"{_describe_driver_error(error, list(prepared.columns))}"
        ) from error
    finally:
        cursor.close()

    return len(records)


# ================================
# 🔹 Existencia de tablas
# ================================
def table_exists(table_name, schema_name=None):
    """
    True si la tabla existe en la DB intermedia. Pensado para que lo usen otros módulos.
    Busca primero en el schema de escritura y, si no está, en cualquier schema accesible.
    """
    try:
        name = _validated_identifier(table_name, "table_name")
    except ValueError:
        return False

    with get_connection() as conn:
        try:
            schema = _resolve_schema(conn, schema_name)
        except ValueError:
            return _table_exists(conn, name)
        return _table_exists(conn, name, schema) or _table_exists(conn, name)


def get_staging_table_name(table_name):
    return f"{_validated_identifier(table_name, 'table_name')}{STAGING_SUFFIX}"


# ================================
# 🔹 Migracion de columnas
# ================================
def ensure_columns(table_name, df, schema_name=None):
    """Agrega a la tabla y a su staging las columnas del DataFrame que falten.

    Sirve para cargar columnas nuevas en tablas ya creadas sin recrearlas ni
    perder datos. No elimina ni modifica columnas existentes. Devuelve la lista
    de columnas agregadas.
    """
    base_name = _validated_identifier(table_name, "table_name")
    staging_name = get_staging_table_name(base_name)

    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame")
    if len(df.columns) == 0:
        return []

    added = []
    with get_connection() as conn:
        schema = _resolve_schema(conn, schema_name)
        if not _table_exists(conn, base_name, schema):
            raise ValueError(
                f"La tabla {_qualified_name(schema, base_name)} no existe. "
                f"Usá create_and_load('{base_name}', df, pk_column) primero."
            )

        if not _table_exists(conn, staging_name, schema):
            cursor = conn.cursor()
            try:
                cursor.execute(
                    f"SELECT TOP 0 * INTO {_qualified_name(schema, staging_name)} "
                    f"FROM {_qualified_name(schema, base_name)}"
                )
            finally:
                cursor.close()
            print(f"Tabla staging {_qualified_name(schema, staging_name)} creada desde {base_name}.")

        existing = {name.lower() for name, _, _ in _fetch_columns(conn, base_name, schema)}
        staging_existing = {
            name.lower() for name, _, _ in _fetch_columns(conn, staging_name, schema)
        }
        for column in df.columns:
            name = str(column).strip()
            if not name:
                continue
            name = _validated_identifier(name, "columna")
            sql_type = None
            added_to_base = False
            for table, known in ((base_name, existing), (staging_name, staging_existing)):
                if name.lower() in known:
                    continue
                if sql_type is None:
                    sql_type = _sql_type_for_series(df[column], name)
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        f"ALTER TABLE {_qualified_name(schema, table)} "
                        f"ADD {_quote_identifier(name)} {sql_type} NULL"
                    )
                finally:
                    cursor.close()
                known.add(name.lower())
                if table == base_name:
                    added_to_base = True
            if added_to_base:
                added.append(name)
        conn.commit()

    if added:
        print(f"Columnas agregadas a {base_name}: {', '.join(added)}")
    return added


# ================================
# 🔹 CREATE + primera carga
# ================================
def _create_tables_in_candidates(base_name, definitions, pk_columns, schema_name=None):
    """
    Crea la tabla y su staging probando los schemas candidatos hasta que uno acepte el DDL.
    Devuelve (schema, staging_name, created, created_staging, rejected).
    """
    staging_name = get_staging_table_name(base_name)

    if schema_name:
        candidates = [_validated_identifier(schema_name, "schema_name")]
    else:
        with get_connection() as conn:
            # Si ya se resolvió antes (table_exists, una carga previa), se reintenta ese
            # primero: ya sabemos que funciona y se evita el ciclo de DDL descartable.
            cache = _RESOLVED_SCHEMA
            candidates = _schema_candidates(conn)
            if cache:
                candidates = [cache] + [c for c in candidates if c != cache]

    rejected = []
    for candidate in candidates:
        try:
            with get_connection() as conn:
                created = _create_table_if_missing(conn, candidate, base_name, definitions, pk_columns)
                created_staging = _create_table_if_missing(
                    conn, candidate, staging_name, definitions, None
                )
                conn.commit()
        except _SchemaUnavailable as error:
            # 2760/229 en este schema: se descarta y se prueba el siguiente.
            rejected.append((candidate, error))
            print(f"Schema [{candidate}] no usable ({_schema_error_reason(error)}).")
            continue
        _cache_resolved_schema(candidate)
        return candidate, staging_name, created, created_staging, rejected

    raise _all_schemas_rejected(base_name, candidates, rejected)


def create_and_load(table_name, df, pk_column, type_overrides=None, schema_name=None,
                    allow_deletions=False):
    """
    Crea la tabla y su staging a partir de los tipos del DataFrame, y hace la primera carga.
    Al terminar, la tabla staging queda vacía.

    df:             DataFrame fuente. Sus dtypes definen el schema
                    (int64>BIGINT, float64>DECIMAL(38,6), bool>BIT,
                    object/str>NVARCHAR(450), datetime64>DATETIME2(7)).
    pk_column:      columna del DataFrame que se define como PRIMARY KEY (NOT NULL).
    type_overrides: {columna: "TIPO_SQL"} para forzar un tipo (ej. {"NOTAS": "NVARCHAR(MAX)"}).
    schema_name:    schema destino. Si se omite se usa el primero donde el usuario tenga
                    CREATE TABLE (puede no ser dbo).
    allow_deletions: si es True, las filas que no vengan en df quedan con
                    IS_ACTIVE=0 (baja logica) y las presentes se marcan con
                    IS_ACTIVE=1 y LAST_SEEN_AT. Default False.

    Si la tabla ya existe no la recrea: valida el DataFrame y hace upsert.
    Devuelve {"inserted": n, "updated": n, "deleted": n, "loaded": n, "deactivated": n}.
    """
    base_name = _validated_identifier(table_name, "table_name")
    resolved_pk = _validated_identifier(pk_column, "pk_column")
    structure = _column_structure_from_dataframe(df, resolved_pk, type_overrides)
    definitions, _ = _column_definitions(structure, resolved_pk)

    schema, staging_name, created, created_staging, rejected = _create_tables_in_candidates(
        base_name, definitions, resolved_pk, schema_name
    )
    _report_tables(schema, base_name, staging_name, created, created_staging, rejected)

    return upsert(
        base_name,
        df,
        key_column=resolved_pk,
        schema_name=schema,
        allow_deletions=allow_deletions,
    )


def _report_tables(schema, base_name, staging_name, created, created_staging, rejected):
    if rejected:
        print(f"Schema elegido: [{schema}] (probados: {[s for s, _ in rejected] + [schema]})")
    print(f"{'Tabla creada' if created else 'Tabla ya existía'} : {_qualified_name(schema, base_name)}")
    print(
        f"{'Staging creada' if created_staging else 'Staging ya existía'} : "
        f"{_qualified_name(schema, staging_name)}"
    )


# ================================
# 🔹 Tabla hija (relación muchos a muchos)
# ================================
def create_and_load_children(
    parent_table,
    child_table,
    df,
    parent_key,
    child_columns,
    type_overrides=None,
    schema_name=None,
    replace=True,
):
    """
    Carga una tabla hija (una fila por relación) y, con replace=True, reemplaza el set de
    cada padre presente en el df. Todo en una transacción: si algo falla no queda a medias.

    Es la forma recomendada para guardar el resultado de un groupby(...).agg(list):
    en vez de una lista dentro de una columna, una fila por relación.

    parent_table:  tabla padre, solo para los mensajes (ej. "COSTS_OPG_KITS").
    child_table:   tabla hija a crear (ej. "COSTS_OPG_KITS_COMPONENTS").
    df:            columnas parent_key + child_columns, ya en forma larga (una fila por relación).
                   Ej: df.explode("LIST_COMPONENTS").
    parent_key:    columna de df que referencia al padre (ej. "ID").
    child_columns: columnas de df que forman la relación (ej. ["COMPONENT_ID"]).
    replace:       borra los hijos de los padres presentes en df antes de insertar.
    type_overrides: {columna: "TIPO_SQL"} para forzar un tipo.

    La PK de la tabla hija es compuesta (parent_key + child_columns), así que la misma
    relación no se puede repetir. Las filas totalmente duplicadas se descartan y se avisa.
    Devuelve {"deleted": n, "loaded": n}.
    """
    _parent = _validated_identifier(parent_table, "parent_table")
    base_name = _validated_identifier(child_table, "child_table")
    parent_col = _validated_identifier(parent_key, "parent_key")
    child_cols = [_validated_identifier(c, "child_columns") for c in child_columns]

    if not child_cols:
        raise ValueError("child_columns no puede estar vacío")
    if parent_col in child_cols:
        raise ValueError(f"parent_key '{parent_col}' no puede repetirse en child_columns")
    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame")

    required = [parent_col, *child_cols]
    missing = [name for name in required if name not in df.columns]
    if missing:
        raise ValueError(f"df no tiene las columnas: {missing}")

    if df.empty:
        print("DataFrame vacío — sin cambios")
        return {"deleted": 0, "loaded": 0}

    ignored = [str(c) for c in df.columns if c not in required]
    if ignored:
        print(f"Columnas del DataFrame ignoradas: {ignored}")

    work = df[required].copy()
    if replace:
        before = len(work)
        work = work.drop_duplicates()
        removed = before - len(work)
        if removed:
            print(f"Relaciones duplicadas descartadas: {removed}")

    structure = _column_structure_from_dataframe(work, parent_col, type_overrides)
    definitions = _definitions_with_composite_pk(structure, required)

    schema, staging_name, created, created_staging, rejected = _create_tables_in_candidates(
        base_name, definitions, required, schema_name
    )
    _report_tables(schema, base_name, staging_name, created, created_staging, rejected)

    child_target = _qualified_name(schema, base_name)
    staging_target = _qualified_name(schema, staging_name)
    column_list = ", ".join(_quote_identifier(name) for name in required)
    parent_quoted = _quote_identifier(parent_col)

    with get_connection() as conn:
        child_columns_meta = _fetch_columns(conn, base_name, schema)
        if not child_columns_meta:
            raise ValueError(
                f"No se pudieron leer las columnas de {child_target}. Recreala con create_and_load_children()."
            )
        staging_meta = _fetch_columns(conn, staging_name, schema)
        aligned = [(name, work[name]) for name, _, _ in child_columns_meta if name in work]
        _validate_columns_against_table(aligned, child_columns_meta, base_name)

        loaded = _load_dataframe(conn, schema, staging_name, aligned, staging_meta)

        cursor = conn.cursor()
        deleted = 0
        try:
            if replace:
                cursor.execute(
                    f"DELETE FROM {child_target} WHERE {parent_quoted} IN "
                    f"(SELECT DISTINCT {parent_quoted} FROM {staging_target})"
                )
                deleted = cursor.rowcount
            cursor.execute(
                f"INSERT INTO {child_target} ({column_list}) "
                f"SELECT {column_list} FROM {staging_target}"
            )
            inserted = cursor.rowcount
            cursor.execute(f"TRUNCATE TABLE {staging_target}")
        except pyodbc.Error as error:
            raise ValueError(
                f"Error al reemplazar los hijos en {child_target} (padre {_parent}). "
                f"{_describe_driver_error(error, required)}"
            ) from error
        finally:
            cursor.close()
        conn.commit()

    action = "reemplazados" if replace else "agregados"
    print(
        f"Hijo : {child_target}: {deleted} {action} + {inserted} insertados "
        f"de {loaded} filas, staging vaciada"
    )
    return {"deleted": deleted, "loaded": loaded}


# ================================
# 🔹 Bajas logicas (opcionales)
# ================================
def _ensure_soft_delete_columns(conn, schema, table):
    """Agrega IS_ACTIVE y LAST_SEEN_AT a la tabla si no existen. Devuelve las agregadas."""
    existing = {name.lower() for name, _, _ in _fetch_columns(conn, table, schema)}
    added = []

    for name, sql_type in SOFT_DELETE_DEFINITIONS.items():
        if name.lower() in existing:
            continue
        cursor = conn.cursor()
        try:
            cursor.execute(
                f"ALTER TABLE {_qualified_name(schema, table)} "
                f"ADD {_quote_identifier(name)} {sql_type}"
            )
        finally:
            cursor.close()
        added.append(name)

    return added


def _columns_for_merge(main_columns, df, allow_deletions):
    """
    Columnas que participan del MERGE.

    IS_ACTIVE y LAST_SEEN_AT las administra allow_deletions: si la tabla ya las
    tiene y el DataFrame no, se excluyen para no romper upserts normales. Con
    allow_deletions=True se excluyen siempre y se actualizan aparte.
    """
    managed = {name.lower() for name in SOFT_DELETE_COLUMNS}
    df_columns = {str(column).lower() for column in df.columns}

    selected = []
    for column in main_columns:
        name = column[0].lower()
        if name not in managed:
            selected.append(column)
        elif not allow_deletions and name in df_columns:
            selected.append(column)
    return selected


def _apply_soft_delete(conn, schema, base_name, staging_name, pk):
    """
    Marca IS_ACTIVE=1 y LAST_SEEN_AT para las filas presentes en staging, y
    IS_ACTIVE=0 para las que no vinieron en esta carga. Se ejecuta antes de
    truncar la staging. Devuelve (vistos, desactivados).
    """
    target = _qualified_name(schema, base_name)
    staging = _qualified_name(schema, staging_name)
    pk_sql = _quote_identifier(pk)
    active_sql = _quote_identifier("IS_ACTIVE")
    seen_sql = _quote_identifier("LAST_SEEN_AT")

    cursor = conn.cursor()
    try:
        cursor.execute(
            f"UPDATE {target} SET {active_sql} = 1, "
            f"{seen_sql} = SYSUTCDATETIME() "
            f"WHERE EXISTS ("
            f"SELECT 1 FROM {staging} AS source "
            f"WHERE source.{pk_sql} = {target}.{pk_sql})"
        )
        seen = cursor.rowcount

        cursor.execute(
            f"UPDATE {target} SET {active_sql} = 0 "
            f"WHERE NOT EXISTS ("
            f"SELECT 1 FROM {staging} AS source "
            f"WHERE source.{pk_sql} = {target}.{pk_sql}) "
            f"AND ({active_sql} = 1 OR {active_sql} IS NULL)"
        )
        deactivated = cursor.rowcount
    finally:
        cursor.close()

    return seen, deactivated


# ================================
# 🔹 UPSERT (staging > principal)
# ================================
def upsert(table_name, df, key_column=None, schema_name=None, allow_deletions=False):
    """
    UPSERT por MERGE: carga el DataFrame en la tabla staging, lo mergea contra la tabla
    principal y al finalizar vacía la tabla staging.

    Valida que el DataFrame tenga todas las columnas de la tabla y que sus tipos sean
    compatibles con los de la tabla. Si el texto más largo no entra en el NVARCHAR
    declarado, amplía esa columna a NVARCHAR(MAX) (en base y staging) automáticamente
    y continúa con la carga.
    Si algo falla, no se toca nada: la staging conserva la data para debuggear.

    key_column: PK del match. Si se omite se usa la PRIMARY KEY de la tabla.
    schema_name: schema donde viven las tablas. Si se omite se usa el primero donde el
                 usuario tenga CREATE TABLE (puede no ser dbo).
    allow_deletions: si es True, las filas de la tabla que no vengan en df se marcan
                 con IS_ACTIVE=0 (baja logica) y las presentes con IS_ACTIVE=1 y
                 LAST_SEEN_AT. Las columnas se agregan solas si faltan. Default False.
                 Con False el comportamiento es el de siempre: no se toca ninguna fila
                 que no esté en df.
    Devuelve {"inserted": n, "updated": n, "deleted": n, "loaded": n, "deactivated": n}.
    """
    base_name = _validated_identifier(table_name, "table_name")
    staging_name = get_staging_table_name(base_name)

    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame")

    with get_connection() as conn:
        schema = _resolve_schema(conn, schema_name)
        if not _table_exists(conn, base_name, schema):
            raise ValueError(
                f"La tabla {_qualified_name(schema, base_name)} no existe. "
                f"Usá create_and_load('{base_name}', df, pk_column) primero."
            )
        if not _table_exists(conn, staging_name, schema):
            raise ValueError(
                f"La tabla staging {_qualified_name(schema, staging_name)} no existe. "
                f"Usá create_and_load('{base_name}', df, pk_column) primero."
            )

        main_columns = _fetch_columns(conn, base_name, schema)
        staging_columns = _fetch_columns(conn, staging_name, schema)

        if df.empty:
            print("DataFrame vacío — sin cambios")
            return {"inserted": 0, "updated": 0, "deleted": 0, "loaded": 0,
                    "deactivated": 0}

        if allow_deletions:
            added = _ensure_soft_delete_columns(conn, schema, base_name)
            if added:
                conn.commit()
                main_columns = _fetch_columns(conn, base_name, schema)
                print(
                    f"Columnas de baja logica agregadas a {base_name}: "
                    f"{', '.join(added)}"
                )

        merge_columns = _columns_for_merge(main_columns, df, allow_deletions)
        aligned = _align_dataframe(df, merge_columns)
        long_text = _long_text_columns(aligned, merge_columns)
        if long_text:
            _widen_text_tables(conn, schema, base_name, staging_name, long_text)
            conn.commit()
            main_columns = _fetch_columns(conn, base_name, schema)
            merge_columns = _columns_for_merge(main_columns, df, allow_deletions)
            aligned = _align_dataframe(df, merge_columns)
        _validate_columns_against_table(aligned, merge_columns, base_name)

        pk = (
            _validated_identifier(key_column, "key_column")
            if key_column else _fetch_primary_key(conn, base_name, schema)
        )
        if pk not in {name for name, _, _ in main_columns}:
            raise ValueError(f"La columna PK '{pk}' no existe en la tabla '{base_name}'.")

        loaded = _load_dataframe(conn, schema, staging_name, aligned, staging_columns)

        merge_query = (
            f"MERGE INTO {_qualified_name(schema, base_name)} AS target\n"
            f"USING {_qualified_name(schema, staging_name)} AS source\n"
            f"ON target.{_quote_identifier(pk)} = source.{_quote_identifier(pk)}"
        )

        update_columns = [name for name, _, _ in merge_columns if name != pk]
        if update_columns:
            update_clause = ", ".join(
                f"target.{_quote_identifier(col)} = source.{_quote_identifier(col)}"
                for col in update_columns
            )
            merge_query += f"\nWHEN MATCHED THEN\n    UPDATE SET {update_clause}"

        insert_columns_sql = ", ".join(_quote_identifier(name) for name, _, _ in merge_columns)
        insert_values_sql = ", ".join(
            f"source.{_quote_identifier(name)}" for name, _, _ in merge_columns
        )
        merge_query += (
            f"\nWHEN NOT MATCHED BY TARGET THEN\n"
            f"    INSERT ({insert_columns_sql})\n"
            f"    VALUES ({insert_values_sql})"
        )
        # OUTPUT va DESPUES de los WHEN y antes del ';', si no: error 102
        merge_query += "\nOUTPUT $action;"

        inserted = updated = deleted = 0
        cursor = conn.cursor()
        try:
            cursor.execute(f"SET LOCK_TIMEOUT {LOCK_TIMEOUT_MS}")
            cursor.execute(merge_query)
            for row in cursor.fetchall():
                action = str(row[0]).strip().upper()
                if action == "INSERT":
                    inserted += 1
                elif action == "UPDATE":
                    updated += 1
                elif action == "DELETE":
                    deleted += 1
        except pyodbc.Error as error:
            message = str(error)
            if "8672" in message or "more than once" in message.lower():
                raise ValueError(
                    f"MERGE sobre '{base_name}': la staging tiene filas duplicadas para '{pk}'. "
                    f"No se puede actualizar/eliminar la misma fila más de una vez."
                ) from error
            raise ValueError(f"Error al ejecutar MERGE sobre '{base_name}': {message}") from error
        finally:
            cursor.close()

        deactivated = 0
        if allow_deletions:
            try:
                _, deactivated = _apply_soft_delete(
                    conn, schema, base_name, staging_name, pk
                )
            except pyodbc.Error as error:
                raise ValueError(
                    f"Error al aplicar bajas logicas sobre '{base_name}': {error}"
                ) from error

        cursor = conn.cursor()
        try:
            cursor.execute(f"TRUNCATE TABLE {_qualified_name(schema, staging_name)}")
        finally:
            cursor.close()
        conn.commit()

    detail = (
        f"{inserted} insertados, {updated} actualizados, {loaded} filas procesadas"
        f", staging vaciada"
    )
    if allow_deletions:
        detail += f", {deactivated} desactivados"
    print(f"Upsert : {_qualified_name(schema, base_name)}: {detail}")
    return {
        "inserted": inserted,
        "updated": updated,
        "deleted": deleted,
        "loaded": loaded,
        "deactivated": deactivated,
    }


