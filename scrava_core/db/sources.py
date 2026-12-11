"""Additional Data Sources engine (SQL Server ``CevenAdditionalDataSources``).

The engine is generic: it creates and reads tables in the deployment's
Additional Sources database and never contains client domain logic. Paths and
credentials come from :func:`scrava_core.runtime.resolve_runtime`, so importing
this module reads no ``.env`` file and opens no connection:

* :func:`_connection_string` loads ``LoginDB/UserSources.env`` lazily with
  ``override=False``.
* :func:`get_connection` is the only function that opens a connection.
"""

from __future__ import annotations

import time
from functools import lru_cache

import pandas as pd

from scrava_core.db.connections import ConnectionManager, load_connections
from scrava_core.runtime import resolve_runtime

try:
    import pyodbc
except ImportError:  # permite importar el modulo para tests sin driver ODBC
    pyodbc = None

try:
    from scrava_core.events.registry import notificable
except ImportError:  # el core funciona sin la capa de notificaciones del perfil

    def notificable(*_args, **_kwargs):
        def decorator(func):
            return func

        return decorator


__all__ = [
    "get_connection",
    "read_db_to_dataframe",
    "new_source_creation",
    "list_tables_with_columns",
    "read_lookup_table",
    "select_table_data",
    "import_schema",
    "insert_new_data_validated",
    "select_table_headers",
    "count_table_rows",
    "select_data_page",
]

# ------------------------------- User Sources ---------------------------------


@lru_cache(maxsize=1)
def _manager() -> ConnectionManager:
    """Return the named-connection manager for Additional Sources.

    ``ConnectionManager`` loads the ``[connections.sources]`` env file in an
    isolated way: it does not leave ``DB_SERVER``/``DB_NAME`` from another
    connection in ``os.environ``. That matters because the main DB,
    AdditionalSources and the intermediate DB all use the same variable names.
    """
    runtime = resolve_runtime()
    connections = load_connections(
        config_path=runtime.config_path,
        app_root=runtime.app_root,
    )
    return ConnectionManager(connections, runtime)


def _connection_string() -> str:
    """Build the Additional Sources connection string on demand."""
    return _manager().connection_string("sources")


#------------------------------------------------------------------Get conection


def get_connection():
    if pyodbc is None:
        raise RuntimeError(
            "pyodbc no esta instalado; instala el driver para consultar AdditionalSources."
        )
    return _manager().connect("sources")


#------------------------------- DB Operations ---------------------------------
def read_db_to_dataframe(query):
    try:
        conn = get_connection()
        df = pd.read_sql_query(query, conn)
        conn.close()
        return df
    except Exception as e:
        print(e)
        return pd.DataFrame()


@notificable("nueva_fuente_creada")
def new_source_creation(table_name, columns_def):
    """
    Crea una tabla en SQL Server si no existe y la relaciona con SystemRegister mediante systemID.
    Si se elimina un registro en SystemRegister, se elimina en cascada en la tabla hija.
    """
    try:
        conn = get_connection()
        cursor = conn.cursor()

        # Agregar systemID a las columnas recibidas
        updated_columns = columns_def.copy()
        updated_columns["systemID"] = "NVARCHAR(150) NOT NULL"

        columns_with_types = ', '.join([f"{col} {dtype}" for col, dtype in updated_columns.items()])

        create_table_query = f"""
        IF NOT EXISTS (SELECT * FROM sys.tables WHERE name = '{table_name}')
        BEGIN
            CREATE TABLE {table_name} ({columns_with_types});
        END
        """

        cursor.execute(create_table_query)
        conn.commit()

        # Crear FK si no existe
        fk_name = f"FK_{table_name}_SystemRegister"
        fk_query = f"""
        IF NOT EXISTS (
            SELECT * FROM sys.foreign_keys WHERE name = '{fk_name}'
        )
        ALTER TABLE {table_name}
        ADD CONSTRAINT {fk_name}
        FOREIGN KEY (systemID)
        REFERENCES SystemRegister(systemID)
        ON DELETE CASCADE;
        """

        cursor.execute(fk_query)
        conn.commit()

        cursor.close()
        conn.close()
        return True

    except Exception as e:
        print(f"Error: {e}")
        return False


def list_tables_with_columns():
    """
    Devuelve un diccionario con todas las tablas de la base y sus columnas con tipo de dato y si admiten NULL.
    {
        "Tabla1": [("Col1", "INT", "NO"), ("Col2", "NVARCHAR(255)", "YES")],
        "Tabla2": [("ColA", "DATETIME", "YES"), ("ColB", "BIT", "NO")]
    }
    """
    try:
        with get_connection() as conn:
            cursor = conn.cursor()
            query = """
                SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, IS_NULLABLE
                FROM INFORMATION_SCHEMA.COLUMNS
                ORDER BY TABLE_NAME, ORDINAL_POSITION
            """
            cursor.execute(query)
            rows = cursor.fetchall()

        # Construir diccionario
        tables_dict = {}
        for table_name, column_name, data_type, is_nullable in rows:
            if table_name not in tables_dict:
                tables_dict[table_name] = []
            tables_dict[table_name].append((column_name, data_type, is_nullable))
        return tables_dict
    except Exception as e:
        print(f"Error listando tablas: {e}")
        return {}


# ---------------------------- Lookup / SELECT --------------------------------

_LOOKUP_IGNORED_TABLES = {"sysdiagrams", "systemregister"}
_LOOKUP_OPERATORS = (
    "==",
    "!=",
    ">",
    ">=",
    "<",
    "<=",
    "in",
    "not_in",
    "contains",
    "is_null",
    "not_null",
)


def _quote_identifier(value, kind: str = "identificador") -> str:
    """Valida y encierra un identificador SQL entre corchetes, escapando ']'."""
    if not isinstance(value, str):
        raise ValueError(f"El {kind} debe ser texto.")
    text = value.strip()
    if not text:
        raise ValueError(f"El {kind} no puede estar vacio.")
    if "\x00" in text:
        raise ValueError(f"El {kind} contiene caracteres invalidos.")
    return "[" + text.replace("]", "]]") + "]"


def _table_column_names(table_columns) -> list:
    names = []
    for entry in table_columns or []:
        name = entry[0] if isinstance(entry, (list, tuple)) else entry
        if name is not None:
            names.append(str(name))
    return names


def _lookup_tables() -> dict:
    """Esquema de AdditionalSources sin las tablas de sistema."""
    tables = list_tables_with_columns() or {}
    return {
        str(name): table_columns
        for name, table_columns in tables.items()
        if str(name).lower() not in _LOOKUP_IGNORED_TABLES
    }


def _resolve_table_name(schema: dict, table_name: str) -> str:
    _quote_identifier(table_name, "nombre de tabla")
    clean = str(table_name).strip()
    if clean in schema:
        return clean

    lowered = {str(name).lower(): str(name) for name in schema}
    match = lowered.get(clean.lower())
    if match is not None:
        return match

    available = ", ".join(sorted(schema)) or "(sin tablas disponibles)"
    raise ValueError(
        f"La tabla '{clean}' no existe en AdditionalSources. Disponibles: {available}"
    )


def _resolve_column_name(column, available_columns, context: str = "columna") -> str:
    _quote_identifier(column, context)
    clean = str(column).strip()
    if available_columns is None:
        return clean
    available = [str(name) for name in available_columns]
    if clean in available:
        return clean

    lowered = {name.lower(): name for name in available}
    match = lowered.get(clean.lower())
    if match is not None:
        return match

    detail = ", ".join(available) or "(sin columnas)"
    raise ValueError(
        f"La {context} '{clean}' no existe. Columnas disponibles: {detail}"
    )


def _normalize_lookup_columns(columns, available_columns=None) -> list:
    if columns in (None, "", []):
        return []
    if isinstance(columns, str):
        columns = [columns]
    elif isinstance(columns, (list, tuple, set)):
        columns = list(columns)
    else:
        raise ValueError("'columns' debe ser una lista de columnas.")

    normalized = []
    for column in columns:
        normalized.append(_resolve_column_name(column, available_columns))
    return list(dict.fromkeys(normalized))


def _normalize_lookup_filters(filters, available_columns=None) -> list:
    if filters in (None, "", []):
        return []
    if isinstance(filters, dict):
        filters = [filters]
    if not isinstance(filters, (list, tuple)):
        raise ValueError("'filters' debe ser una lista de filtros.")

    normalized = []
    for item in filters:
        if not isinstance(item, dict):
            raise ValueError("Cada filtro debe ser un objeto {column, operator, value}.")

        column = item.get("column")
        if column in (None, ""):
            raise ValueError("Cada filtro necesita 'column'.")
        column = _resolve_column_name(column, available_columns, "columna de filtro")

        operator = str(item.get("operator") or item.get("op") or "==").strip().lower()
        if operator not in _LOOKUP_OPERATORS:
            raise ValueError(
                f"Operador de filtro no soportado: {operator!r}. "
                f"Usa: {', '.join(_LOOKUP_OPERATORS)}"
            )

        value = item.get("value")
        if operator == "contains" and value is None:
            raise ValueError(f"El filtro contains de '{column}' necesita un valor.")
        if operator in ("in", "not_in"):
            values = list(value) if isinstance(value, (list, tuple, set)) else [value]
            if not values:
                raise ValueError(f"El filtro {operator} de '{column}' necesita valores.")
            value = values

        normalized.append({"column": column, "operator": operator, "value": value})
    return normalized


def _build_lookup_query(
    table_name: str,
    columns=None,
    filters=None,
    limit=None,
    table_columns=None,
) -> tuple:
    """Construye ``(sql, params)`` para un SELECT parametrizado de AdditionalSources.

    ``table_columns`` es opcional: si se informa, valida columnas y filtros
    contra ese esquema. Sin el, solo valida la sintaxis de los identificadores
    (util para probar el SQL sin conexion).
    """
    table_sql = _quote_identifier(table_name, "nombre de tabla")
    available_columns = (
        _table_column_names(table_columns) if table_columns is not None else None
    )

    selected = _normalize_lookup_columns(columns, available_columns)
    if selected:
        select_sql = ", ".join(_quote_identifier(column) for column in selected)
    else:
        select_sql = "*"

    top_sql = ""
    if limit is not None:
        if isinstance(limit, bool):
            raise ValueError("'limit' debe ser un entero positivo.")
        try:
            limit_value = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("'limit' debe ser un entero positivo.") from exc
        if limit_value <= 0:
            raise ValueError("'limit' debe ser mayor a cero.")
        top_sql = f"TOP ({limit_value}) "

    where_parts = []
    params = []
    for item in _normalize_lookup_filters(filters, available_columns):
        column_sql = _quote_identifier(item["column"])
        operator = item["operator"]
        value = item["value"]

        if operator == "==":
            where_parts.append(f"{column_sql} = ?")
            params.append(value)
        elif operator == "!=":
            where_parts.append(f"{column_sql} <> ?")
            params.append(value)
        elif operator in (">", ">=", "<", "<="):
            where_parts.append(f"{column_sql} {operator} ?")
            params.append(value)
        elif operator in ("in", "not_in"):
            placeholders = ", ".join("?" for _ in value)
            keyword = "IN" if operator == "in" else "NOT IN"
            where_parts.append(f"{column_sql} {keyword} ({placeholders})")
            params.extend(value)
        elif operator == "contains":
            where_parts.append(f"{column_sql} LIKE ?")
            params.append(f"%{value}%")
        elif operator == "is_null":
            where_parts.append(f"{column_sql} IS NULL")
        elif operator == "not_null":
            where_parts.append(f"{column_sql} IS NOT NULL")

    query = f"SELECT {top_sql}{select_sql} FROM {table_sql}"
    if where_parts:
        query += " WHERE " + " AND ".join(where_parts)
    return query, params


def read_lookup_table(table_name, columns=None, filters=None, limit=None) -> pd.DataFrame:
    """Lee una tabla de AdditionalSources para usarla como lookup en una receta.

    Valida la tabla y las columnas contra ``list_tables_with_columns()`` y
    devuelve un DataFrame. Los valores de los filtros viajan como parametros
    de pyodbc; nunca se interpolan en el SQL.
    """
    schema = _lookup_tables()
    resolved_table = _resolve_table_name(schema, table_name)
    available_columns = _table_column_names(schema.get(resolved_table) or [])

    query, params = _build_lookup_query(
        resolved_table,
        columns=columns,
        filters=filters,
        limit=limit,
        table_columns=available_columns,
    )

    connection = get_connection()
    try:
        return pd.read_sql_query(query, connection, params=params or None)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"No se pudo leer la tabla '{resolved_table}': {exc}"
        ) from exc
    finally:
        connection.close()


def select_table_data(tableName):
    try:
        # Evitar comillas simples
        query = f"SELECT * FROM [{tableName}]"
        return read_db_to_dataframe(query)
    except Exception as e:
        print(f"Error al seleccionar datos de {tableName}: {e}")
        return None


def import_schema(tableName):
    try:
        with get_connection() as conn:
            cursor = conn.cursor()

            # Consulta mejorada que incluye información de columnas IDENTITY
            query = """
                SELECT 
                    c.TABLE_NAME,
                    c.COLUMN_NAME, 
                    c.DATA_TYPE,
                    c.IS_NULLABLE,
                    COLUMNPROPERTY(OBJECT_ID(c.TABLE_SCHEMA + '.' + c.TABLE_NAME), c.COLUMN_NAME, 'IsIdentity') AS IS_IDENTITY
                FROM INFORMATION_SCHEMA.COLUMNS c
                WHERE c.TABLE_NAME = ?
                ORDER BY c.ORDINAL_POSITION
            """
            cursor.execute(query, tableName)
            rows = cursor.fetchall()

            # Construir diccionario con información de IDENTITY
            tables_dict = {}
            for table_name, column_name, data_type, is_nullable, is_identity in rows:
                if table_name not in tables_dict:
                    tables_dict[table_name] = []

                # Agregar "IDENTITY" al tipo de datos si la columna es autoincremental
                if is_identity == 1:
                    data_type = f"{data_type} IDENTITY"

                tables_dict[table_name].append((column_name, data_type, is_nullable))

        return tables_dict

    except Exception as e:
        print(f"Error importando schema: {e}")
        # Fallback: Si la consulta falla, intentar con la consulta original
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                query = """
                    SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, IS_NULLABLE
                    FROM INFORMATION_SCHEMA.COLUMNS
                    WHERE TABLE_NAME = ?
                    ORDER BY ORDINAL_POSITION
                """
                cursor.execute(query, tableName)
                rows = cursor.fetchall()

                tables_dict = {}
                for table_name, column_name, data_type, is_nullable in rows:
                    if table_name not in tables_dict:
                        tables_dict[table_name] = []
                    tables_dict[table_name].append((column_name, data_type, is_nullable))
            return tables_dict
        except Exception as e2:
            print(f"Error en fallback: {e2}")
            return {}


def _to_db_param(value):
    """Convierte un valor del DataFrame en un parámetro que pyodbc acepta.

    pandas representa las celdas vacías como NaN/NaT y pyodbc rechaza NaN e inf
    con ``22003 Numeric value out of range`` aunque la columna destino sea de
    texto. SQL NULL se manda como None; los escalares de numpy se pasan a tipos
    nativos de Python.
    """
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


def _executemany_with_retry(conn, cursor, insert_query, rows, max_retries=3):
    """
    Ejecuta executemany y reintenta el lote ante errores transitorios de conexión
    (SQLSTATE 08xxx: 08S01, 08S02, ...). Si la conexión murió, reconecta y
    devuelve los handles nuevos para que el llamador siga usando los correctos.
    """
    max_retries = max(1, max_retries)

    for intento in range(1, max_retries + 1):
        try:
            cursor.executemany(insert_query, rows)
            conn.commit()
            return conn, cursor
        except pyodbc.OperationalError as e:
            sqlstate = str(e.args[0]) if e.args else ""
            if not sqlstate.startswith("08") or intento == max_retries:
                raise
            print(f"Error transitorio {sqlstate} (intento {intento}/{max_retries}): {e}")
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                cursor.close()
                conn.close()
            except Exception:
                pass
            time.sleep(2 * intento)
            conn = get_connection()
            cursor = conn.cursor()
            cursor.fast_executemany = True

    return conn, cursor


def insert_new_data_validated(
        df: pd.DataFrame,
        table_name: str,
        system_id: str,
        usuario: str,
        autoincrement_cols: list = None,
        batch_size: int = 5000,
        max_retries: int = 3,
        operation_file_name: str | None = None
    ):
    """
    Inserta datos en SQL Server y registra la operación en SystemRegister.

    - Inserta un registro en SystemRegister (systemID, usuario, fecha, OperationFileName).
    - Inserta los datos del DataFrame en la tabla destino, incluyendo systemID.
    - Excluye columnas autoincrementales del INSERT.
    - Inserta por lotes con commit parcial: evita mandar cientos de miles de
      filas en un único executemany, que agota la memoria del driver ODBC y
      termina cerrando la conexión (error 08S01 / 233).

    Args:
        df (pd.DataFrame): DataFrame validado
        table_name (str): Nombre de la tabla destino
        system_id (str): Identificador único del lote/proceso
        usuario (str): Usuario responsable
        autoincrement_cols (list): Columnas autoincrementales
        batch_size (int): Filas por lote (default 5000)
        max_retries (int): Reintentos por lote ante errores transitorios de conexión
        operation_file_name (str | None): Nombre del archivo de origen, si aplica
    """

    if autoincrement_cols is None:
        autoincrement_cols = []

    # Agregar systemID a cada fila del DataFrame si no está
    if "systemID" not in df.columns:
        df = df.copy()
        df["systemID"] = system_id

    # Filtrar columnas autoincrementales
    cols_to_insert = [col for col in df.columns if col not in autoincrement_cols]

    if not cols_to_insert:
        raise ValueError("No hay columnas para insertar (todas son autoincrementales).")

    insert_query = (
        f"INSERT INTO {table_name} ({', '.join(cols_to_insert)}) "
        f"VALUES ({', '.join(['?'] * len(cols_to_insert))})"
    )

    total_rows = len(df)

    conn = get_connection()
    cursor = conn.cursor()
    cursor.fast_executemany = True

    # ---- 1. Registrar en SystemRegister ----
    try:
        insert_sys_query = """
        INSERT INTO SystemRegister (systemID, usuario, fecha, OperationFileName)
        VALUES (?, ?, GETDATE(), ?);
        """
        cursor.execute(insert_sys_query, (system_id, usuario, operation_file_name))
        conn.commit()
    except Exception as e:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
        raise Exception(f"Error registrando en SystemRegister: {e}")

    # ---- 2. Insert en tabla destino, lote por lote ----
    try:
        for inicio in range(0, total_rows, batch_size):
            fin = min(inicio + batch_size, total_rows)

            # Se materializa solo el lote actual: la memoria queda acotada por batch_size
            lote = [
                tuple(_to_db_param(value) for value in row)
                for row in df.iloc[inicio:fin][cols_to_insert]
                  .astype(object)
                  .itertuples(index=False, name=None)
            ]

            conn, cursor = _executemany_with_retry(
                conn, cursor, insert_query, lote, max_retries=max_retries
            )
            print(f"{table_name}: {fin}/{total_rows} filas insertadas")

    except Exception as e:
        # Si falló a mitad de camino, deshacer lo insertado de este systemID
        try:
            cursor.close()
            conn.close()
        except Exception:
            pass

        cleanup_conn = None
        try:
            cleanup_conn = get_connection()
            cleanup_conn.execute(f"DELETE FROM {table_name} WHERE systemID = ?", (system_id,))
            cleanup_conn.execute("DELETE FROM SystemRegister WHERE systemID = ?", (system_id,))
            cleanup_conn.commit()
        except Exception as cleanup_error:
            print(f"No se pudo limpiar el lote {system_id}: {cleanup_error}")
        finally:
            if cleanup_conn is not None:
                try:
                    cleanup_conn.close()
                except Exception:
                    pass

        raise Exception(f"Error insertando en {table_name}: {e}") from e

    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def select_table_headers(tableName):
    try:
        query = f"SELECT TOP 0 * FROM [{tableName}]"
        return read_db_to_dataframe(query)
    except Exception as e:
        print(f"Error al seleccionar datos de {tableName}: {e}")
        return pd.DataFrame()


def count_table_rows(tableName):
    try:
        query = f"SELECT COUNT(*) AS TotalRows FROM [{tableName}]"
        df = read_db_to_dataframe(query)
        if not df.empty:
            return int(df.at[0, 'TotalRows'])
        return 0
    except Exception as e:
        print(f"Error al contar filas de {tableName}: {e}")
        return -1


def select_data_page(table_name,offset,rows_per_page):
    try:
        query=f"""
            SELECT * 
            FROM {table_name}
            ORDER BY (SELECT NULL)
            OFFSET {offset} ROWS
            FETCH NEXT {rows_per_page} ROWS ONLY;
        """
        return read_db_to_dataframe(query)
    except Exception as e:
        print(f"Error al seleccionar datos de {table_name}: {e}")
        return pd.DataFrame()
