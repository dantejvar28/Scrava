import streamlit as st
import pandas as pd
import os
import re
import sys
import time
import json
import ast
from pathlib import Path
from scrava_core.events.registry import notificable
from scrava_core.integrations.netsuite import mirror as nsl
from scrava_core.integrations.netsuite import query_constructor as tqc
from scrava_core.runtime import resolve_runtime
from scrava_core.ui.widgets.ConfirmDialog import ConfirmDialog
from scrava_core.ui.widgets.LoadingSpinner import LoadingSpinner
from scrava_core.integrations.netsuite.schedule_calendar_ui import (
    persist_schedule_behavior,
    render_schedule_calendar,
    rows_from_dataframe,
)

PAGE_CONFIG={
    "id": "core.scravalink",
    "title": "Scravalink",
    "visible": 1,
    "MinRolAccess": 100,
    "priority": 4
}

_RUNTIME = resolve_runtime()
_PROJECT_ROOT = _RUNTIME.app_root
_QUERIES_ENGINE_FOLDER = _RUNTIME.engine_queries_dir
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

@st.cache_data(ttl=3600)
def cache_get_netsuite_data(query):
    return nsl.get_netsuite_data(query)

@notificable("query_saved")
def save_query(columns, main_table, main_table_alias, joins, filters,querycategory="User", user="Invitado",db_engine="SQLServer",file_name="query.sql", query_clauses=None):
    tqc.InitializeOtherQuery(columns, main_table, main_table_alias, joins, filters, db_engine, other_query_clauses=query_clauses)
    tqc.SaveQueryToFile(tqc.ConstructQuery("select", db_engine), file_name, user, querycategory)
    tqc.ClearGlobalQueryData()
@notificable("new_query_created")
def save_new_query(columns, main_table, main_table_alias, joins, filters,querycategory="User", user="Invitado",db_engine="SQLServer",file_name="new_query.sql", query_clauses=None):
    tqc.InitializeOtherQuery(columns, main_table, main_table_alias, joins, filters, db_engine, other_query_clauses=query_clauses)
    tqc.SaveQueryToFile(tqc.ConstructQuery("select", db_engine), file_name, user, querycategory)
    tqc.ClearGlobalQueryData() 

def _ensure_cleanup_index_on_save(table_to_schedule, preview_json):
    """
    Si la configuración guardada habilita la limpieza de sobrantes con columna de
    período, asegura que la tabla espejo tenga un índice sobre esa columna de fecha.
    Sin ese índice, delete_unmatched_in_period se saltea por seguridad y la
    limpieza por período no borra los sobrantes.
    """
    try:
        config = json.loads(preview_json) if isinstance(preview_json, str) else preview_json
        if not isinstance(config, dict):
            return
        cleanup_settings = config.get("cleanup_unmatched")
        if not isinstance(cleanup_settings, dict) or not bool(cleanup_settings.get("enabled", False)):
            return
        period_column = str(config.get("columna_periodo") or "").strip()
        if not period_column:
            period_column = str(cleanup_settings.get("date_column") or "").strip()
        if not period_column:
            return
        if not nsl.verify_if_exists_on_server(table_to_schedule):
            return

        query_text = ""
        query_path_info = nsl.get_query_real_path(table_to_schedule)
        if isinstance(query_path_info, tuple):
            try:
                query_path, _ = query_path_info
                query_text = Path(query_path).read_text(encoding="utf-8")
            except Exception:
                query_text = ""

        resolved_column = period_column
        if query_text:
            resolved_column = nsl.resolve_mirror_column_reference(query_text, period_column)

        message = nsl.ensure_index_on_table(
            table_to_schedule,
            [resolved_column],
            index_name=f"IX_{table_to_schedule}_CLEANUP_PERIOD",
            user=st.session_state.get("user_email", "QueriesAdmin"),
        )
        st.caption(f"Índice de limpieza: {message}")
    except Exception as e:
        print(f"Advertencia asegurando índice de limpieza para {table_to_schedule}: {e}")

@notificable("scravalink_schedule_updated")
def save_schedule_configuration(table_to_schedule, preview_json):
    nsl.change_update_behavior(
                    table_to_schedule,
                    preview_json,
                )
    _ensure_cleanup_index_on_save(table_to_schedule, preview_json)
    st.success("Configuración guardada correctamente")
    time.sleep(3)
    st.cache_data.clear()
    st.cache_resource.clear()
    st.rerun()

def GetQueryFiles():
    """
    This function will get all .sql files from the Queries folder and its subfolders, and return them in a list with their path and name. 
    if the query is in a subfolder of Queries, the path will include the subfolder name, for example: Queries/UserQueries/username/query.sql, 
    if the query is in the main Queries folder, the Name will be Queries/query.sql.
    """
    query_files = []
    queries_folder = _QUERIES_ENGINE_FOLDER
    
    # Asegurar que la carpeta existe
    Path(queries_folder).mkdir(parents=True, exist_ok=True)
    
    for root, dirs, files in os.walk(queries_folder):
        for file in files:
            if file.endswith(".sql"):
                file_path = os.path.join(root, file)
                parent = Path(file_path).parent.name
                if parent == "Main":
                    category = parent
                else:
                    parent_path = Path(file_path).parent
                    parent1 = parent_path.parents[1].name if len(parent_path.parents) > 1 else ""
                    if parent1 == "User":
                        category = parent1
                    else:
                        category = "Other"        
                    
                relative_path = os.path.relpath(file_path, str(queries_folder)).replace("\\", "/")
                query_files.append({"name": file, "path": file_path, "display_name": relative_path, "category": category})
    query_files.sort(key=lambda x: x["display_name"].lower())
    return query_files

@st.cache_data(ttl=3600)
def cache_insert_data_on_staging_table(netsuite_data, table_name):
    nsl.insert_data_on_staging_table(netsuite_data, table_name)

@st.cache_data(ttl=3600)
def cache_get_netsuite_data(query):
    return nsl.get_netsuite_data(query)

@st.cache_data(ttl=3600)
def get_netsuite_data_preview(query_path):
    """Get preview of netsuite data with LIMIT."""
    try:
        query = tqc.LoadQueryFromFile(query_path)
        query_components = tqc.DisassembleQuery(query)
        tqc.InitializeOtherQuery(
            query_components[0],
            query_components[1],
            query_components[5],
            query_components[2],
            query_components[3],
            query_components[4],
        )
        select_10_query = tqc.ConstructQuery("select10", "Netsuite")
        netsuite_data = nsl.get_netsuite_data(select_10_query)
        tqc.ClearGlobalQueryData()

        if isinstance(netsuite_data, pd.DataFrame):
            return netsuite_data
        if isinstance(netsuite_data, list):
            return pd.DataFrame(netsuite_data)
        return pd.DataFrame()
    except Exception as e:
        st.error(f"Error al obtener preview de datos de Netsuite: {e}")
        return pd.DataFrame()


@st.cache_data(ttl=3600)
def cache_check_if_exists_on_server(table_name):
    return nsl.verify_if_exists_on_server(table_name)

@st.cache_data(ttl=3600)
def cache_check_if_exists_on_netsuite(table_name):
    return nsl.verify_if_exists_on_netsuite(table_name)

@st.cache_data(ttl=3600)
def sql_link_table_creator(query_path, table_name):
    return nsl.sql_link_table_creator(query_path, table_name,user=st.session_state.user_email)


def preview_mirror_schema_sync(query_path, table_name):
    return nsl.preview_mirror_schema_sync(query_path, table_name)

@st.cache_data(ttl=3600)
def apply_mirror_schema_sync(query_path, table_name, drop_removed_columns=False):
    return nsl.sync_mirror_schema(query_path, table_name, drop_removed_columns=drop_removed_columns)

@notificable("scravalink_data_merge")
def merge_netsuite_data_to_mirror(query_path, table_name, verify_on_server, has_pk, deletions_allowed=False, overlay=True):
    try:
        with LoadingSpinner("Sincronizando datos del mirror...", overlay=overlay):
            try:
                netsuite_data = cache_get_netsuite_data(tqc.LoadQueryFromFile(query_path))
            except Exception as e:
                st.error(f"Error al obtener datos de Netsuite: {e}")
                return False

            try:
                cache_insert_data_on_staging_table(netsuite_data, table_name)
            except Exception as e:
                st.error(f"Error al insertar datos en la tabla staging: {e}")
                return False

            if has_pk and verify_on_server:
                pk_columns = nsl.get_pk_columns_from_table(table_name)
                st.success(f"La tabla tiene PK: {', '.join(pk_columns)}")
            elif not verify_on_server:
                st.warning("Esta consulta no tiene link Mirror")
                return False
            else:
                st.warning("La tabla no tiene PK, no se puede hacer merge de datos.")
                return False

            table_pk = nsl.get_pk_columns_from_table(table_name)
            nsl.upsert_from_staging_to_main(table_name=table_name, pk_columns=table_pk, user=st.session_state.user_email, operation="Main Data Merge from Mirror", allow_deletions=deletions_allowed)
            st.success("Datos mergeados correctamente")
            return True
    except Exception as e:
        st.error(f"Falla en el Merge de datos al mirror: {e}")
        return False

def _sanitize_sql_table_name(name):
    """
    Converts a file stem into a valid SQL Server table name.
    Replaces spaces and hyphens with underscores and removes characters
    that are not alphanumeric or underscores.
    """
    sanitized = re.sub(r'[\s\-]+', '_', name)
    sanitized = re.sub(r'[^\w]', '', sanitized)
    return sanitized


def _coerce_table_name_for_sql_param(value, context_label="tabla"):
    """
    Normalize values that should represent a single SQL table name.
    Prevents passing list/dict/Series/DataFrame objects to pyodbc params,
    which can trigger TVP-related driver errors.
    """
    if value is None:
        raise ValueError(f"{context_label}: valor vacío (None)")

    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{context_label}: texto vacío")
        return normalized

    if isinstance(value, (pd.Series, pd.DataFrame, dict)):
        raise ValueError(
            f"{context_label}: tipo inválido '{type(value).__name__}'. "
            "Se esperaba texto con nombre de tabla."
        )

    if isinstance(value, (list, tuple, set)):
        candidates = [item for item in value if str(item).strip()]
        if len(candidates) == 1:
            return str(candidates[0]).strip()
        raise ValueError(
            f"{context_label}: se recibió una secuencia con {len(candidates)} elementos. "
            "Se esperaba un único nombre de tabla."
        )

    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{context_label}: no se pudo normalizar el nombre de tabla")
    return normalized


def check_table_existence(server_table_name, netsuite_table_name):
    exists_on_server = cache_check_if_exists_on_server(server_table_name)
    exists_on_netsuite = cache_check_if_exists_on_netsuite(netsuite_table_name)
    has_pk = nsl.verify_sql_table_has_pk(server_table_name) if exists_on_server else False
    return exists_on_server, exists_on_netsuite, has_pk


def _extract_mirror_column_name(column_expression):
    """
    Converts a query expression into the physical SQL mirror column name.
    Example: AGGREGATEITEMLOCATION.ITEM -> ITEM
    """
    expression = str(column_expression or "").strip()
    if not expression:
        return ""

    expression = re.sub(r"\s+AS\s+.+$", "", expression, flags=re.IGNORECASE).strip()
    candidate = expression.split(".")[-1].strip()
    candidate = candidate.strip("[]`\"")
    return candidate


def _build_pk_option_map(query_columns):
    """
    Builds a UI map label -> real SQL column name for PK definition.
    """
    option_map = {}

    for index, col in enumerate(query_columns):
        raw_column = str(col.get("column") or "").strip()
        alias = str(col.get("alias") or "").strip()
        mirror_column_name = alias or _extract_mirror_column_name(raw_column)

        if not mirror_column_name:
            continue

        label = mirror_column_name
        if raw_column and raw_column.upper() != mirror_column_name.upper():
            label = f"{mirror_column_name} ({raw_column})"

        unique_label = label
        suffix = 2
        while unique_label in option_map and option_map[unique_label] != mirror_column_name:
            unique_label = f"{label} [{suffix}]"
            suffix += 1

        option_map[unique_label] = mirror_column_name

    return option_map


def _collect_columns_from_widget_state(columns, key_prefix=""):
    collected_columns = []
    for index, column in enumerate(columns):
        collected_columns.append({
            "column": st.session_state.get(f"{key_prefix}col_name_{index}", column.get("column", "")),
            "alias": st.session_state.get(f"{key_prefix}alias_name_{index}", column.get("alias", "")),
        })
    return collected_columns


def _collect_joins_from_widget_state(joins, key_prefix=""):
    collected_joins = []
    for index, join in enumerate(joins):
        collected_joins.append({
            "table": st.session_state.get(f"{key_prefix}join_table_{index}", join.get("table", "")),
            "condition": st.session_state.get(f"{key_prefix}join_condition_{index}", join.get("condition", "")),
        })
    return collected_joins


def _collect_filters_from_widget_state(filters, key_prefix=""):
    collected_filters = []
    for index, filter_value in enumerate(filters):
        collected_filters.append(st.session_state.get(f"{key_prefix}filter_condition_{index}", filter_value))
    return collected_filters


def _split_filters_for_ui(filters):
    where_lines = []
    group_by_lines = []
    having_lines = []
    order_by_lines = []
    other_tail_lines = []
    current_bucket = None
    tail_start_pattern = re.compile(r"^(GROUP\s+BY|HAVING|ORDER\s+BY|LIMIT|OFFSET|FETCH\b|QUALIFY|WINDOW)\b", flags=re.IGNORECASE)

    for filter_line in filters or []:
        text = str(filter_line or "").strip()
        if not text:
            continue

        marker_match = _CLAUSE_MARKER_LINE_RE.match(text)
        if marker_match:
            marker_token = marker_match.group(0).strip()
            routed_type = _CLAUSE_MARKER_TYPES_BY_TOKEN.get(marker_token.lower())
            remainder = text[marker_match.end():].strip()
            if routed_type == "group_by":
                current_bucket = "group_by"
                group_by_lines.append(remainder)
                continue
            if routed_type == "having":
                current_bucket = "having"
                having_lines.append(remainder)
                continue
            if routed_type == "order_by":
                current_bucket = "order_by"
                order_by_lines.append(remainder)
                continue
            if routed_type == "other_tail":
                current_bucket = "other_tail"
                other_tail_lines.append(remainder)
                continue
            current_bucket = None
            text = remainder

        if re.match(r"^GROUP\s+BY\b", text, flags=re.IGNORECASE):
            current_bucket = "group_by"
            group_by_lines.append(text)
            continue
        if re.match(r"^HAVING\b", text, flags=re.IGNORECASE):
            current_bucket = "having"
            having_lines.append(text)
            continue
        if re.match(r"^ORDER\s+BY\b", text, flags=re.IGNORECASE):
            current_bucket = "order_by"
            order_by_lines.append(text)
            continue
        if tail_start_pattern.match(text):
            current_bucket = "other_tail"
            other_tail_lines.append(text)
            continue

        if current_bucket == "group_by":
            group_by_lines.append(text)
            continue
        if current_bucket == "having":
            having_lines.append(text)
            continue
        if current_bucket == "order_by":
            order_by_lines.append(text)
            continue
        if current_bucket == "other_tail":
            other_tail_lines.append(text)
            continue

        text = re.sub(r"^WHERE\b\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^AND\b\s*", "", text, flags=re.IGNORECASE)
        text = text.strip()
        if text:
            where_lines.append(text)

    return {
        "where": where_lines,
        "group_by": group_by_lines,
        "having": having_lines,
        "order_by": order_by_lines,
        "other_tail": other_tail_lines,
    }


def _ensure_clause_prefix(lines, prefix):
    normalized = []
    for raw_line in lines:
        line = str(raw_line or "").strip()
        if not line:
            continue
        if not re.match(rf"^{prefix}\\b", line, flags=re.IGNORECASE):
            line = f"{prefix} {line}"
        normalized.append(line)
    return normalized


def _parse_clause_text_block(raw_text):
    return [line.strip() for line in str(raw_text or "").splitlines() if line.strip()]

def _flatten_query_clauses(query_clauses):
    return (
        list(query_clauses.get("where", []))
        + list(query_clauses.get("group_by", []))
        + list(query_clauses.get("having", []))
        + list(query_clauses.get("order_by", []))
        + list(query_clauses.get("other_tail", []))
    )


def _build_new_query_editor_signature(
    main_table,
    main_table_alias,
    engine,
    columns,
    joins,
    query_clauses,
    query_name="",
    query_category="",
):
    """
    Builds a stable fingerprint of the new-query editor state.
    Used to invalidate stale previews when the query definition changes.
    """
    payload = {
        "query_name": str(query_name or "").strip(),
        "query_category": str(query_category or "").strip(),
        "main_table": str(main_table or "").strip(),
        "main_table_alias": str(main_table_alias or "").strip(),
        "engine": str(engine or "").strip(),
        "columns": columns or [],
        "joins": joins or [],
        "query_clauses": query_clauses or {},
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=True, default=str)


def _get_preview_data_with_refresh(preview_query_text, engine, force_refresh=False):
    """
    Retrieves preview data while preventing sticky empty cached responses.
    """
    if engine == "Netsuite":
        data = nsl.get_netsuite_data(preview_query_text) if force_refresh else cache_get_netsuite_data(preview_query_text)
        if isinstance(data, pd.DataFrame) and data.empty and not force_refresh:
            # Retry uncached once in case a previous transient error left an empty cached frame.
            data = nsl.get_netsuite_data(preview_query_text)
        return data

    return nsl.get_sql_server_data(preview_query_text)


_CLAUSE_TYPE_OPTIONS = ["where", "group_by", "having", "order_by", "other_tail"]
_CLAUSE_TYPE_LABELS = {
    "where": "Where",
    "group_by": "Group By",
    "having": "Having",
    "order_by": "Order By",
    "other_tail": "Otra",
}
_CLAUSE_MARKER_TYPES_BY_TOKEN = {
    "/*filter*/": "where",
    "/*filter_group_by*/": "group_by",
    "/*filter_having*/": "having",
    "/*filter_order_by*/": "order_by",
    "/*filter_other_tail*/": "other_tail",
}
_CLAUSE_MARKER_LINE_RE = re.compile(r"^/\*\s*filter(?:_group_by|_having|_order_by|_other_tail)?\s*\*/\s*", flags=re.IGNORECASE)


def _strip_clause_prefix(text, clause_type):
    raw_text = str(text or "").strip()
    marker_match = _CLAUSE_MARKER_LINE_RE.match(raw_text)
    if marker_match:
        raw_text = raw_text[marker_match.end():].strip()
    if clause_type == "where":
        raw_text = re.sub(r"^WHERE\b\s*", "", raw_text, flags=re.IGNORECASE)
        raw_text = re.sub(r"^AND\b\s*", "", raw_text, flags=re.IGNORECASE)
        return raw_text.strip()
    if clause_type == "group_by":
        return re.sub(r"^GROUP\s+BY\b\s*", "", raw_text, flags=re.IGNORECASE).strip()
    if clause_type == "having":
        return re.sub(r"^HAVING\b\s*", "", raw_text, flags=re.IGNORECASE).strip()
    if clause_type == "order_by":
        return re.sub(r"^ORDER\s+BY\b\s*", "", raw_text, flags=re.IGNORECASE).strip()
    return raw_text


def _build_clause_rows_from_query_clauses(query_clauses):
    rows = []
    for clause_type in _CLAUSE_TYPE_OPTIONS:
        for clause_text in query_clauses.get(clause_type, []):
            rows.append({
                "type": clause_type,
                "value": _strip_clause_prefix(clause_text, clause_type),
            })
    if not rows:
        rows.append({"type": "where", "value": ""})
    return rows


def _collect_clause_rows_from_widget_state(clause_rows, key_prefix):
    collected_rows = []
    for index, clause_row in enumerate(clause_rows):
        selected_type = st.session_state.get(f"{key_prefix}clause_type_{index}", clause_row.get("type", "where"))
        if selected_type not in _CLAUSE_TYPE_OPTIONS:
            selected_type = "where"
        clause_value = st.session_state.get(f"{key_prefix}clause_text_{index}", clause_row.get("value", ""))
        collected_rows.append({"type": selected_type, "value": clause_value})
    return collected_rows


def _sync_clause_rows_widget_state(clause_rows, key_prefix):
    for index, clause_row in enumerate(clause_rows):
        clause_type = clause_row.get("type", "where")
        if clause_type not in _CLAUSE_TYPE_OPTIONS:
            clause_type = "where"
        st.session_state[f"{key_prefix}clause_type_{index}"] = clause_type
        st.session_state[f"{key_prefix}clause_text_{index}"] = clause_row.get("value", "")


def _clear_clause_rows_widget_state(key_prefix):
    widget_prefixes = (f"{key_prefix}clause_type_", f"{key_prefix}clause_text_")
    keys_to_remove = [
        session_key
        for session_key in list(st.session_state.keys())
        if session_key.startswith(widget_prefixes)
    ]
    for session_key in keys_to_remove:
        st.session_state.pop(session_key, None)


def _build_query_clauses_from_rows(clause_rows):
    clauses = {"where": [], "group_by": [], "having": [], "order_by": [], "other_tail": []}

    for clause_row in clause_rows:
        clause_type = clause_row.get("type", "where")
        if clause_type not in clauses:
            clause_type = "where"

        clause_value = _strip_clause_prefix(clause_row.get("value", ""), clause_type)
        if not clause_value:
            continue

        if clause_type == "group_by":
            clauses[clause_type].append(f"GROUP BY {clause_value}")
        elif clause_type == "having":
            clauses[clause_type].append(f"HAVING {clause_value}")
        elif clause_type == "order_by":
            clauses[clause_type].append(f"ORDER BY {clause_value}")
        else:
            clauses[clause_type].append(clause_value)

    return clauses


def _sync_query_editor_widget_state(columns, joins, filters, key_prefix=""):
    for index, column in enumerate(columns):
        st.session_state[f"{key_prefix}col_name_{index}"] = column.get("column", "")
        st.session_state[f"{key_prefix}alias_name_{index}"] = column.get("alias", "")

    for index, join in enumerate(joins):
        st.session_state[f"{key_prefix}join_table_{index}"] = join.get("table", "")
        st.session_state[f"{key_prefix}join_condition_{index}"] = join.get("condition", "")

    for index, filter_value in enumerate(filters):
        st.session_state[f"{key_prefix}filter_condition_{index}"] = filter_value


def _ensure_query_editor_widget_state(columns, joins, filters, key_prefix=""):
    for index, column in enumerate(columns):
        st.session_state.setdefault(f"{key_prefix}col_name_{index}", column.get("column", ""))
        st.session_state.setdefault(f"{key_prefix}alias_name_{index}", column.get("alias", ""))

    for index, join in enumerate(joins):
        st.session_state.setdefault(f"{key_prefix}join_table_{index}", join.get("table", ""))
        st.session_state.setdefault(f"{key_prefix}join_condition_{index}", join.get("condition", ""))

    for index, filter_value in enumerate(filters):
        st.session_state.setdefault(f"{key_prefix}filter_condition_{index}", filter_value)


TAB2_COLUMNS_EXPANDER_KEY = "tab2_columns_expander"
TAB2_JOINS_EXPANDER_KEY = "tab2_joins_expander"
TAB2_CLAUSES_EXPANDER_KEY = "tab2_clauses_expander"


def _keep_open_flag_key(expander_key):
    return f"_{expander_key}_keep_open"


def _request_editor_expander_open(expander_key):
    """Pide que el expander quede abierto en el próximo rerun.

    El estado de un widget no se puede escribir después de crearlo en la misma
    ejecución, así que se deja una marca y ``_editor_expander`` la aplica antes
    de dibujarlo.
    """
    st.session_state[_keep_open_flag_key(expander_key)] = True


def _editor_expander(label, expander_key):
    """Expander del editor que conserva su estado abierto entre reruns.

    Agregar o eliminar filas (columnas, joins, cláusulas) llama a ``st.rerun()``.
    Un ``st.expander`` sin estado se vuelve a dibujar cerrado y el usuario debe
    desplegarlo otra vez. Con ``key`` + ``on_change="rerun"`` Streamlit guarda
    si está abierto en ``st.session_state[expander_key]`` y lo respeta.
    """
    if st.session_state.pop(_keep_open_flag_key(expander_key), False):
        st.session_state[expander_key] = True
    return st.expander(label, key=expander_key, on_change="rerun")


def _clear_query_editor_widget_state(key_prefix=""):
    widget_prefixes = (
        f"{key_prefix}col_name_",
        f"{key_prefix}alias_name_",
        f"{key_prefix}join_table_",
        f"{key_prefix}join_condition_",
        f"{key_prefix}filter_condition_",
    )
    keys_to_remove = [
        session_key
        for session_key in list(st.session_state.keys())
        if session_key.startswith(widget_prefixes)
    ]

    for session_key in keys_to_remove:
        st.session_state.pop(session_key, None)


def _parse_schedule_config(raw_config):
    if isinstance(raw_config, dict):
        return raw_config
    if raw_config is None:
        return None

    config_text = str(raw_config).strip()
    if config_text.lower() in {"", "null", "none", "nan", "nat"}:
        return None

    try:
        parsed = json.loads(config_text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    try:
        parsed = ast.literal_eval(config_text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    return None


def _safe_int(value, default=1):
    try:
        return int(value)
    except Exception:
        return default


def _prefill_boundary_state(prefix, boundary_config):
    use_boundary_key = "schedule_use_start" if prefix == "start" else "schedule_use_end"
    st.session_state[use_boundary_key] = isinstance(boundary_config, dict)

    if not isinstance(boundary_config, dict):
        return

    mode = str(boundary_config.get("mode") or "absolute").strip().lower()
    if mode not in {"absolute", "relative"}:
        mode = "absolute"
    st.session_state[f"schedule_{prefix}_mode"] = mode

    if mode == "absolute":
        raw_value = boundary_config.get("value")
        parsed_value = pd.to_datetime(raw_value, errors="coerce")
        if pd.notna(parsed_value):
            st.session_state[f"schedule_{prefix}_date"] = parsed_value.date()
            st.session_state[f"schedule_{prefix}_time"] = parsed_value.to_pydatetime().time().replace(microsecond=0)

        raw_text = str(raw_value or "")
        st.session_state[f"schedule_{prefix}_time_enabled"] = ":" in raw_text
        return

    amount = _safe_int(boundary_config.get("amount"), default=1)
    unit = str(boundary_config.get("unit") or "days").strip().lower()
    if unit not in {"days", "weeks", "months", "hours"}:
        unit = "days"

    if amount == 1 and unit == "days":
        preset = "Ayer"
    elif amount == 1 and unit == "weeks":
        preset = "Semana pasada"
    elif amount == 1 and unit == "months":
        preset = "Mes pasado"
    elif unit == "days":
        preset = "Días atrás"
    elif unit == "hours":
        preset = "Horas atrás"
    else:
        preset = "Personalizado"

    st.session_state[f"schedule_{prefix}_relative_preset"] = preset

    if preset == "Días atrás":
        st.session_state[f"schedule_{prefix}_relative_days_amount"] = amount
    elif preset == "Horas atrás":
        st.session_state[f"schedule_{prefix}_relative_hours_amount"] = amount
    elif preset == "Personalizado":
        st.session_state[f"schedule_{prefix}_relative_amount"] = amount
        st.session_state[f"schedule_{prefix}_relative_unit"] = unit


def _prefill_frequency_state(config):
    frequency_config = config.get("frecuencia") if isinstance(config, dict) else None
    if not isinstance(frequency_config, dict):
        return

    frequency_type = str(frequency_config.get("type") or "").strip().lower()
    if frequency_type not in {"cron", "interval", "datetime"}:
        return

    st.session_state["schedule_frequency_mode"] = frequency_type
    args_by_type = frequency_config.get("args") if isinstance(frequency_config.get("args"), dict) else {}
    payload = args_by_type.get(frequency_type)
    if not isinstance(payload, dict):
        payload = {}

    if frequency_type == "cron":
        hour = _safe_int(payload.get("hour"), default=18)
        minute = _safe_int(payload.get("minute"), default=0)
        st.session_state["schedule_cron_hour"] = max(0, min(23, hour))
        st.session_state["schedule_cron_minute"] = max(0, min(59, minute))

        month = payload.get("month")
        day = payload.get("day")
        day_of_week = payload.get("day_of_week")

        has_month = month is not None and str(month).strip() != ""
        has_day = day is not None and str(day).strip() != ""
        has_day_of_week = day_of_week is not None and str(day_of_week).strip() != ""

        if not has_month and not has_day and not has_day_of_week:
            template = "Todos los días a una hora"
        elif not has_month and has_day and not has_day_of_week and str(day).strip().isdigit():
            template = "Día específico del mes"
            st.session_state["schedule_cron_day"] = max(1, min(31, _safe_int(day, default=1)))
        elif not has_month and not has_day and str(day_of_week).strip().lower() == "sun":
            template = "Todos los domingos"
        elif not has_month and not has_day and str(day_of_week).strip().lower() == "mon-fri":
            template = "Lunes a viernes"
        else:
            template = "Personalizado"
            st.session_state["schedule_cron_month"] = "" if month is None else str(month)
            st.session_state["schedule_cron_day_custom"] = "" if day is None else str(day)
            st.session_state["schedule_cron_dow"] = "" if day_of_week is None else str(day_of_week)

        st.session_state["schedule_cron_template"] = template
        return

    if frequency_type == "interval":
        if "minutes" in payload:
            interval_unit = "minutes"
            interval_every = _safe_int(payload.get("minutes"), default=30)
        elif "hours" in payload:
            interval_unit = "hours"
            interval_every = _safe_int(payload.get("hours"), default=1)
        elif "days" in payload:
            interval_unit = "days"
            interval_every = _safe_int(payload.get("days"), default=1)
        else:
            interval_unit = "minutes"
            interval_every = 30

        st.session_state["schedule_interval_unit"] = interval_unit
        st.session_state["schedule_interval_every"] = max(1, interval_every)
        return

    run_date = pd.to_datetime(payload.get("run_date"), errors="coerce")
    if pd.notna(run_date):
        st.session_state["schedule_datetime_date"] = run_date.date()
        st.session_state["schedule_datetime_time"] = run_date.to_pydatetime().time().replace(microsecond=0)


def _prefill_schedule_widget_state(config, datetime_columns):
    if not isinstance(config, dict):
        return False

    period_column = str(config.get("columna_periodo") or "").strip()
    has_valid_period_column = period_column in datetime_columns
    st.session_state["schedule_use_period_filter"] = has_valid_period_column
    if has_valid_period_column:
        st.session_state["schedule_period_column_select"] = period_column

    cleanup_settings = config.get("cleanup_unmatched")
    if isinstance(cleanup_settings, dict):
        cleanup_enabled = bool(cleanup_settings.get("enabled", False))
        st.session_state["schedule_enable_cleanup"] = cleanup_enabled
        st.session_state["enable_cleanup"] = cleanup_enabled
        if cleanup_enabled:
            cleanup_date_column = cleanup_settings.get("date_column")
            if cleanup_date_column is not None:
                st.session_state["period_column"] = str(cleanup_date_column)
    else:
        st.session_state["schedule_enable_cleanup"] = False
        st.session_state["enable_cleanup"] = False

    _prefill_boundary_state("start", config.get("fecha_base"))
    _prefill_boundary_state("end", config.get("fecha_tope"))
    _prefill_frequency_state(config)
    return True


def _reset_schedule_widget_state(datetime_columns):
    schedule_keys_to_clear = [
        "schedule_use_period_filter",
        "schedule_period_column_select",
        "schedule_use_start",
        "schedule_use_end",
        "schedule_enable_cleanup",
        "schedule_start_mode",
        "schedule_start_date",
        "schedule_start_time_enabled",
        "schedule_start_time",
        "schedule_start_relative_preset",
        "schedule_start_relative_days_amount",
        "schedule_start_relative_hours_amount",
        "schedule_start_relative_amount",
        "schedule_start_relative_unit",
        "schedule_end_mode",
        "schedule_end_date",
        "schedule_end_time_enabled",
        "schedule_end_time",
        "schedule_end_relative_preset",
        "schedule_end_relative_days_amount",
        "schedule_end_relative_hours_amount",
        "schedule_end_relative_amount",
        "schedule_end_relative_unit",
        "schedule_frequency_mode",
        "schedule_cron_template",
        "schedule_cron_hour",
        "schedule_cron_minute",
        "schedule_cron_day",
        "schedule_cron_month",
        "schedule_cron_day_custom",
        "schedule_cron_dow",
        "schedule_interval_every",
        "schedule_interval_unit",
        "schedule_datetime_date",
        "schedule_datetime_time",
    ]

    for state_key in schedule_keys_to_clear:
        st.session_state.pop(state_key, None)

    st.session_state["schedule_use_period_filter"] = bool(datetime_columns)
    st.session_state["schedule_enable_cleanup"] = False
    st.session_state["enable_cleanup"] = False


def render_query_options(selected_query, query_componets, verify_on_server, verify_on_netsuite, has_pk):
    mirror_table_name = _sanitize_sql_table_name(Path(selected_query['name']).stem)
    create_col, schema_col, data_merge_col = st.columns(3)
    with create_col:
        create_table = st.button("Crear Mirror", disabled=not (verify_on_netsuite and not verify_on_server))
        if create_table:
            try:
                with LoadingSpinner("Creando mirror en el servidor...", overlay=True):
                    result_message = sql_link_table_creator(Path(selected_query['path']), mirror_table_name)
                st.success(result_message)
                st.write("Refrescando lista de tablas...")
                cache_check_if_exists_on_server.clear()
                cache_check_if_exists_on_netsuite.clear()
                with LoadingSpinner("Recargando componentes...", overlay=True):
                    st.session_state.correspondence_data = nsl.get_correspondence_table_data()
                time.sleep(2)
                st.rerun()
            except Exception as e:
                st.error(f"Error al crear mirror: {e}")

    with schema_col:
        table_name = mirror_table_name
        schema_preview_key = f"schema_preview_{table_name}"
        drop_removed_key = f"drop_removed_columns_{table_name}"
        review_schema = st.button("Revisar esquema", disabled=not verify_on_server, key=f"review_schema_{table_name}")

        if review_schema:
            with LoadingSpinner("Revisando esquema del mirror...", overlay=True):
                try:
                    st.session_state[schema_preview_key] = preview_mirror_schema_sync(Path(selected_query['path']), table_name)
                except Exception as e:
                    st.session_state[schema_preview_key] = {"status": "error", "message": f"Error al revisar esquema: {e}"}

        schema_preview = st.session_state.get(schema_preview_key)
        if schema_preview:
            if schema_preview.get("status") != "ok":
                st.error(schema_preview.get("message", "No se pudo revisar el esquema del mirror."))
            else:
                add_columns = schema_preview.get("add_columns", [])
                removable_columns = schema_preview.get("removable_columns", [])
                blocked_pk_columns = schema_preview.get("blocked_pk_columns", [])
                type_mismatches = schema_preview.get("type_mismatches", [])

                if add_columns:
                    st.info("Columnas a agregar: " + ", ".join(col["column_name"] for col in add_columns))
                if removable_columns:
                    st.warning("Columnas no PK que ya no están en la query: " + ", ".join(removable_columns))
                if blocked_pk_columns:
                    st.error("No se puede sincronizar porque la query ya no incluye columnas PK: " + ", ".join(blocked_pk_columns))
                if type_mismatches:
                    st.caption(
                        "Tipos detectados con diferencia: "
                        + "; ".join(
                            f"{item['column_name']} (SQL: {item['server_type']} / Query: {item['query_type']})"
                            for item in type_mismatches
                        )
                    )

                if not schema_preview.get("has_changes") and not type_mismatches:
                    st.success("El Schema del mirror ya está sincronizado con la query.")
                else:
                    st.warning("Hay cambios pendientes para sincronizar el esquema del mirror.")
                    allow_drop_removed = st.checkbox(
                        "Iniciar modificación de esquema",
                        key=drop_removed_key,
                        disabled=bool(blocked_pk_columns),
                    )
                    has_schema_changes_to_apply = bool(
                        add_columns
                        or type_mismatches
                        or (allow_drop_removed and removable_columns)
                    )
                    
                    apply_schema = st.button(
                        "Aplicar sincronizacion",
                        key=f"apply_schema_{table_name}",
                        disabled=bool(blocked_pk_columns) or not has_schema_changes_to_apply,
                    )
                    allow_deletions_chk=st.checkbox(
                        "Eliminar registros en el mirror que ya no existen en Netsuite",
                        key=f"allow_deletions_{table_name}",
                    )
                    apply_schema_reload = st.button(
                        "Sincronizar y recargar datos",
                        key=f"apply_schema_reload_{table_name}",
                        disabled=(
                            bool(blocked_pk_columns)
                            or not has_pk
                            or not has_schema_changes_to_apply
                        ),
                    )

                    if not has_pk:
                        st.caption("La recarga automatica requiere una PK definida en el mirror.")

                    apply_schema_confirm = ConfirmDialog(
                        "Aplicar sincronización",
                        (
                            "Se aplicarán los cambios de esquema al mirror. "
                            + (
                                "También se eliminarán las columnas que ya no están en la query. "
                                if allow_drop_removed and removable_columns
                                else ""
                            )
                            + "Esta acción modifica la estructura de la tabla."
                        ),
                        key=f"confirm_apply_schema_{table_name}",
                        yes_text="Sí, aplicar",
                        no_text="Cancelar",
                    )
                    apply_schema_reload_confirm = ConfirmDialog(
                        "Sincronizar y recargar datos",
                        (
                            "Se aplicarán los cambios de esquema y se recargarán los datos del mirror. "
                            + (
                                "También se eliminarán los registros que ya no existan en Netsuite. "
                                if allow_deletions_chk
                                else ""
                            )
                            + "Esta acción no se puede deshacer."
                        ),
                        key=f"confirm_apply_schema_reload_{table_name}",
                        yes_text="Sí, sincronizar",
                        no_text="Cancelar",
                    )

                    if apply_schema:
                        apply_schema_confirm.open()

                    if apply_schema_reload:
                        apply_schema_reload_confirm.open()

                    if apply_schema_confirm.show():
                        try:
                            with LoadingSpinner("Sincronizando esquema del mirror...", overlay=True):
                                result = apply_mirror_schema_sync(
                                    Path(selected_query['path']),
                                    table_name,
                                    drop_removed_columns=allow_drop_removed,
                                )
                                if result.get("status") != "ok":
                                    st.error(result.get("message", "No se pudo sincronizar el esquema."))
                                else:
                                    added_columns = result.get("added_columns", [])
                                    removed_columns = result.get("removed_columns", [])
                                    altered_columns = result.get("altered_columns", [])
                                    execution_seconds = result.get("execution_seconds")
                                    result_parts = []
                                    if added_columns:
                                        result_parts.append(f"agregadas: {', '.join(added_columns)}")
                                    if removed_columns:
                                        result_parts.append(f"eliminadas: {', '.join(removed_columns)}")
                                    if altered_columns:
                                        result_parts.append(f"tipo ajustado: {', '.join(altered_columns)}")
                                    if execution_seconds is not None:
                                        result_parts.append(f"tiempo: {execution_seconds}s")
                                    if not result_parts:
                                        result_parts.append("sin cambios estructurales")
                                    st.success("Sincronizacion completada: " + " | ".join(result_parts))
                                    cache_check_if_exists_on_server.clear()
                                    st.session_state.pop(schema_preview_key, None)
                                    st.session_state.refresh_mirror_verification = True
                                    time.sleep(2)
                                    st.rerun()
                        except Exception as e:
                            st.error(f"Error al sincronizar esquema: {e}")

                    if apply_schema_reload_confirm.show():
                        try:
                            with LoadingSpinner("Sincronizando esquema y recargando datos...", overlay=True):
                                result = apply_mirror_schema_sync(
                                    Path(selected_query['path']),
                                    table_name,
                                    drop_removed_columns=allow_drop_removed,
                                )
                                if result.get("status") != "ok":
                                    st.error(result.get("message", "No se pudo sincronizar el esquema."))
                                else:
                                    added_columns = result.get("added_columns", [])
                                    removed_columns = result.get("removed_columns", [])
                                    altered_columns = result.get("altered_columns", [])
                                    execution_seconds = result.get("execution_seconds")
                                    result_parts = []
                                    if added_columns:
                                        result_parts.append(f"agregadas: {', '.join(added_columns)}")
                                    if removed_columns:
                                        result_parts.append(f"eliminadas: {', '.join(removed_columns)}")
                                    if altered_columns:
                                        result_parts.append(f"tipo ajustado: {', '.join(altered_columns)}")
                                    if execution_seconds is not None:
                                        result_parts.append(f"tiempo: {execution_seconds}s")
                                    if not result_parts:
                                        result_parts.append("sin cambios estructurales")
                                    st.success("Sincronizacion completada: " + " | ".join(result_parts))

                                    merge_completed = merge_netsuite_data_to_mirror(
                                        selected_query['path'],
                                        table_name,
                                        verify_on_server=True,
                                        has_pk=has_pk,
                                        deletions_allowed=allow_deletions_chk,
                                        overlay=False,
                                    )
                                    if merge_completed:
                                        cache_check_if_exists_on_server.clear()
                                        st.session_state.pop(schema_preview_key, None)
                                        st.session_state.refresh_mirror_verification = True
                                        time.sleep(2)
                                        st.rerun()
                        except Exception as e:
                            st.error(f"Error al sincronizar esquema y recargar datos: {e}")

    with data_merge_col:
        table_name = mirror_table_name
        pk_selector_open_key = f"pk_selector_open_{table_name}"
        pk_selectbox_key = f"pk_selectbox_{table_name}"
        preview_key = f"show_preview_{table_name}"
        preview_data_key = f"preview_data_{table_name}"

        if verify_on_server and not has_pk:
            st.warning("La tabla no tiene PK, se recomienda agregar una para un mejor rendimiento en el merge de datos")
            # Use the mirror table's real columns on the server (not the query file) so the
            # selector works even if the query definition is incomplete or has unsaved changes.
            mirror_column_names = nsl.get_table_column_names(table_name)
            pk_option_map = {name: name for name in mirror_column_names}
            columns_for_pk_selection = list(pk_option_map.keys())
            pk_save_state_key = f"pk_save_in_progress_{table_name}"
            pk_save_in_progress = bool(st.session_state.get(pk_save_state_key, False))
            pk_selectbox_reset_key = f"pk_selectbox_reset_{table_name}"

            # Reset must happen BEFORE the widget below is instantiated in this run.
            if st.session_state.pop(pk_selectbox_reset_key, False):
                st.session_state[pk_selectbox_key] = []
                st.session_state[pk_selector_open_key] = False

            if st.button("Seleccionar columnas para PK", key=f"open_pk_selector_{table_name}"):
                st.session_state[pk_selector_open_key] = not st.session_state.get(pk_selector_open_key, False)

            if not columns_for_pk_selection:
                st.caption("No hay columnas disponibles para definir la PK.")

            if st.session_state.get(pk_selector_open_key, False) and columns_for_pk_selection:
                selected_pk_labels = st.multiselect(
                    "Selecciona las columnas para PK (puedes elegir varias para PK compuesta)",
                    options=columns_for_pk_selection,
                    key=pk_selectbox_key,
                )
                if selected_pk_labels:
                    resolved_pk_columns = [pk_option_map[label] for label in selected_pk_labels]
                    st.info(f"PK compuesta seleccionada: {', '.join(resolved_pk_columns)}")

                if st.button(
                    "Guardar PK",
                    key=f"save_pk_{table_name}",
                    disabled=(not selected_pk_labels) or pk_save_in_progress,
                ):
                    st.session_state[pk_save_state_key] = True
                    resolved_pk_columns = [pk_option_map[label] for label in selected_pk_labels]
                    try:
                        with LoadingSpinner("Definiendo PK en mirror y staging...", overlay=True):
                            result = nsl.define_pk_column(table_name, resolved_pk_columns)
                        if str(result).strip().lower().startswith("error"):
                            st.error(result)
                        else:
                            st.success(f"PK definida correctamente: {', '.join(resolved_pk_columns)}")
                            if "warning" in str(result).strip().lower():
                                st.warning(result)
                            st.session_state[pk_selectbox_reset_key] = True
                            st.session_state.refresh_mirror_verification = True
                            st.session_state[pk_save_state_key] = False
                            st.rerun()
                    except Exception as e:
                        st.error(f"Error al definir la PK: {e}")
                    finally:
                        st.session_state[pk_save_state_key] = False

        merge_data = st.button("Ver preview (Top 10)", disabled=not (verify_on_server and has_pk), key=f"preview_{table_name}")
        if merge_data:
            try:
                with LoadingSpinner("Obteniendo datos de Netsuite...", overlay=True):
                    preview_data = get_netsuite_data_preview(selected_query['path'])
                    if preview_data is not None:
                        st.session_state[preview_data_key] = preview_data
                        st.session_state[preview_key] = True
                        st.session_state.preview_data = preview_data

            except Exception as e:
                st.error(f"Error al obtener preview: {e}")

def delete_mirror_options(table_name):
    delete_confirm = ConfirmDialog(
        "Eliminar Mirror",
        (
            f"Se eliminará el mirror '{table_name}' y su tabla staging asociada. "
            "Esta acción no se puede deshacer."
        ),
        key=f"delete_mirror_{table_name}",
        yes_text="Sí, eliminar",
        no_text="Cancelar",
        trigger_label="Eliminar Mirror",
    )

    if delete_confirm.show():
        try:
            with LoadingSpinner(f"Eliminando mirror {table_name}...", overlay=True):
                result = nsl.delete_mirror_and_staging_tables(table_name)
            if str(result).strip().lower().startswith("error"):
                st.error(result)
            else:
                st.success(f"Mirror {table_name} eliminado correctamente.")
                st.session_state.verify_mirror = None
                cache_check_if_exists_on_server.clear()
                cache_check_if_exists_on_netsuite.clear()
                st.session_state.server_verification = None
                time.sleep(2)
                st.rerun()
        except Exception as e:
            st.error(f"Error al eliminar el mirror: {e}")

def render_query_editor(query_file, query_componets=None, engines=None, query_categories=None,verify_on_server=False,mirror_name=None):
    main_table_for_pk = mirror_name
    st.session_state.show_mirror_options = False
    current_pk_columns = nsl.get_pk_columns_from_table(main_table_for_pk)
    if not current_pk_columns:
        st.session_state.edit_fase_pk_columns = []
    else:
        st.session_state.edit_fase_pk_columns = current_pk_columns
    st.header("Editar Query")
    selected_query_path = query_file
    # LoadQueryFromFile expects a file path string, not the full dict from selectbox.
    should_reload_query = (
        'columns' not in st.session_state
        or 'main_table' not in st.session_state
        or 'joins' not in st.session_state
        or 'filters' not in st.session_state
        or selected_query_path['path'] != st.session_state.get('query_file_path', None)
    )

    if query_componets is not None and should_reload_query:
        try:
            st.session_state.columns=query_componets[0]
            st.session_state.main_table=query_componets[1]
            st.session_state.joins=query_componets[2]
            st.session_state.filters=query_componets[3]
            st.session_state.query_engine=query_componets[4]
            st.session_state.main_table_alias=query_componets[5]
            st.session_state.query_file_path=selected_query_path['path']
            loaded_clauses = _split_filters_for_ui(st.session_state.filters)
            st.session_state.tab2_clause_rows = _build_clause_rows_from_query_clauses(loaded_clauses)
            _clear_clause_rows_widget_state("tab2_")
            _sync_clause_rows_widget_state(st.session_state.tab2_clause_rows, "tab2_")
            _clear_query_editor_widget_state()
            _sync_query_editor_widget_state(
                st.session_state.columns,
                st.session_state.joins,
                st.session_state.filters,
            )

            loaded_signature = _build_new_query_editor_signature(
                st.session_state.main_table,
                st.session_state.main_table_alias,
                st.session_state.query_engine,
                st.session_state.columns,
                st.session_state.joins,
                loaded_clauses,
                query_name=Path(st.session_state.query_file_path).name,
                query_category=selected_query_path.get('category', st.session_state.get('query_category', 'User')),
            )
            st.session_state.tab2_saved_signature = loaded_signature
            st.session_state.tab2_saved_signature_query_path = st.session_state.query_file_path
        
        except Exception as e:
            st.error(f"Error al desarmar la consulta revise los datos originales: {e}")
            return

    if "query_engine" not in st.session_state:
        st.session_state.query_engine = "SQLServer"

    current_engine = st.session_state.query_engine if st.session_state.query_engine in engines else "SQLServer"

    col_main_table,col_main_alias ,col_engine, col_query_category = st.columns(4)
    with col_main_table:
        table_name=st.text_input("Nombre de la tabla principal", value=st.session_state.main_table)
    with col_main_alias:
        table_alias=st.text_input("Alias de la tabla principal", value=st.session_state.main_table_alias)
    with col_engine:
        selected_engine = st.selectbox("Motor DB", options=engines, index=engines.index(current_engine), key="tab2_engine")
    with col_query_category:
        st.session_state.query_category=st.selectbox("Categoría de la consulta", options=query_categories, index=query_categories.index(selected_query_path['category']), key="tab2_query_category")

    st.session_state.main_table = table_name
    st.session_state.main_table_alias = table_alias
    st.session_state.query_engine = selected_engine
    st.session_state.query_category = st.session_state.query_category

    if "tab2_clause_rows" not in st.session_state:
        loaded_clauses = _split_filters_for_ui(st.session_state.filters)
        st.session_state.tab2_clause_rows = _build_clause_rows_from_query_clauses(loaded_clauses)
        _clear_clause_rows_widget_state("tab2_")
        _sync_clause_rows_widget_state(st.session_state.tab2_clause_rows, "tab2_")

    st.session_state.tab2_clause_rows = _collect_clause_rows_from_widget_state(st.session_state.tab2_clause_rows, "tab2_")
    tab2_query_clauses = _build_query_clauses_from_rows(st.session_state.tab2_clause_rows)
    st.session_state.filters = _flatten_query_clauses(tab2_query_clauses)

    current_tab2_columns = _collect_columns_from_widget_state(st.session_state.columns)
    current_tab2_joins = _collect_joins_from_widget_state(st.session_state.joins)
    current_tab2_clause_rows = _collect_clause_rows_from_widget_state(st.session_state.tab2_clause_rows, "tab2_")
    current_tab2_query_clauses = _build_query_clauses_from_rows(current_tab2_clause_rows)
    current_tab2_signature = _build_new_query_editor_signature(
        st.session_state.main_table,
        st.session_state.main_table_alias,
        st.session_state.query_engine,
        current_tab2_columns,
        current_tab2_joins,
        current_tab2_query_clauses,
        query_name=Path(st.session_state.query_file_path).name,
        query_category=st.session_state.query_category,
    )

    if (
        st.session_state.get("tab2_saved_signature") is None
        or st.session_state.get("tab2_saved_signature_query_path") != st.session_state.query_file_path
    ):
        st.session_state.tab2_saved_signature = current_tab2_signature
        st.session_state.tab2_saved_signature_query_path = st.session_state.query_file_path

    has_unsaved_changes = current_tab2_signature != st.session_state.get("tab2_saved_signature")
    if has_unsaved_changes:
        st.warning("Cambios sin guardar")
    else:
        st.caption("Sin cambios pendientes")
    
    with _editor_expander("Columnas", TAB2_COLUMNS_EXPANDER_KEY):
        with st.container():
            delete_column_index = None
            for i, column in enumerate(st.session_state.columns):
                col1, col2 = st.columns(2)
                with col1:
                    st.text_area(f"Nombre de la columna {i+1}", key=f"col_name_{i}")
                with col2:
                    st.text_input(f"Alias de la columna {i+1}", key=f"alias_name_{i}")
                    delete_column=st.button(f"Eliminar columna", key=f"tab2_delete_col_{i}")
                    if delete_column:
                        delete_column_index = i
            st.divider()
            col_save_columns, col_add_column = st.columns(2)
            with col_add_column:
                add_column=st.button("Agregar columna", key="tab2_add_column")
            with col_save_columns:
                save_columns=st.button("Guardar columnas", key="tab2_save_columns")
            updated_columns = _collect_columns_from_widget_state(st.session_state.columns)
            if delete_column_index is not None:
                st.session_state.columns = [
                    current_column
                    for index, current_column in enumerate(updated_columns)
                    if index != delete_column_index
                ]
                _clear_query_editor_widget_state()
                _sync_query_editor_widget_state(
                    st.session_state.columns,
                    st.session_state.joins,
                    st.session_state.filters,
                )
                _request_editor_expander_open(TAB2_COLUMNS_EXPANDER_KEY)
                st.rerun()
            if add_column:
                st.session_state.columns = updated_columns + [{"column": "", "alias": ""}]
                _clear_query_editor_widget_state()
                _sync_query_editor_widget_state(
                    st.session_state.columns,
                    st.session_state.joins,
                    st.session_state.filters,
                )
                _request_editor_expander_open(TAB2_COLUMNS_EXPANDER_KEY)
                st.rerun()
            if save_columns:
                st.session_state.tab2_clause_rows = _collect_clause_rows_from_widget_state(st.session_state.tab2_clause_rows, "tab2_")
                tab2_query_clauses = _build_query_clauses_from_rows(st.session_state.tab2_clause_rows)
                st.session_state.filters = _flatten_query_clauses(tab2_query_clauses)
                st.session_state.columns = updated_columns
                save_query(st.session_state.columns, st.session_state.main_table, 
                        st.session_state.main_table_alias,
                        st.session_state.joins, 
                        st.session_state.filters, 
                        querycategory=st.session_state.query_category, 
                        db_engine=st.session_state.query_engine, 
                        file_name=Path(st.session_state.query_file_path).name,
                        user=st.session_state.user_email,
                        query_clauses=tab2_query_clauses)
                cache_get_netsuite_data.clear()
                st.session_state.tab2_saved_signature = current_tab2_signature
                st.session_state.tab2_saved_signature_query_path = st.session_state.query_file_path
                st.success("Columnas guardadas correctamente")
        
    with _editor_expander("Joins", TAB2_JOINS_EXPANDER_KEY):
        with st.container():
            delete_join_index = None
            for i, join in enumerate(st.session_state.joins):
                col1, col2, col3 = st.columns(3)
                with col1:
                    st.text_input(f"Nombre de la tabla del join {i+1}", key=f"join_table_{i}")
                with col2:
                    st.text_input(f"Condición del join {i+1}", key=f"join_condition_{i}")
                with col3:
                    delete_join=st.button(f"Eliminar join", key=f"tab2_delete_join_{i}")
                    if delete_join:
                        delete_join_index = i
            st.divider()
            col_save_joins, col_add_join = st.columns(2)
            with col_add_join:
                add_join=st.button("Agregar join", key="tab2_add_join")
            with col_save_joins:
                save_joins = st.button("Guardar joins", key="tab2_save_joins")
            updated_joins = _collect_joins_from_widget_state(st.session_state.joins)
            if delete_join_index is not None:
                st.session_state.joins = [
                    current_join
                    for index, current_join in enumerate(updated_joins)
                    if index != delete_join_index
                ]
                _clear_query_editor_widget_state()
                _sync_query_editor_widget_state(
                    st.session_state.columns,
                    st.session_state.joins,
                    st.session_state.filters,
                )
                _request_editor_expander_open(TAB2_JOINS_EXPANDER_KEY)
                st.rerun()
            if add_join:
                st.session_state.joins = updated_joins + [{"table": "", "condition": ""}]
                _clear_query_editor_widget_state()
                _sync_query_editor_widget_state(
                    st.session_state.columns,
                    st.session_state.joins,
                    st.session_state.filters,
                )
                _request_editor_expander_open(TAB2_JOINS_EXPANDER_KEY)
                st.rerun()
            if save_joins:
                st.session_state.tab2_clause_rows = _collect_clause_rows_from_widget_state(st.session_state.tab2_clause_rows, "tab2_")
                tab2_query_clauses = _build_query_clauses_from_rows(st.session_state.tab2_clause_rows)
                st.session_state.filters = _flatten_query_clauses(tab2_query_clauses)
                st.session_state.joins = updated_joins
                save_query(st.session_state.columns, 
                        st.session_state.main_table, 
                        st.session_state.main_table_alias,
                        st.session_state.joins, 
                        st.session_state.filters, 
                        querycategory=st.session_state.query_category, 
                        db_engine=st.session_state.query_engine, 
                        file_name=Path(st.session_state.query_file_path).name, 
                        user=st.session_state.user_email,
                        query_clauses=tab2_query_clauses)
                cache_get_netsuite_data.clear()
                st.session_state.tab2_saved_signature = current_tab2_signature
                st.session_state.tab2_saved_signature_query_path = st.session_state.query_file_path
                st.success("Joins guardados correctamente")
    with _editor_expander("Cláusulas SQL", TAB2_CLAUSES_EXPANDER_KEY):
        st.caption("Agrega líneas y elige el tipo de cláusula para cada una.")
        with st.container():
            delete_clause_index = None
            for i, clause_row in enumerate(st.session_state.tab2_clause_rows):
                col_type, col_value, col_delete = st.columns([2, 6, 2])
                with col_type:
                    st.selectbox(
                        f"Tipo {i+1}",
                        options=_CLAUSE_TYPE_OPTIONS,
                        format_func=lambda option: _CLAUSE_TYPE_LABELS.get(option, option),
                        key=f"tab2_clause_type_{i}",
                    )
                with col_value:
                    st.text_input(
                        f"Cláusula {i+1}",
                        key=f"tab2_clause_text_{i}",
                        placeholder="Ej: estado = 'A' | cliente_id | COUNT(*) > 1 | fecha DESC",
                    )
                with col_delete:
                    delete_clause = st.button(f"Eliminar {i+1}", key=f"tab2_delete_clause_{i}")
                    if delete_clause:
                        delete_clause_index = i

            st.divider()
            col_save_clause, col_add_clause = st.columns(2)
            with col_add_clause:
                add_clause = st.button("Agregar línea", key="tab2_add_clause_line")
            with col_save_clause:
                save_clauses = st.button("Guardar cláusulas", key="tab2_save_clauses")

            st.session_state.tab2_clause_rows = _collect_clause_rows_from_widget_state(st.session_state.tab2_clause_rows, "tab2_")

            if delete_clause_index is not None:
                st.session_state.tab2_clause_rows = [
                    clause for index, clause in enumerate(st.session_state.tab2_clause_rows)
                    if index != delete_clause_index
                ]
                if not st.session_state.tab2_clause_rows:
                    st.session_state.tab2_clause_rows = [{"type": "where", "value": ""}]
                _clear_clause_rows_widget_state("tab2_")
                _sync_clause_rows_widget_state(st.session_state.tab2_clause_rows, "tab2_")
                _request_editor_expander_open(TAB2_CLAUSES_EXPANDER_KEY)
                st.rerun()

            if add_clause:
                st.session_state.tab2_clause_rows.append({"type": "where", "value": ""})
                _clear_clause_rows_widget_state("tab2_")
                _sync_clause_rows_widget_state(st.session_state.tab2_clause_rows, "tab2_")
                _request_editor_expander_open(TAB2_CLAUSES_EXPANDER_KEY)
                st.rerun()

            tab2_query_clauses = _build_query_clauses_from_rows(st.session_state.tab2_clause_rows)
            st.session_state.filters = _flatten_query_clauses(tab2_query_clauses)

            if save_clauses:
                save_query(
                    st.session_state.columns,
                    st.session_state.main_table,
                    st.session_state.main_table_alias,
                    st.session_state.joins,
                    st.session_state.filters,
                    querycategory=st.session_state.query_category,
                    db_engine=st.session_state.query_engine,
                    file_name=Path(st.session_state.query_file_path).name,
                    user=st.session_state.user_email,
                    query_clauses=tab2_query_clauses,
                )
                cache_get_netsuite_data.clear()
                st.session_state.tab2_saved_signature = current_tab2_signature
                st.session_state.tab2_saved_signature_query_path = st.session_state.query_file_path
                st.success("Cláusulas guardadas correctamente")
    
    if verify_on_server:
        with st.expander("PK"):
            # Use the mirror table's real columns on the server (not the query editor state)
            # so PK selection works even with incomplete/unsaved query column definitions.
            mirror_column_names = nsl.get_table_column_names(main_table_for_pk)
            pk_option_map = {name: name for name in mirror_column_names}
            columns_for_pk_selection = list(pk_option_map.keys())
            existing_pk_columns = {
                str(column_name).strip().lower()
                for column_name in (st.session_state.edit_fase_pk_columns or [])
                if str(column_name).strip()
            }
            default_pk_labels = [
                label
                for label in columns_for_pk_selection
                if str(pk_option_map.get(label, "")).strip().lower() in existing_pk_columns
            ]
            current_selected = st.session_state.get("tab2_pk_selectbox", default_pk_labels)
            if not current_selected and default_pk_labels:
                current_selected = default_pk_labels
            st.caption(
                "PK actual: " + (
                    ", ".join(st.session_state.edit_fase_pk_columns) if st.session_state.edit_fase_pk_columns else "sin PK"
                )
            )
            selected_pk_labels = st.multiselect(
                "Selecciona las columnas para PK (puedes elegir varias para PK compuesta)",
                options=columns_for_pk_selection,
                default=current_selected,
                key="tab2_pk_selectbox",
            )
            if selected_pk_labels:
                resolved_pk_columns = [pk_option_map[label] for label in selected_pk_labels]
                st.info(f"PK compuesta seleccionada: {', '.join(resolved_pk_columns)}")
            else:
                st.warning("PK actual: sin PK seleccionada. Si guardas, se eliminará la PK existente.")
                if not columns_for_pk_selection:
                    st.caption("No hay columnas disponibles para definir la PK.")
    # guardar todos los cambios incluyendo main table, alias, engine y category
    edit_col_save, edit_col_cancel, edit_col_delete, edit_col_delete_mirror = st.columns(4)
    st.session_state.query_file = query_file
    with edit_col_save:
        if st.button("Guardar todos los cambios", key="save_all_changes"):
            st.session_state.columns = _collect_columns_from_widget_state(st.session_state.columns)
            st.session_state.joins = _collect_joins_from_widget_state(st.session_state.joins)
            st.session_state.tab2_clause_rows = _collect_clause_rows_from_widget_state(st.session_state.tab2_clause_rows, "tab2_")
            tab2_query_clauses = _build_query_clauses_from_rows(st.session_state.tab2_clause_rows)
            st.session_state.filters = _flatten_query_clauses(tab2_query_clauses)
            
            save_query(st.session_state.columns, 
                    st.session_state.main_table,
                    st.session_state.main_table_alias, 
                    st.session_state.joins, 
                    st.session_state.filters, 
                    querycategory=st.session_state.query_category, 
                    db_engine=st.session_state.query_engine, 
                    file_name=Path(st.session_state.query_file_path).name, 
                    user=st.session_state.get("user_email", "Invitado"),
                    query_clauses=tab2_query_clauses)
            # evaluate if pk columns have changed and update them if necessary
            if verify_on_server:
                mirror_column_names = nsl.get_table_column_names(main_table_for_pk)
                pk_option_map = {name: name for name in mirror_column_names}
                selected_pk_labels = st.session_state.get("tab2_pk_selectbox", [])
                resolved_pk_columns = [pk_option_map[label] for label in selected_pk_labels if label in pk_option_map]
                existing_pk_columns = {
                    str(column_name).strip().lower()
                    for column_name in (st.session_state.edit_fase_pk_columns or [])
                    if str(column_name).strip()
                }
                desired_pk_columns = {
                    str(col).strip().lower()
                    for col in resolved_pk_columns
                    if str(col).strip()
                }
                if desired_pk_columns != existing_pk_columns:
                    try:
                        with LoadingSpinner("Actualizando PK del mirror...", overlay=True):
                            result = nsl.change_pk(mirror_name, resolved_pk_columns, sync_staging_pk=True)
                        if str(result).strip().lower().startswith("error"):
                            st.error(result)
                        else:
                            st.success(f"PK definida correctamente: {', '.join(resolved_pk_columns) if resolved_pk_columns else 'sin PK'}")
                            st.session_state.edit_fase_pk_columns = resolved_pk_columns
                    except Exception as e:
                        st.error(f"Error al definir la PK: {e}")
                    st.session_state.is_editing_query = False
            cache_get_netsuite_data.clear()
            st.session_state.server_verification = None
            st.session_state.tab2_saved_signature = current_tab2_signature
            st.session_state.tab2_saved_signature_query_path = st.session_state.query_file_path
            st.success("Todos los cambios guardados correctamente")
            time.sleep(2)
            
    with edit_col_cancel:
        cancel_edit = st.button("Cancelar edición", key="cancel_edit")
        if cancel_edit:
            st.session_state.is_editing_query = False
            st.session_state.pop('columns', None)
            st.session_state.pop('main_table', None)
            st.session_state.pop('main_table_alias', None)
            st.session_state.pop('joins', None)
            st.session_state.pop('filters', None)
            st.session_state.pop('query_engine', None)
            st.session_state.pop('query_category', None)
            st.session_state.pop('query_file_path', None)
            st.session_state.pop('tab2_clause_rows', None)
            st.session_state.pop('tab2_saved_signature', None)
            st.session_state.pop('tab2_saved_signature_query_path', None)
            _clear_clause_rows_widget_state("tab2_")
            _clear_query_editor_widget_state()
            st.session_state.server_verification = None
            st.rerun()
    with edit_col_delete:
        query_file_path = st.session_state.get("query_file_path")
        query_file_name = Path(query_file_path).name if query_file_path else None
        linked_table_name = None

        if query_file_name:
            try:
                correspondence_data = st.session_state.correspondence_data if "correspondence_data" in st.session_state else None
                if (
                    isinstance(correspondence_data, pd.DataFrame)
                    and not correspondence_data.empty
                    and "CorrespondingQuery" in correspondence_data.columns
                    and "TableName" in correspondence_data.columns
                ):
                    this_table_correspondence_data = correspondence_data[
                        correspondence_data["CorrespondingQuery"].apply(lambda p: Path(str(p)).name) == query_file_name
                    ]
                    if not this_table_correspondence_data.empty:
                        linked_table_name = str(this_table_correspondence_data["TableName"].values[0]).strip()
                        st.session_state.server_verification = None
            except Exception as validation_error:
                st.warning(f"No se pudo validar la relación con Mirror: {validation_error}")

        delete_message = "Se eliminará la consulta seleccionada. Esta acción no se puede deshacer."
        if linked_table_name:
            delete_message = (
                f"Esta consulta está vinculada al mirror '{linked_table_name}'. "
                "Se eliminarán también sus tablas mirror y staging. "
                "Esta acción no se puede deshacer."
            )

        delete_query_confirm = ConfirmDialog(
            "Eliminar consulta",
            delete_message,
            key="delete_query",
            yes_text="Sí, eliminar",
            no_text="Cancelar",
            trigger_label="Eliminar consulta",
        )

        if delete_query_confirm.show():
            if not query_file_path or not Path(query_file_path).exists():
                st.error("No se encontró el archivo de la consulta para eliminar")
                st.session_state.server_verification = None
                st.rerun()

            try:
                with LoadingSpinner("Eliminando consulta...", overlay=True):
                    if linked_table_name:
                        mirror_result = nsl.delete_mirror_and_staging_tables(linked_table_name)
                        if str(mirror_result).strip().lower().startswith("error"):
                            raise RuntimeError(mirror_result)
                    os.remove(query_file_path)

                st.session_state.is_editing_query = False
                st.session_state.pop('columns', None)
                st.session_state.pop('main_table', None)
                st.session_state.pop('main_table_alias', None)
                st.session_state.pop('joins', None)
                st.session_state.pop('filters', None)
                st.session_state.pop('query_engine', None)
                st.session_state.pop('query_category', None)
                st.session_state.pop('query_file_path', None)
                st.session_state.pop('tab2_clause_rows', None)
                _clear_clause_rows_widget_state("tab2_")
                _clear_query_editor_widget_state()
                cache_get_netsuite_data.clear()
                st.success("Consulta eliminada correctamente")
                st.session_state.is_editing_query = False
                st.session_state.server_verification = None
                st.rerun()
            except Exception as e:
                st.error(f"Error al eliminar la consulta: {e}")
                return
    
    with edit_col_delete_mirror:
        if not mirror_name:
            st.error("No se encontró el nombre del mirror asociado a esta consulta")
            return
        delete_mirror_options(mirror_name)

def _render_schedule_calendar_block():
    """Calendario de actualizaciones, debajo del formulario del Scheduler."""
    data = st.session_state.get("correspondence_data")
    if not isinstance(data, pd.DataFrame):
        return
    if not data.empty and "TableName" not in data.columns:
        return
    st.divider()
    render_schedule_calendar(rows_from_dataframe(data), persist_schedule_behavior)


def Show():
    with LoadingSpinner("Obteniendo Consultas...", overlay=True):
        if st.session_state.get("correspondence_data") is None:
            st.session_state.correspondence_data = nsl.get_correspondence_table_data()
        if st.session_state.get("query_files_list") is None:
            st.session_state.query_files_list = GetQueryFiles()
    st.title("Scrava Link")
    engines = ["SQLServer", "Netsuite"]
    
    query_categories = ["Main", "User", "Other"]
    tab1, tab2, tab3 = st.tabs(["Ver / Editar Consultas", "Nueva Consulta", "Scheduler"])
    # global variable
    if st.session_state.get("engine") is None:
        st.session_state.engine = None
                                           
    with tab1:
        if "is_editing_query" not in st.session_state:
            st.session_state.is_editing_query = False
        if "verify_mirror" not in st.session_state:
            st.session_state.verify_mirror = None
        if "show_mirror_options" not in st.session_state:
            st.session_state.show_mirror_options = False
        if "query_componets" not in st.session_state:
            st.session_state.query_componets = None
        if "refresh_mirror_verification" not in st.session_state:
            st.session_state.refresh_mirror_verification = None
            
        query_files_list = st.session_state.query_files_list if "query_files_list" in st.session_state else []
        
        if not query_files_list:
            st.warning("No hay consultas disponibles para editar. Crea una nueva consulta en la pestaña 'Nueva Query'.")
        else:
            preferred_query_path = st.session_state.get("last_created_query_path")
            selected_query_index = 0
            if preferred_query_path:
                matched_index = next(
                    (index for index, item in enumerate(query_files_list) if item.get("path") == preferred_query_path),
                    None,
                )
                if matched_index is not None:
                    selected_query_index = matched_index
                st.session_state.pop("last_created_query_path", None)

            query_file=st.selectbox(
                "Selecciona una consulta para editar",
                options=query_files_list,
                index=selected_query_index,
                format_func=lambda x: x['display_name'],
                key="tab2_query_file",
            )
            mirror_name = _sanitize_sql_table_name(Path(query_file['name']).stem)
            st.session_state.open_query_path = query_file['path']
            st.session_state.query_body=tqc.LoadQueryFromFile(query_file['path'])
            st.session_state.query_componets=tqc.DisassembleQuery(st.session_state.query_body)

            col_view_query, col_edit_query, col_verify_mirror = st.columns(3)
            with col_view_query:
                st.session_state.edit_view_query=st.button("Ver consulta")
                
                    
                    
            with col_edit_query:
                st.session_state.edit_query=st.button("Editar consulta")
                if st.session_state.edit_query:
                    st.session_state.is_editing_query = True

            with col_verify_mirror:
                st.session_state.edit_verify_mirror = st.button("Verificar Mirror")
                if st.session_state.edit_verify_mirror:
                    with LoadingSpinner("Verificando estado del mirror...", overlay=True):
                        verify_on_server, verify_on_netsuite, has_pk = check_table_existence(
                            mirror_name,
                            st.session_state.query_componets[1],
                        )
                    st.session_state.verify_mirror = {
                        "query_path": query_file["path"],
                        "mirror_name": mirror_name,
                        "verify_on_server": verify_on_server,
                        "verify_on_netsuite": verify_on_netsuite,
                        "has_pk": has_pk,
                    }
                    st.session_state.show_mirror_options = True
                    st.session_state.refresh_mirror_verification = False
                    
                
            # -------- Rendering according to user action --------
            if st.session_state.edit_view_query:
                    
                    st.code(language="sql", body=st.session_state.query_body)
            
            if st.session_state.is_editing_query:
                
                                
                edit_components = tqc.DisassembleQuery(st.session_state.query_body)
                if not isinstance(st.session_state.get("server_verification"), dict):
                    st.session_state.server_verification = {}

                if st.session_state.refresh_mirror_verification:
                    st.session_state.server_verification.pop(mirror_name, None)

                if mirror_name not in st.session_state.server_verification:
                    with LoadingSpinner("Verificando mirror en servidor...", overlay=True):
                        st.session_state.server_verification[mirror_name] = bool(cache_check_if_exists_on_server(mirror_name))

                exists_on_server = bool(st.session_state.server_verification.get(mirror_name, False))
                
                render_query_editor(
                    query_file,
                    query_componets=edit_components ,
                    engines=engines, 
                    query_categories=query_categories, 
                    verify_on_server=exists_on_server,
                    mirror_name=mirror_name
                    )
                
            verify_on_server = False
            verify_on_netsuite = False
            has_pk = False

            stored_mirror_verification = st.session_state.get("verify_mirror")
            should_show_mirror_options = (
                st.session_state.show_mirror_options
                and isinstance(stored_mirror_verification, dict)
                and stored_mirror_verification.get("query_path") == query_file["path"]
                and stored_mirror_verification.get("mirror_name") == mirror_name
            )

            if should_show_mirror_options:
                verify_on_server = bool(stored_mirror_verification.get("verify_on_server", False))
                verify_on_netsuite = bool(stored_mirror_verification.get("verify_on_netsuite", False))
                has_pk = bool(stored_mirror_verification.get("has_pk", False))
                st.divider()
                st.info(f"Mirror vinculado: {mirror_name} | Existe en servidor: {'Sí' if verify_on_server else 'No'} | Existe en Netsuite: {'Sí' if verify_on_netsuite else 'No'} | PK definida: {'Sí' if has_pk else 'No'}")

                
                if st.session_state.refresh_mirror_verification:
                    with LoadingSpinner("Actualizando verificación del mirror...", overlay=True):
                        verify_on_server, verify_on_netsuite, has_pk = check_table_existence(
                            mirror_name,
                            st.session_state.query_componets[1],
                        )
                    st.session_state.verify_mirror = {
                        "query_path": query_file["path"],
                        "mirror_name": mirror_name,
                        "verify_on_server": verify_on_server,
                        "verify_on_netsuite": verify_on_netsuite,
                        "has_pk": has_pk,
                    }
                    st.session_state.refresh_mirror_verification = False
                    st.rerun()

                render_query_options(query_file, st.session_state.query_componets, verify_on_server, verify_on_netsuite, has_pk)
                
            st.dataframe(st.session_state.preview_data) if st.session_state.get("preview_data") is not None else None
            
            ## ------------Merge y upsert de datos a mirror----------------
            allow_deletions_in_this_merge=st.checkbox(
                "Permitir eliminaciones en el merge", 
                value=False, 
                help="Si se habilita, los registros que ya no estén presentes en la fuente de datos se eliminarán del mirror. Úsalo con precaución."
                )
            merge_confirm = ConfirmDialog(
                "Merge de datos a Mirror",
                (
                    "Se sincronizarán los datos de Netsuite con el mirror. "
                    "Como habilitaste las eliminaciones, también se eliminarán los registros "
                    "que ya no existan en la fuente. Esta acción no se puede deshacer."
                ),
                key=f"merge_mirror_{mirror_name}",
                yes_text="Sí, mergear",
                no_text="Cancelar",
            )

            merge_requested = False
            merge_data_button = st.button("Merge de datos a Mirror", disabled=not (should_show_mirror_options and verify_on_server and has_pk))
            if merge_data_button:
                if allow_deletions_in_this_merge:
                    merge_confirm.open()
                else:
                    merge_requested = True

            if merge_confirm.show():
                merge_requested = True

            if merge_requested:
                merge_completed = merge_netsuite_data_to_mirror(
                    query_file['path'],
                    mirror_name,
                    verify_on_server=verify_on_server,
                    has_pk=has_pk,
                    deletions_allowed=allow_deletions_in_this_merge
                )
                if merge_completed:
                    cache_check_if_exists_on_server.clear()
                    st.session_state.pop(f"show_preview_{mirror_name}", None)
                    st.session_state.pop(f"preview_data_{mirror_name}", None)
                    st.session_state.pop("preview_data", None)
                    time.sleep(2)
                    st.rerun()
            
    with tab2:
        st.header("Nueva Query")

        if "new_query_name" not in st.session_state:
            st.session_state.new_query_name = "new_query.sql"
        if "new_main_table" not in st.session_state:
            st.session_state.new_main_table = ""
        if "new_main_table_alias" not in st.session_state:
            st.session_state.new_main_table_alias = "main_table"
        if "new_query_engine" not in st.session_state:
            st.session_state.new_query_engine = "SQLServer"
        if "new_query_category" not in st.session_state:
            st.session_state.new_query_category = "User"
        if "new_columns" not in st.session_state:
            st.session_state.new_columns = [{"column": "", "alias": ""}]
        if "new_joins" not in st.session_state:
            st.session_state.new_joins = []
        if "new_filters" not in st.session_state:
            st.session_state.new_filters = []
        if "new_clause_rows" not in st.session_state:
            loaded_new_clauses = _split_filters_for_ui(st.session_state.new_filters)
            st.session_state.new_clause_rows = _build_clause_rows_from_query_clauses(loaded_new_clauses)
            _clear_clause_rows_widget_state("new_")
            _sync_clause_rows_widget_state(st.session_state.new_clause_rows, "new_")
        if "new_query_preview_data" not in st.session_state:
            st.session_state.new_query_preview_data=None
        if "new_query_preview_signature" not in st.session_state:
            st.session_state.new_query_preview_signature = None
        if "new_query_editor_signature" not in st.session_state:
            st.session_state.new_query_editor_signature = None
        _ensure_query_editor_widget_state(
            st.session_state.new_columns,
            st.session_state.new_joins,
            st.session_state.new_filters,
            key_prefix="new_",
        )

        st.session_state.setdefault("new_query_name_input", st.session_state.new_query_name)
        st.session_state.setdefault("new_main_table_input", st.session_state.new_main_table)
        st.session_state.setdefault("new_main_table_alias_input", st.session_state.new_main_table_alias)
        current_new_engine = st.session_state.new_query_engine if st.session_state.new_query_engine in engines else "SQLServer"
        current_new_category = st.session_state.new_query_category if st.session_state.new_query_category in query_categories else "User"
        if st.session_state.pop("reset_new_query_form", False):
            # Reset widget-bound keys only before the form widgets are instantiated.
            st.session_state["new_query_name_input"] = st.session_state.new_query_name
            st.session_state["new_main_table_input"] = st.session_state.new_main_table
            st.session_state["new_main_table_alias_input"] = st.session_state.new_main_table_alias
            st.session_state["new_query_engine_input"] = current_new_engine
            st.session_state["new_query_category_input"] = current_new_category
        st.session_state.setdefault("new_query_engine_input", current_new_engine)
        st.session_state.setdefault("new_query_category_input", current_new_category)

        with st.form("new_query_editor_form"):
            col_new_query_name, col_new_main_table, col_query_alias, col_new_query_engine, col_new_query_category = st.columns(5)
            with col_new_query_name:
                st.text_input("Nombre de la nueva consulta", key="new_query_name_input")
            with col_new_main_table:
                st.text_input("Nombre de la tabla principal", key="new_main_table_input")
            with col_query_alias:
                st.text_input("Alias de la tabla principal", key="new_main_table_alias_input")
            with col_new_query_engine:
                st.selectbox("Motor DB", options=engines, key="new_query_engine_input")
            with col_new_query_category:
                st.selectbox("Categoría de la consulta", options=query_categories, key="new_query_category_input")

            with st.expander("Columnas"):
                delete_column_index = None
                for i, column in enumerate(st.session_state.new_columns):
                    col1, col2 = st.columns(2)
                    with col1:
                        st.text_area(
                            f"Nombre de la columna {i+1}",
                            key=f"new_col_name_{i}",
                            placeholder="Ej: AGGREGATEITEMLOCATION.ITEM"
                        )
                    with col2:
                        st.text_input(
                            f"Alias de la columna {i+1}",
                            key=f"new_alias_name_{i}",
                            placeholder="Ej: ITEM_ID"

                        )
                        delete_column = st.form_submit_button("Eliminar columna", key=f"new_delete_col_{i}")
                        if delete_column:
                            delete_column_index = i

                st.divider()
                add_column = st.form_submit_button("Agregar columna", key="new_add_col")

            with st.expander("Joins"):
                delete_join_index = None
                for i, join in enumerate(st.session_state.new_joins):
                    col1, col2, col3 = st.columns(3)
                    with col1:
                        st.text_input(
                            f"Nombre de la tabla del join {i+1}",
                            key=f"new_join_table_{i}",
                            placeholder="Ej: ITEM"
                        )
                    with col2:
                        st.text_input(
                            f"Condición del join {i+1}",
                            key=f"new_join_condition_{i}",
                            placeholder="Ej: ITEM.ID = AGGREGATEITEMLOCATION.ITEM"
                        )
                    with col3:
                        delete_join = st.form_submit_button("Eliminar join", key=f"new_delete_join_{i}")
                        if delete_join:
                            delete_join_index = i

                st.divider()
                add_join = st.form_submit_button("Agregar join", key="new_add_join")

            with st.expander("Cláusulas SQL"):
                st.caption("Agrega líneas y elegí el tipo de cláusula para cada una.")
                delete_clause_index = None
                for i, clause_row in enumerate(st.session_state.new_clause_rows):
                    col_type, col_value, col_delete = st.columns([2, 6, 2])
                    with col_type:
                        st.selectbox(
                            f"Tipo {i+1}",
                            options=_CLAUSE_TYPE_OPTIONS,
                            format_func=lambda option: _CLAUSE_TYPE_LABELS.get(option, option),
                            key=f"new_clause_type_{i}",
                        )
                    with col_value:
                        st.text_input(
                            f"Cláusula {i+1}",
                            key=f"new_clause_text_{i}",
                            placeholder="Ej: ITEM.ID = AGGREGATEITEMLOCATION.ITEM",
                        )
                    with col_delete:
                        delete_clause = st.form_submit_button("Eliminar", key=f"new_delete_clause_{i}")
                        if delete_clause:
                            delete_clause_index = i

                st.divider()
                add_clause = st.form_submit_button("Agregar línea", key="new_add_clause")

            apply_editor_changes = st.form_submit_button("Aplicar cambios del editor", width="stretch")
            col_preview, col_preview_top_10, col_create = st.columns(3)
            with col_preview:
                preview_new_query = st.form_submit_button("Previsualizar consulta")
            with col_preview_top_10:
                preview_new_query_top_10 = st.form_submit_button("Previsualizar Datos")
            with col_create:
                create_new_query = st.form_submit_button("Crear nueva consulta")

            updated_columns = _collect_columns_from_widget_state(st.session_state.new_columns, key_prefix="new_")
            updated_joins = _collect_joins_from_widget_state(st.session_state.new_joins, key_prefix="new_")
            st.session_state.new_clause_rows = _collect_clause_rows_from_widget_state(st.session_state.new_clause_rows, "new_")
            updated_query_name = str(st.session_state.get("new_query_name_input", st.session_state.new_query_name)).strip()
            updated_main_table = str(st.session_state.get("new_main_table_input", st.session_state.new_main_table)).strip()
            updated_main_table_alias = str(st.session_state.get("new_main_table_alias_input", st.session_state.new_main_table_alias)).strip()
            updated_engine = st.session_state.get("new_query_engine_input", st.session_state.new_query_engine)
            updated_category = st.session_state.get("new_query_category_input", st.session_state.new_query_category)

            st.session_state.new_query_name = updated_query_name
            st.session_state.new_main_table = updated_main_table
            st.session_state.new_main_table_alias = updated_main_table_alias
            st.session_state.new_query_engine = updated_engine if updated_engine in engines else "SQLServer"
            st.session_state.new_query_category = updated_category if updated_category in query_categories else "User"
            st.session_state.new_columns = updated_columns
            st.session_state.new_joins = updated_joins

            if delete_column_index is not None:
                st.session_state.new_columns = [
                    current_column
                    for index, current_column in enumerate(updated_columns)
                    if index != delete_column_index
                ]
                if len(st.session_state.new_columns) == 0:
                    st.session_state.new_columns.append({"column": "", "alias": ""})
                _clear_query_editor_widget_state(key_prefix="new_")
                _sync_query_editor_widget_state(
                    st.session_state.new_columns,
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    key_prefix="new_",
                )
                st.rerun()

            if add_column:
                st.session_state.new_columns = updated_columns + [{"column": "", "alias": ""}]
                _clear_query_editor_widget_state(key_prefix="new_")
                _sync_query_editor_widget_state(
                    st.session_state.new_columns,
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    key_prefix="new_",
                )
                st.rerun()

            if delete_join_index is not None:
                st.session_state.new_joins = [
                    current_join
                    for index, current_join in enumerate(updated_joins)
                    if index != delete_join_index
                ]
                _clear_query_editor_widget_state(key_prefix="new_")
                _sync_query_editor_widget_state(
                    st.session_state.new_columns,
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    key_prefix="new_",
                )
                st.rerun()

            if add_join:
                st.session_state.new_joins = updated_joins + [{"table": "", "condition": ""}]
                _clear_query_editor_widget_state(key_prefix="new_")
                _sync_query_editor_widget_state(
                    st.session_state.new_columns,
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    key_prefix="new_",
                )
                st.rerun()

            if delete_clause_index is not None:
                st.session_state.new_clause_rows = [
                    clause for index, clause in enumerate(st.session_state.new_clause_rows)
                    if index != delete_clause_index
                ]
                if not st.session_state.new_clause_rows:
                    st.session_state.new_clause_rows = [{"type": "where", "value": ""}]
                _clear_clause_rows_widget_state("new_")
                _sync_clause_rows_widget_state(st.session_state.new_clause_rows, "new_")
                st.rerun()

            if add_clause:
                st.session_state.new_clause_rows.append({"type": "where", "value": ""})
                _clear_clause_rows_widget_state("new_")
                _sync_clause_rows_widget_state(st.session_state.new_clause_rows, "new_")
                st.rerun()

            if apply_editor_changes:
                st.success("Cambios del editor aplicados")

        new_query_clauses = _build_query_clauses_from_rows(st.session_state.new_clause_rows)
        st.session_state.new_filters = _flatten_query_clauses(new_query_clauses)

        current_editor_signature = _build_new_query_editor_signature(
            st.session_state.new_main_table,
            st.session_state.new_main_table_alias,
            st.session_state.new_query_engine,
            st.session_state.new_columns,
            st.session_state.new_joins,
            new_query_clauses,
            query_name=st.session_state.new_query_name,
            query_category=st.session_state.new_query_category,
        )
        if st.session_state.get("new_query_editor_signature") != current_editor_signature:
            st.session_state.new_query_editor_signature = current_editor_signature
            st.session_state.new_query_preview_data = None
            st.session_state.new_query_preview_signature = None

        if preview_new_query:
            if not st.session_state.new_main_table.strip():
                st.error("Debes indicar el nombre de la tabla principal")
                return

            if len([col for col in st.session_state.new_columns if col.get("column", "").strip()]) == 0:
                st.error("Debes agregar al menos una columna")
                return

            try:
                tqc.InitializeOtherQuery(
                    st.session_state.new_columns,
                    st.session_state.new_main_table.strip(),
                    st.session_state.new_main_table_alias.strip(),
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    st.session_state.new_query_engine,
                    other_query_clauses=new_query_clauses,
                )
                preview_query_text = tqc.ConstructQuery("select", st.session_state.new_query_engine)
                tqc.ClearGlobalQueryData()
                st.subheader("Consulta ensamblada:")
                st.code(preview_query_text, language="sql")
            except Exception as e:
                st.error(f"Error al ensamblar la consulta: {e}")

        if preview_new_query_top_10:
            if not st.session_state.new_main_table.strip():
                st.error("Debes indicar el nombre de la tabla principal")
                return

            if len([col for col in st.session_state.new_columns if col.get("column", "").strip()]) == 0:
                st.error("Debes agregar al menos una columna")
                return

            try:
                tqc.InitializeOtherQuery(
                    st.session_state.new_columns,
                    st.session_state.new_main_table.strip(),
                    st.session_state.new_main_table_alias.strip(),
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    st.session_state.new_query_engine,
                    other_query_clauses=new_query_clauses,
                )
                preview_query_text = tqc.ConstructQuery("select10", st.session_state.new_query_engine)
                tqc.ClearGlobalQueryData()

                previous_preview_data = st.session_state.get("new_query_preview_data")
                previous_query_signature = st.session_state.get("new_query_preview_signature")
                previous_was_empty = isinstance(previous_preview_data, pd.DataFrame) and previous_preview_data.empty
                force_refresh = (previous_query_signature != preview_query_text) or previous_was_empty

                if force_refresh and st.session_state.new_query_engine == "Netsuite":
                    cache_get_netsuite_data.clear()

                with LoadingSpinner("Ejecutando consulta...", overlay=True):
                    st.session_state.new_query_preview_data = _get_preview_data_with_refresh(
                        preview_query_text,
                        st.session_state.new_query_engine,
                        force_refresh=force_refresh,
                    )
                    st.session_state.new_query_preview_signature = preview_query_text
            except Exception as e:
                st.error(f"Error al previsualizar los datos: {e}")

        new_query_file_name_preview = st.session_state.new_query_name.strip() or "new_query.sql"
        if not new_query_file_name_preview.lower().endswith(".sql"):
            new_query_file_name_preview = f"{new_query_file_name_preview}.sql"
        new_query_category_preview = st.session_state.new_query_category
        new_query_folder_preview = (
            _QUERIES_ENGINE_FOLDER / "Main"
            if new_query_category_preview == "Main"
            else _QUERIES_ENGINE_FOLDER / "User" / str(st.session_state.get("user_email", "Invitado"))
        )
        create_query_confirm = ConfirmDialog(
            "Sobrescribir consulta",
            (
                f"Ya existe una consulta con el nombre '{new_query_file_name_preview}'. "
                "Se sobrescribirá su contenido. Esta acción no se puede deshacer."
            ),
            key="create_new_query_overwrite",
            yes_text="Sí, sobrescribir",
            no_text="Cancelar",
        )
        create_query_confirmed = create_query_confirm.show()

        if create_new_query or create_query_confirmed:
            if not st.session_state.new_main_table.strip():
                st.error("Debes indicar el nombre de la tabla principal")
                return

            if len([col for col in st.session_state.new_columns if col.get("column", "").strip()]) == 0:
                st.error("Debes agregar al menos una columna")
                return

            file_name = st.session_state.new_query_name.strip()
            if not file_name.lower().endswith(".sql"):
                file_name = f"{file_name}.sql"

            # Replace spaces with underscores in the maintable alias
            st.session_state.new_main_table_alias = st.session_state.new_main_table_alias.strip().replace(" ", "_")

            target_path = new_query_folder_preview / file_name
            if create_new_query and target_path.exists() and not create_query_confirmed:
                create_query_confirm.open()
                st.rerun()

            try:
                created_query_path = save_new_query(
                    st.session_state.new_columns,
                    st.session_state.new_main_table.strip(),
                    st.session_state.new_main_table_alias.strip(),
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    querycategory=st.session_state.new_query_category,
                    db_engine=st.session_state.new_query_engine,
                    file_name=file_name,
                    user=st.session_state.get("user_email", "Invitado"),
                    query_clauses=new_query_clauses,
                )
                st.session_state.last_created_query_path = created_query_path
                st.success(f"Nueva consulta creada: {file_name}")
                st.session_state.new_query_name = "new_query.sql"
                st.session_state.new_main_table = ""
                st.session_state.new_main_table_alias = "main_table"
                st.session_state.new_query_engine = "SQLServer"
                st.session_state.new_query_category = "User"
                st.session_state.reset_new_query_form = True
                st.session_state.new_columns = [{"column": "", "alias": ""}]
                st.session_state.new_joins = []
                st.session_state.new_filters = []
                st.session_state.new_clause_rows = [{"type": "where", "value": ""}]
                st.session_state.new_query_preview_data = None
                st.session_state.new_query_preview_signature = None
                st.session_state.new_query_editor_signature = None
                _clear_clause_rows_widget_state("new_")
                _sync_clause_rows_widget_state(st.session_state.new_clause_rows, "new_")
                _clear_query_editor_widget_state(key_prefix="new_")
                _sync_query_editor_widget_state(
                    st.session_state.new_columns,
                    st.session_state.new_joins,
                    st.session_state.new_filters,
                    key_prefix="new_",
                )
                with LoadingSpinner("Actualizando lista de consultas...", overlay=True):
                    st.session_state.query_files_list = GetQueryFiles()
                    
                st.rerun()

            except Exception as e:
                st.error(f"Error al crear la nueva consulta: {e}")
        if st.session_state.new_query_preview_data is not None:
            st.subheader("Previsualización de datos:")
            st.dataframe(st.session_state.new_query_preview_data)        
    
    def _render_scheduler_tab():
        st.header("Scheduler")
        data_for_scheduler = st.session_state.correspondence_data if "correspondence_data" in st.session_state else None
        if not isinstance(data_for_scheduler, pd.DataFrame) or data_for_scheduler.empty or "TableName" not in data_for_scheduler.columns:
            try:
                data_for_scheduler = pd.DataFrame(nsl._get_query_correspondence_data())
                st.session_state.correspondence_data = data_for_scheduler
            except Exception as e:
                st.warning("No hay datos en QueryCorrespondence para configurar el scheduler.")
                return

        if isinstance(st.session_state.get("correspondence_data"), pd.DataFrame):
            data_for_scheduler = st.session_state.correspondence_data

        table_options = sorted({str(value).strip() for value in data_for_scheduler["TableName"].dropna().tolist() if str(value).strip()})
        if not table_options:
            st.warning("No se encontraron tablas válidas para programar.")
            return

        table_to_schedule = st.selectbox(
            "Selecciona la tabla/consulta a programar",
            options=table_options,
            key="scheduler_query_select",
        )
        
        if "schedule_config_loaded" not in st.session_state:
            st.session_state.schedule_config_loaded = False
        if "schedule_loaded_table" not in st.session_state:
            st.session_state.schedule_loaded_table = None
        if "schedule_datetime_columns" not in st.session_state:
            st.session_state.schedule_datetime_columns = []

        if st.session_state.schedule_loaded_table != table_to_schedule:
            st.session_state.schedule_config_loaded = False
        
        st.session_state.period_column = None
        st.session_state.fecha_base_value = None
        st.session_state.fecha_tope_value = None

        if st.button("Configurar Actualización", key="load_schedule_config_button"):
            with LoadingSpinner("Cargando configuración del scheduler...", overlay=True):
                current_config = data_for_scheduler.loc[
                    data_for_scheduler["TableName"].astype(str).str.strip() == table_to_schedule,
                    "UpdateBehavior",
                ]
                has_config = False
                raw_config_value = None
                if not current_config.empty:
                    raw_config_value = current_config.iloc[0]
                    if pd.notna(raw_config_value) and str(raw_config_value).strip().lower() not in {"", "null", "none", "nan", "nat"}:
                        has_config = True

                if not has_config:
                    st.warning("Esta tabla no tiene configuración cargada en UpdateBehavior.")

                schedule_table_columns = pd.DataFrame(nsl._get_server_table_columns(table_to_schedule))
                datetime_columns = []
                if not schedule_table_columns.empty and {"column_name", "data_type"}.issubset(schedule_table_columns.columns):
                    schedule_table_columns["data_type"] = schedule_table_columns["data_type"].astype(str).str.lower()
                    schedule_table_columns = schedule_table_columns[
                        schedule_table_columns["data_type"].isin(["date", "datetime", "datetime2", "smalldatetime"])
                    ]
                    datetime_columns = schedule_table_columns["column_name"].astype(str).tolist()

                st.session_state.schedule_datetime_columns = datetime_columns
                st.session_state.schedule_loaded_table = table_to_schedule
                st.session_state.schedule_config_loaded = True
                _reset_schedule_widget_state(datetime_columns)

                if has_config:
                    parsed_schedule_config = _parse_schedule_config(raw_config_value)
                    config_loaded = _prefill_schedule_widget_state(parsed_schedule_config, datetime_columns)
                    if not config_loaded:
                        st.warning("Se encontró configuración en UpdateBehavior, pero no se pudo interpretar el formato JSON.")

        if not st.session_state.schedule_config_loaded:
            return

        datetime_columns = st.session_state.schedule_datetime_columns

        st.session_state.setdefault("schedule_use_start", False)
        st.session_state.setdefault("schedule_use_end", False)
        st.session_state.setdefault("schedule_frequency_mode", "cron")
        st.session_state.setdefault("schedule_cron_template", "Todos los días a una hora")
        st.session_state.setdefault("schedule_cron_hour", 18)
        st.session_state.setdefault("schedule_cron_minute", 0)
        st.session_state.setdefault("schedule_cron_day", 15)
        st.session_state.setdefault("schedule_cron_month", "")
        st.session_state.setdefault("schedule_cron_day_custom", "")
        st.session_state.setdefault("schedule_cron_dow", "")
        st.session_state.setdefault("schedule_interval_every", 30)
        st.session_state.setdefault("schedule_interval_unit", "minutes")
        st.session_state.setdefault("schedule_enable_cleanup", False)
        st.session_state.setdefault("enable_cleanup", False)

        st.subheader("Configurar Actualización")
        st.caption("Puedes usar una fecha particular o un preset relativo: Ayer, Semana pasada, Mes pasado, Días atrás u Horas atrás.")

        def _render_boundary_config(prefix, label):
            boundary_mode = st.selectbox(
                f"Tipo de {label.lower()}",
                options=["absolute", "relative"],
                format_func=lambda mode: {
                    "absolute": "Fecha particular",
                    "relative": "Hace X tiempo",
                }[mode],
                key=f"schedule_{prefix}_mode",
            )
            if boundary_mode == "absolute":
                boundary_date = st.date_input(label, key=f"schedule_{prefix}_date")
                include_time = st.checkbox(
                    f"Incluir hora en {label.lower()}",
                    value=False,
                    key=f"schedule_{prefix}_time_enabled",
                )
                if include_time:
                    boundary_time = st.time_input(f"Hora {label.lower()}", key=f"schedule_{prefix}_time")
                    return {
                        "mode": "absolute",
                        "value": pd.Timestamp.combine(boundary_date, boundary_time).strftime("%Y-%m-%d %H:%M:%S"),
                    }
                return {"mode": "absolute", "value": boundary_date.strftime("%Y-%m-%d")}

            relative_preset = st.selectbox(
                f"Atajo relativo ({label.lower()})",
                options=[
                    "Ayer",
                    "Semana pasada",
                    "Mes pasado",
                    "Días atrás",
                    "Horas atrás",
                    "Personalizado",
                ],
                key=f"schedule_{prefix}_relative_preset",
            )

            if relative_preset == "Ayer":
                relative_amount = 1
                relative_unit = "days"
            elif relative_preset == "Semana pasada":
                relative_amount = 1
                relative_unit = "weeks"
            elif relative_preset == "Mes pasado":
                relative_amount = 1
                relative_unit = "months"
            elif relative_preset == "Días atrás":
                relative_amount = int(
                    st.number_input(
                        f"Cantidad de días ({label.lower()})",
                        min_value=1,
                        step=1,
                        key=f"schedule_{prefix}_relative_days_amount",
                    )
                )
                relative_unit = "days"
            elif relative_preset == "Horas atrás":
                relative_amount = int(
                    st.number_input(
                        f"Cantidad de horas ({label.lower()})",
                        min_value=1,
                        step=1,
                        key=f"schedule_{prefix}_relative_hours_amount",
                    )
                )
                relative_unit = "hours"
            else:
                relative_amount = int(
                    st.number_input(
                        f"Cantidad de tiempo ({label.lower()})",
                        min_value=1,
                        step=1,
                        key=f"schedule_{prefix}_relative_amount",
                    )
                )
                relative_unit = st.selectbox(
                    f"Unidad ({label.lower()})",
                    options=["days", "weeks", "months", "hours"],
                    format_func=lambda unit: {
                        "days": "Días",
                        "weeks": "Semanas",
                        "months": "Meses",
                        "hours": "Horas",
                    }[unit],
                    key=f"schedule_{prefix}_relative_unit",
                )

            return {
                "mode": "relative",
                "amount": relative_amount,
                "unit": relative_unit,
                "direction": "ago",
            }

        if "schedule_use_period_filter" not in st.session_state:
            st.session_state["schedule_use_period_filter"] = bool(datetime_columns)

        use_period_filter = st.checkbox(
            "Aplicar filtro por columna de fecha",
            key="schedule_use_period_filter",
            disabled=not datetime_columns,
        )
        if use_period_filter:
            with st.expander("Filtro de período"):
                st.session_state.period_column = None
                st.session_state.fecha_base_value = None
                st.session_state.fecha_tope_value = None
                st.session_state.enable_cleanup = False
                st.session_state.cleanup_days_back = 60

                if datetime_columns:
                    period_column = st.selectbox(
                        "Columna de período",
                        options=datetime_columns,
                        key="schedule_period_column_select",
                    )
                    st.session_state.period_column = period_column
                    col_base, col_tope = st.columns(2)
                    with col_base:
                        use_start = st.checkbox("Usar fecha base", key="schedule_use_start")
                        if use_start:
                            st.session_state.fecha_base_value = _render_boundary_config("start", "Fecha base")

                    with col_tope:
                        use_end = st.checkbox("Usar fecha tope", key="schedule_use_end")
                        if use_end:
                            st.session_state.fecha_tope_value = _render_boundary_config("end", "Fecha tope")
                    
                elif not datetime_columns:
                    st.warning("La tabla no tiene columnas de tipo fecha para filtrar período.")

        
        with st.expander("Frecuencia"):
            frequency_mode = st.selectbox(
                "Tipo de programación",
                options=["cron", "interval", "datetime"],
                format_func=lambda x: {
                    "cron": "Calendario",
                    "interval": "Intervalo",
                    "datetime": "Una sola ejecución",
                }[x],
                key="schedule_frequency_mode",
            )

            frequency_payload = {}

            if frequency_mode == "cron":
                cron_template = st.selectbox(
                    "Plantilla cron",
                    options=[
                        "Todos los días a una hora",
                        "Día específico del mes",
                        "Todos los domingos",
                        "Lunes a viernes",
                        "Personalizado",
                    ],
                    key="schedule_cron_template",
                )

                hour = int(st.number_input("Hora (0-23)", min_value=0, max_value=23, step=1, key="schedule_cron_hour"))
                minute = int(st.number_input("Minuto (0-59)", min_value=0, max_value=59, step=1, key="schedule_cron_minute"))

                if cron_template == "Todos los días a una hora":
                    frequency_payload = {"hour": hour, "minute": minute}
                elif cron_template == "Día específico del mes":
                    day = int(st.number_input("Día del mes (1-31)", min_value=1, max_value=31, step=1, key="schedule_cron_day"))
                    frequency_payload = {"day": day, "hour": hour, "minute": minute}
                elif cron_template == "Todos los domingos":
                    frequency_payload = {"day_of_week": "sun", "hour": hour, "minute": minute}
                elif cron_template == "Lunes a viernes":
                    frequency_payload = {"day_of_week": "mon-fri", "hour": hour, "minute": minute}
                else:
                    month = st.text_input("Mes (opcional, ej: 1 o 1,6,12 o */2)", key="schedule_cron_month")
                    day = st.text_input("Día del mes (opcional, ej: 15 o */5)", key="schedule_cron_day_custom")
                    day_of_week = st.text_input("Día de semana (opcional, ej: mon-fri, sun)", key="schedule_cron_dow")
                    frequency_payload = {"hour": hour, "minute": minute}
                    if month.strip():
                        frequency_payload["month"] = month.strip()
                    if day.strip():
                        frequency_payload["day"] = day.strip()
                    if day_of_week.strip():
                        frequency_payload["day_of_week"] = day_of_week.strip()

            elif frequency_mode == "interval":
                if "schedule_interval_every" not in st.session_state:
                    st.session_state["schedule_interval_every"] = 30
                every = int(st.number_input("Cada cuánto", min_value=1, step=1, key="schedule_interval_every"))
                interval_unit = st.selectbox("Unidad", options=["minutes", "hours", "days"], format_func=lambda u: {"minutes": "Minutos", "hours": "Horas", "days": "Días"}[u], key="schedule_interval_unit")
                frequency_payload = {interval_unit: every}

            else:
                run_date = st.date_input("Fecha de ejecución", key="schedule_datetime_date")
                run_time = st.time_input("Hora de ejecución", key="schedule_datetime_time")
                frequency_payload = {
                    "run_date": pd.Timestamp.combine(run_date, run_time).strftime("%Y-%m-%d %H:%M:%S")
                }

            # La limpieza no depende de que existan columnas de fecha: sin columna
            # de período el scheduler hace un borrado total (actualización completa).
            # Por eso el checkbox se muestra siempre.
            if datetime_columns:
                st.caption(
                    "Elimina registros que no coinciden con el staging. "
                    "Si hay filtro de período, limpia solo los unmatched dentro de ese período; "
                    "si no hay filtro de período, limpia todos los unmatched (actualización completa)."
                )
                cleanup_help = (
                    "Con filtro de período limpia los unmatched de ese período; "
                    "sin período, limpia todos los unmatched."
                )
            else:
                st.caption(
                    "Esta tabla no tiene columnas de fecha: la limpieza elimina todos los registros "
                    "del mirror que ya no existan en Netsuite (actualización completa)."
                )
                cleanup_help = (
                    "Sin columna de fecha no hay período: se eliminan todos los registros "
                    "del mirror que no vengan en la carga."
                )

            cleanup_enabled = st.checkbox(
                "Habilitar limpieza de sobrantes",
                key="schedule_enable_cleanup",
                help=cleanup_help,
            )
            st.session_state.enable_cleanup = cleanup_enabled

        
        
        # Build preview JSON AFTER defining all variables
        # Extract cleanup config from session_state
        enable_cleanup = bool(
            st.session_state.get("enable_cleanup", st.session_state.get("schedule_enable_cleanup", False))
        )
        # La columna de corte del cleanup sigue al filtro de período: solo existe
        # cuando el filtro de período está activo y tiene columna seleccionada.
        # Sin filtro de período, la limpieza es un borrado total (sin date_column).
        cleanup_date_column = (
            str(st.session_state.get("period_column") or "").strip()
            if enable_cleanup and use_period_filter and st.session_state.get("period_column")
            else None
        )
        
        # Calculate days_back from the date range configured (fecha_base), or use default
        # Store the original period config for precise calculation in scheduler
        cleanup_days_back = 60
        cleanup_period_config = None
        
        if enable_cleanup and st.session_state.get("fecha_base_value"):
            try:
                fecha_base_dict = st.session_state.fecha_base_value
                if isinstance(fecha_base_dict, dict):
                    mode = fecha_base_dict.get("mode", "").lower()
                    
                    # Handle absolute date
                    if mode == "absolute":
                        fecha_base_str = fecha_base_dict.get("value")
                        if fecha_base_str:
                            fecha_base = pd.to_datetime(fecha_base_str)
                            today = pd.Timestamp.now()
                            days_diff = (today - fecha_base).days
                            cleanup_days_back = max(1, days_diff)
                    
                    # Handle relative date (e.g., 3 months ago) - store original config for precise calculation
                    elif mode == "relative":
                        amount = fecha_base_dict.get("amount", 0)
                        unit = str(fecha_base_dict.get("unit", "")).lower()
                        
                        try:
                            amount = int(amount)
                        except (TypeError, ValueError):
                            amount = 0
                        
                        # Store original config for scheduler to calculate real days using relativedelta
                        cleanup_period_config = {"amount": amount, "unit": unit}
                        
            except Exception as e:
                print(f"Error calculating cleanup_days_back: {e}")
                cleanup_days_back = 60
        
        # Build cleanup_unmatched config with period info for real calendar calculation in scheduler
        cleanup_unmatched_config = {
            "enabled": bool(enable_cleanup),
            "date_column": cleanup_date_column if enable_cleanup else None,
        }
        
        # Include period config for scheduler to calculate real calendar days (if relative date)
        if enable_cleanup and cleanup_period_config:
            cleanup_unmatched_config["period"] = cleanup_period_config
        else:
            # Fallback to approximate days_back for absolute dates or defaults
            cleanup_unmatched_config["days_back"] = int(cleanup_days_back) if enable_cleanup else None
        
        preview_json = {
            "columna_periodo": st.session_state.period_column if use_period_filter and st.session_state.period_column else None,
            "fecha_base": st.session_state.fecha_base_value,
            "fecha_tope": st.session_state.fecha_tope_value,
            "frecuencia": {
                "type": frequency_mode,
                "args": {
                    frequency_mode: frequency_payload,
                },
            },
            "cleanup_unmatched": cleanup_unmatched_config,
        }

        st.divider()
        with st.expander("Preview de la configuración"):
            st.json(preview_json)
            config_text= json.dumps(preview_json, ensure_ascii=False, indent=2)
            st.text_area(
                "JSON serializado (para copiar y pegar)",
                value=config_text,
                height=280,
                disabled=True,
            )

        if st.button("Guardar", key="schedule_save_button"):
           
            try: 
                with LoadingSpinner("Guardando configuración...", overlay=True):
                    save_config_text = json.dumps(preview_json, ensure_ascii=False, indent=2)
                    save_schedule_configuration(table_to_schedule, save_config_text)
        
            except Exception as e:
                st.error(f"Error al guardar la configuración: {e}")

        st.divider()
        with st.expander("Quitar operación de scheduling"):
            st.caption(
                "Elimina la configuración de actualización de la base y quita el índice "
                "de limpieza de la columna de fecha. No borra tablas ni queries."
            )
            remove_confirm = ConfirmDialog(
                "Quitar operación de scheduling",
                (
                    f"Se eliminará la configuración de actualización de '{table_to_schedule}' "
                    "y se quitará el índice de limpieza. No se borran tablas ni queries."
                ),
                key=f"remove_schedule_{table_to_schedule}",
                yes_text="Sí, quitar",
                no_text="Cancelar",
                trigger_label="Quitar operación de scheduling",
            )
            if remove_confirm.show():
                try:
                    with LoadingSpinner("Quitando operación de scheduling...", overlay=True):
                        saved_behavior = nsl.get_update_behavior(table_to_schedule)
                        period_column_read = None
                        if saved_behavior:
                            try:
                                parsed_behavior = json.loads(saved_behavior) if isinstance(saved_behavior, str) else saved_behavior
                                if isinstance(parsed_behavior, dict):
                                    period_column_read = str(
                                        parsed_behavior.get("columna_periodo")
                                        or (parsed_behavior.get("cleanup_unmatched") or {}).get("date_column")
                                        or ""
                                    ).strip()
                            except Exception:
                                period_column_read = None

                        config_message = nsl.clear_update_behavior(table_to_schedule)
                        index_message = nsl.drop_cleanup_indexes(
                            table_to_schedule,
                            period_column_read,
                            user=st.session_state.get("user_email", "QueriesAdmin"),
                        )

                        if isinstance(config_message, str) and config_message.strip().lower().startswith("error"):
                            st.error(config_message)
                        else:
                            st.session_state.schedule_config_loaded = False
                            st.session_state.schedule_loaded_table = None
                            st.success(config_message)
                            st.caption(f"Índice: {index_message}")
                            time.sleep(2)
                            st.rerun()
                except Exception as e:
                    st.error(f"Error al quitar la operación de scheduling: {e}")

    with tab3:
        _render_scheduler_tab()
        _render_schedule_calendar_block()
