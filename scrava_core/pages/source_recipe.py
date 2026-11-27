import hashlib
import inspect
import io
import json
import uuid

import pandas as pd
import streamlit as st

import scrava_core.db.sources as dbs
import scrava_core.recipes.store as recipe_store
import scrava_core.recipes.transform as transform
from scrava_core.ui.widgets import ConfirmDialog, DataTable, LoadingSpinner


PAGE_CONFIG = {
    "id": "core.source_recipe",
    "title": "Receta de Fuente",
    "visible": 0,
    "MinRolAccess": 100,
    "priority": 999,
}

RECIPE_MODE = "v2"

TYPE_LABELS = {"text": "Texto", "number": "Número", "date": "Fecha", "boolean": "Booleano"}
LABEL_TO_TYPE = {label: key for key, label in TYPE_LABELS.items()}

PROMPT_MODE = "Solicitar en cada carga"
CONSTANT_MODE = "Constante"
VARIABLE_MODES = [PROMPT_MODE, CONSTANT_MODE]

DELIMITER_OPTIONS = {
    "Automático": "auto",
    "Coma (,)": ",",
    "Punto y coma (;)": ";",
    "Tabulación": "\t",
    "Pipe (|)": "|",
}
ENCODING_OPTIONS = ["utf-8", "latin-1", "cp1252"]

FILTER_LABELS = {
    "Igual a": "==",
    "Distinto de": "!=",
    "Mayor que": ">",
    "Mayor o igual": ">=",
    "Menor que": "<",
    "Menor o igual": "<=",
    "En lista": "in",
    "No en lista": "not_in",
    "Contiene": "contains",
    "Es vacío": "is_null",
    "No es vacío": "not_null",
}
OPERATOR_LABELS = {value: label for label, value in FILTER_LABELS.items()}

LOOKUP_HOW_OPTIONS = [
    ("Izquierda (left)", "left"),
    ("Interna (inner)", "inner"),
    ("Derecha (right)", "right"),
    ("Completa (outer)", "outer"),
]
LOOKUP_EXCLUDED_TABLES = {"systemregister", "sysdiagrams"}


@st.cache_data(ttl=60, show_spinner=False)
def _lookup_tables() -> dict:
    try:
        tables = dbs.list_tables_with_columns() or {}
    except Exception:  # noqa: BLE001
        return {}
    return {
        str(name): list(columns or [])
        for name, columns in tables.items()
    }


class _StepFailure(Exception):
    """Diferencia el paso que falló al aplicar la transformación."""

    def __init__(self, index: int, label: str, cause: Exception):
        super().__init__(str(cause))
        self.index = index
        self.label = label
        self.cause = cause


def _user_email() -> str:
    return st.session_state.get("user_email") or "desconocido"


def _text(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _flag(value) -> bool:
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    return bool(value)


def _as_bool_text(value) -> bool:
    if isinstance(value, bool):
        return value
    return _text(value).lower() in {"1", "true", "si", "sí", "yes", "on"}


def _is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _coerce_value(kind: str, value):
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if kind == "number":
        try:
            return float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return value
    if kind == "date":
        parsed = pd.to_datetime(value, errors="coerce")
        return None if pd.isna(parsed) else parsed.date()
    if kind == "boolean":
        return _as_bool_text(value)
    return _text(value)


def _target_schema(schema_dict: dict, table_name: str) -> list:
    return transform.target_schema(schema_dict.get(table_name, []))


def _go_back() -> None:
    st.session_state["current_page"] = "Ver Tabla"
    st.rerun()


def _default_input() -> dict:
    return {
        "format": "excel",
        "sheet": None,
        "header": True,
        "header_row": 0,
        "skip_rows": 0,
        "skip_footer": 0,
        "delimiter": ",",
        "encoding": "utf-8",
    }


def _stored_input(config: dict) -> dict:
    stored = config.get("input") if isinstance(config.get("input"), dict) else {}
    return {**_default_input(), **(stored or {})}


def _is_v2_recipe(config: dict) -> bool:
    if int(config.get("version") or 0) >= 2:
        return True
    return any(key in config for key in ("variables", "steps", "mapping"))


def _draft_token(table_name: str, record: dict | None) -> str:
    if not record:
        return f"{table_name}_nueva"
    return f"{table_name}_{record['version']}_{record['updated_at']}"


def _signature(payload) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:24]


def _sheet_names(raw_bytes: bytes) -> list:
    try:
        with pd.ExcelFile(io.BytesIO(raw_bytes)) as workbook:
            return list(workbook.sheet_names)
    except Exception:  # noqa: BLE001
        return []


def _parse_param(value: str):
    text = _text(value)
    try:
        return json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return text


def _param_text(value) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _render_header(table_name: str, record: dict | None) -> None:
    st.title(f"Receta de ingesta: {table_name}")
    st.caption(
        "Configurá cómo transformar el archivo del proveedor. "
        "La receta se aplica sola en cada carga desde Ver Tabla."
    )

    if record:
        with st.container(border=True):
            mode_label = "Pasos y mapeo"
            st.markdown(f"**Receta activa v{record['version']}** · {mode_label}")
            st.caption(
                f"Creada por {record['created_by']} el {record['created_at']} · "
                f"última modificación por {record['updated_by']} el {record['updated_at']}"
            )


def _render_history(table_name: str, record: dict, user_email: str) -> None:
    history = recipe_store.list_history(table_name)
    if not history:
        return

    with st.expander("Historial de versiones"):
        frame = pd.DataFrame(history)[["version", "action", "user_email", "created_at", "note"]]
        frame.columns = ["Versión", "Acción", "Usuario", "Fecha", "Comentario"]
        DataTable(
            frame,
            edition_enabled=False,
            num_rows="fixed",
            key=f"history_{table_name}",
        )

        versions = sorted({row["version"] for row in history}, reverse=True)
        selected = st.selectbox("Ver versión", versions, key=f"history_version_{table_name}")
        if st.button("Ver JSON de la versión", key=f"history_json_{table_name}"):
            snapshot = recipe_store.get_version(table_name, selected)
            if snapshot:
                st.json(snapshot["config"])

        restore = ConfirmDialog(
            f"Restaurar versión {selected}",
            "Se guardará como una versión nueva. No se pierde el historial.",
            key=f"restore_{table_name}_{selected}",
        )
        if st.button("Restaurar versión", key=f"restore_btn_{table_name}"):
            restore.open()
        if restore.show():
            result = recipe_store.restore_version(
                table_name,
                selected,
                user_email,
                expected_version=record["version"],
            )
            if result.ok:
                try:
                    restored = recipe_store.get_recipe(table_name)
                    if restored:
                        transform.write_recipe_script(
                            table_name,
                            transform.render_python(restored["config"]),
                            version=restored["version"],
                            user=user_email,
                        )
                except Exception:  # noqa: BLE001
                    pass
                st.success(result.message)
                st.rerun()
            else:
                st.error(result.message)


def _render_actions(table_name: str, record: dict, user_email: str) -> None:
    delete = ConfirmDialog(
        "Eliminar receta",
        "La fuente dejará de aplicar la transformación. El historial se conserva.",
        key=f"delete_recipe_{table_name}",
    )

    if st.button("Eliminar receta", key=f"delete_btn_{table_name}"):
        delete.open()

    if delete.show():
        result = recipe_store.delete_recipe(table_name, user_email)
        if result.ok:
            try:
                transform.delete_recipe_script(table_name)
            except Exception:  # noqa: BLE001
                pass
            st.success("Receta eliminada.")
            st.rerun()
        else:
            st.error(result.message)


def _render_sample_uploader(table_name: str) -> tuple:
    state_key = f"recipe_sample_{table_name}"
    signature_key = f"{state_key}_signature"
    bytes_key = f"{state_key}_bytes"
    name_key = f"{state_key}_name"

    sample = st.file_uploader(
        "Archivo de ejemplo del proveedor",
        type=["xlsx", "csv"],
        key=state_key,
    )
    if sample is not None:
        content = sample.getvalue()
        signature = hashlib.sha256(content).hexdigest()[:12]
        if st.session_state.get(signature_key) != signature:
            st.session_state[signature_key] = signature
            st.session_state[bytes_key] = content
            st.session_state[name_key] = sample.name

    sample_bytes = st.session_state.get(bytes_key)
    sample_name = st.session_state.get(name_key, "")
    if sample_bytes:
        st.caption(f"Ejemplo cargado: {sample_name} ({len(sample_bytes) // 1024} KB)")
    return sample_bytes, sample_name


def _render_input_stage(config: dict, sample_bytes: bytes | None, sample_name: str, token: str):
    stored = _stored_input(config)

    detected_format = None
    lower_name = (sample_name or "").lower()
    if lower_name.endswith(".csv"):
        detected_format = "csv"
    elif lower_name.endswith(".xlsx"):
        detected_format = "excel"
    current_format = detected_format or ("csv" if stored.get("format") == "csv" else "excel")

    st.markdown("**Archivo del proveedor**")
    col_format, col_second, col_third = st.columns(3)
    format_label = col_format.selectbox(
        "Formato",
        ["Excel", "CSV"],
        index=0 if current_format == "excel" else 1,
        key=f"input_format_{token}",
    )
    input_config = {**_default_input(), **stored, "format": "csv" if format_label == "CSV" else "excel"}

    if input_config["format"] == "csv":
        delimiter_value = _text(input_config.get("delimiter")) or ","
        delimiter_index = next(
            (
                index
                for index, value in enumerate(DELIMITER_OPTIONS.values())
                if value == delimiter_value
            ),
            0,
        )
        delimiter_label = col_second.selectbox(
            "Separador",
            list(DELIMITER_OPTIONS),
            index=delimiter_index,
            key=f"input_delimiter_{token}",
        )
        input_config["delimiter"] = DELIMITER_OPTIONS[delimiter_label]

        encoding_value = input_config.get("encoding") or "utf-8"
        encoding_index = (
            ENCODING_OPTIONS.index(encoding_value) if encoding_value in ENCODING_OPTIONS else 0
        )
        input_config["encoding"] = col_third.selectbox(
            "Codificación",
            ENCODING_OPTIONS,
            index=encoding_index,
            key=f"input_encoding_{token}",
        )
        input_config["sheet"] = None
    else:
        input_config["delimiter"] = ","
        input_config["encoding"] = "utf-8"
        sheets = _sheet_names(sample_bytes) if sample_bytes else []
        sample_tag = hashlib.sha256(sample_bytes).hexdigest()[:8] if sample_bytes else "sin_archivo"
        if sheets:
            current_sheet = input_config.get("sheet")
            sheet_index = sheets.index(current_sheet) if current_sheet in sheets else 0
            input_config["sheet"] = col_second.selectbox(
                "Hoja",
                sheets,
                index=sheet_index,
                key=f"input_sheet_{token}_{sample_tag}",
            )
        else:
            sheet_value = col_second.text_input(
                "Hoja (vacío = primera)",
                value=str(input_config.get("sheet") or ""),
                key=f"input_sheet_text_{token}",
            ).strip()
            input_config["sheet"] = sheet_value or None

    header_col, _, _ = st.columns(3)
    header = header_col.checkbox(
        "El archivo tiene encabezado",
        value=_flag(input_config.get("header", True)),
        key=f"input_header_flag_{token}",
    )
    input_config["header"] = bool(header)

    col_header, col_skip_top, col_skip_bottom = st.columns(3)
    if header:
        input_config["header_row"] = int(
            col_header.number_input(
                "Fila del encabezado",
                min_value=1,
                value=int(input_config.get("header_row") or 0) + 1,
                step=1,
                key=f"input_header_row_{token}",
            )
        ) - 1
    else:
        input_config["header_row"] = 0

    input_config["skip_rows"] = int(
        col_skip_top.number_input(
            "Filas a saltear al inicio",
            min_value=0,
            value=int(input_config.get("skip_rows") or 0),
            step=1,
            key=f"input_skip_rows_{token}",
        )
    )
    input_config["skip_footer"] = int(
        col_skip_bottom.number_input(
            "Filas a saltear al final",
            min_value=0,
            value=int(input_config.get("skip_footer") or 0),
            step=1,
            key=f"input_skip_footer_{token}",
        )
    )

    raw = None
    if sample_bytes:
        try:
            raw = transform.read_input(sample_bytes, input_config)
        except Exception as exc:  # noqa: BLE001
            st.error(f"No se pudo leer el archivo: {exc}")
        else:
            st.caption(f"Archivo leído: {len(raw)} filas, {len(raw.columns)} columnas.")
            DataTable(
                raw.head(8),
                edition_enabled=False,
                num_rows="fixed",
                key=f"input_raw_{token}",
            )
    else:
        st.info("Subí un archivo de ejemplo para comprobar la lectura.")

    return input_config, raw


def _variable_rows_from_config(config: dict) -> list:
    rows = []
    for item in config.get("variables") or []:
        kind = item.get("type") if item.get("type") in TYPE_LABELS else "text"
        rows.append(
            {
                "id": uuid.uuid4().hex[:8],
                "name": "" if item.get("name") is None else str(item.get("name")),
                "label": "" if item.get("label") is None else str(item.get("label")),
                "type": kind,
                "last_type": kind,
                "revision": 0,
                "mode": "constant" if item.get("mode") == "constant" else "prompt",
                "required": bool(item.get("required")),
                "value": item.get("value"),
            }
        )
    return rows


def _render_variable_value_widget(row: dict, key: str):
    """Widget de valor adaptado al tipo de la variable."""
    kind = row.get("type") if row.get("type") in TYPE_LABELS else "text"
    value = row.get("value")
    revision = int(row.get("revision") or 0)
    widget_key = f"{key}_{kind}_{revision}"

    if kind == "number":
        number = None
        if not _is_blank(value):
            try:
                number = float(str(value).replace(",", "."))
            except (TypeError, ValueError):
                number = None
        return st.number_input(
            "Valor",
            value=number,
            step=1.0,
            key=widget_key,
            label_visibility="collapsed",
            placeholder="Valor",
        )

    if kind == "date":
        parsed = None
        if not _is_blank(value):
            if isinstance(value, str):
                try:
                    parsed = pd.to_datetime(value, errors="coerce")
                except (TypeError, ValueError):
                    parsed = None
            elif hasattr(value, "year") and hasattr(value, "month"):
                parsed = pd.Timestamp(value)
        default = None if parsed is None or pd.isna(parsed) else parsed.date()
        return st.date_input(
            "Valor",
            value=default,
            key=widget_key,
            label_visibility="collapsed",
        )

    if kind == "boolean":
        return st.checkbox(
            "Valor",
            value=_as_bool_text(value),
            key=widget_key,
            label_visibility="collapsed",
        )

    return st.text_input(
        "Valor",
        value="" if _is_blank(value) else str(value),
        key=widget_key,
        label_visibility="collapsed",
        placeholder="Valor",
    )


def _render_variables_stage(config: dict, token: str) -> list:
    st.markdown("**Variables de la receta**")
    st.caption(
        "Definí las variables que usa la transformación. Las de modo "
        "'Solicitar en cada carga' se piden al abrir la receta; las constantes "
        "se guardan con su valor. Marcá 'Requerida' para bloquear la carga si "
        "la variable solicitada queda vacía."
    )

    rows_key = f"variables_rows_{token}"
    if rows_key not in st.session_state:
        st.session_state[rows_key] = _variable_rows_from_config(config)
    rows = st.session_state[rows_key]

    widths = [2, 2, 1.6, 1.8, 0.9, 2, 0.35]
    if rows:
        headers = st.columns(widths)
        for column, label in zip(
            headers,
            ["Nombre", "Etiqueta", "Tipo", "Modo", "Requerida", "Valor", " "],
        ):
            column.caption(label)

    type_labels = list(TYPE_LABELS.values())
    for row in list(rows):
        columns = st.columns(widths)
        row["name"] = columns[0].text_input(
            "Nombre",
            value=row.get("name", ""),
            key=f"{rows_key}_{row['id']}_name",
            label_visibility="collapsed",
            placeholder="Nombre",
        )
        row["label"] = columns[1].text_input(
            "Etiqueta",
            value=row.get("label", ""),
            key=f"{rows_key}_{row['id']}_label",
            label_visibility="collapsed",
            placeholder="Etiqueta",
        )

        current_type = TYPE_LABELS.get(row.get("type") or "text", "Texto")
        row["type"] = LABEL_TO_TYPE.get(
            columns[2].selectbox(
                "Tipo",
                type_labels,
                index=type_labels.index(current_type),
                key=f"{rows_key}_{row['id']}_type",
                label_visibility="collapsed",
            ),
            "text",
        )
        if row.get("last_type") != row["type"]:
            row["revision"] = int(row.get("revision") or 0) + 1
            row["last_type"] = row["type"]

        current_mode = CONSTANT_MODE if row.get("mode") == "constant" else PROMPT_MODE
        selected_mode = columns[3].selectbox(
            "Modo",
            VARIABLE_MODES,
            index=VARIABLE_MODES.index(current_mode),
            key=f"{rows_key}_{row['id']}_mode",
            label_visibility="collapsed",
        )
        row["mode"] = "constant" if selected_mode == CONSTANT_MODE else "prompt"

        row["required"] = columns[4].checkbox(
            "Requerida",
            value=bool(row.get("required")),
            key=f"{rows_key}_{row['id']}_required",
            label_visibility="collapsed",
        )
        row["value"] = _render_variable_value_widget(
            row, f"{rows_key}_{row['id']}_value"
        )

        if columns[6].button(
            "✕",
            key=f"{rows_key}_{row['id']}_delete",
            help="Quitar esta variable",
        ):
            rows.remove(row)
            st.rerun()

    if st.button("+ Agregar variable", key=f"{rows_key}_add"):
        rows.append(
            {
                "id": uuid.uuid4().hex[:8],
                "name": "",
                "label": "",
                "type": "text",
                "last_type": "text",
                "revision": 0,
                "mode": "prompt",
                "required": False,
                "value": None,
            }
        )
        st.rerun()

    variables = []
    seen = set()
    duplicates = []
    names_with_spaces = []
    for row in rows:
        name = _text(row.get("name"))
        if not name:
            continue
        if name in seen:
            duplicates.append(name)
            continue
        seen.add(name)
        if any(character.isspace() for character in name):
            names_with_spaces.append(name)

        kind = row.get("type") if row.get("type") in TYPE_LABELS else "text"
        spec = {
            "name": name,
            "label": _text(row.get("label")) or name,
            "type": kind,
            "mode": "constant" if row.get("mode") == "constant" else "prompt",
            "required": bool(row.get("required")),
        }
        value = _coerce_value(kind, row.get("value"))
        if value is not None:
            spec["value"] = value
        variables.append(spec)

    if duplicates:
        st.error(
            "Hay nombres de variable repetidos: "
            + ", ".join(sorted(set(duplicates)))
            + ". Se guarda solo la primera."
        )
    if names_with_spaces:
        st.warning(
            "Estos nombres tienen espacios y no se pueden usar en fórmulas: "
            + ", ".join(names_with_spaces)
            + ". Usalos con {{Nombre}} en los parámetros de los pasos."
        )
    return variables


def _render_variable_values(variables: list, token: str) -> dict:
    prompts = [item for item in variables if item.get("mode") == "prompt"]
    values = {}
    for item in variables:
        if item.get("mode") != "prompt":
            values[item["name"]] = item.get("value")

    if not prompts:
        return values

    with st.container(border=True):
        st.markdown("**Valores para esta carga**")
        st.caption(
            "Solo se piden las variables de modo 'Solicitar en cada carga'. "
            "Estos valores no se guardan en la receta."
        )
        for item in prompts:
            name = item["name"]
            kind = item.get("type", "text")
            label = item.get("label") or name
            default = item.get("value")
            required = bool(item.get("required"))
            widget_key = f"variable_value_{token}_{name}_{kind}"
            if kind == "number":
                default_number = None
                if default not in (None, ""):
                    try:
                        default_number = float(default)
                    except (TypeError, ValueError):
                        default_number = None if required else 0.0
                elif not required:
                    default_number = 0.0
                values[name] = st.number_input(
                    label,
                    value=default_number,
                    key=widget_key,
                    placeholder="Obligatorio" if required and default_number is None else None,
                )
            elif kind == "date":
                parsed = pd.to_datetime(default, errors="coerce") if default not in (None, "") else None
                default_date = None if parsed is None or pd.isna(parsed) else parsed.date()
                values[name] = st.date_input(label, value=default_date, key=widget_key)
            elif kind == "boolean":
                values[name] = st.checkbox(label, value=_as_bool_text(default), key=widget_key)
            else:
                default_text = "" if default is None else str(default)
                values[name] = st.text_input(
                    label,
                    value=default_text,
                    key=widget_key,
                    placeholder="Obligatorio" if required and not default_text else None,
                )

        missing = [
            item.get("label") or item["name"]
            for item in prompts
            if item.get("required") and _is_blank(values.get(item["name"]))
        ]
        if missing:
            st.warning(
                "Completá las variables obligatorias para continuar: "
                + ", ".join(missing)
            )
    return values


def _operation_kind(operation: dict) -> str:
    raw = f"{operation.get('id') or ''} {operation.get('label') or ''}".lower()
    if any(
        token in raw
        for token in ("latest_period", "periodo mas reciente", "periodo más reciente")
    ):
        return "latest_period"
    if any(token in raw for token in ("unpivot", "despivot", "melt")):
        return "unpivot"
    if any(token in raw for token in ("calculated", "calculad", "expr")):
        return "calculated"
    if any(token in raw for token in ("rename", "renombr")):
        return "rename"
    if any(token in raw for token in ("cast", "tipo", "convert")):
        return "cast"
    if any(token in raw for token in ("select", "seleccion")):
        return "select"
    if any(token in raw for token in ("filter", "filtr")):
        return "filter"
    if any(token in raw for token in ("empty", "vacia", "vacía", "drop_na")) and any(
        token in raw for token in ("row", "fila")
    ):
        return "drop_empty"
    if any(token in raw for token in ("head", "top", "inicio", "superior")):
        return "skip_top"
    if any(token in raw for token in ("tail", "bottom", "final", "inferior")):
        return "skip_bottom"
    return ""


TYPE_SELECT_OPTIONS = [
    ("Texto", "text"),
    ("Número", "number"),
    ("Fecha", "date"),
    ("Booleano", "boolean"),
]
TYPE_SELECT_OPTIONAL_OPTIONS = [("Automático", "")] + TYPE_SELECT_OPTIONS
FILTER_SELECT_OPTIONS = list(FILTER_LABELS.items())
FILTER_VALUE_OPERATORS = {">", ">=", "<", "<="}
NULL_FILTER_OPERATORS = {"is_null", "not_null"}
AGGREGATION_OPTIONS = [
    ("Suma", "sum"),
    ("Promedio", "mean"),
    ("Cantidad", "count"),
    ("Mínimo", "min"),
    ("Máximo", "max"),
    ("Mediana", "median"),
    ("Primera", "first"),
    ("Última", "last"),
    ("Valores únicos", "nunique"),
]
SEPARATOR_OPTIONS = [
    ("Coma (,)", ","),
    ("Punto y coma (;)", ";"),
    ("Pipe (|)", "|"),
    ("Guion (-)", "-"),
    ("Espacio", " "),
]
FORMULA_HELP = (
    "Funciones disponibles: round, concat, upper, lower, strip, replace, "
    "coalesce, date_serial, year, month, day, if_else, int, float."
)
DROP_EMPTY_OPTIONS = [
    ("Completamente vacías", "all"),
    ("Con algún valor vacío", "any"),
]
DROP_ROWS_MODE_OPTIONS = [
    ("Por rango", "range"),
    ("Por posición", "positions"),
]
UNPIVOT_MODE_OPTIONS = [
    ("Columnas específicas", "columns"),
    ("Por patrón", "pattern"),
]
CONDITIONAL_MODE_OPTIONS = [
    ("Fórmula", "formula"),
    ("Regla por columna", "rule"),
]
KEEP_OPTIONS = [
    ("Primera", "first"),
    ("Última", "last"),
    ("Quitar todas", False),
]
ASCENDING_OPTIONS = [
    ("Ascendente", True),
    ("Descendente", False),
]
NA_POSITION_OPTIONS = [
    ("Primero", "first"),
    ("Último", "last"),
]
FILL_METHOD_OPTIONS = [
    ("Valor", "value"),
    ("Arrastrar hacia abajo", "ffill"),
    ("Arrastrar hacia arriba", "bfill"),
    ("Promedio", "mean"),
    ("Mediana", "median"),
    ("Moda", "mode"),
]
REORDER_POSITION_OPTIONS = [
    ("Al inicio", "first"),
    ("Al final", "last"),
]
ACTION_OPTIONS = [
    ("Conservar", "keep"),
    ("Quitar", "drop"),
]


STEP_FIELDS = {
    "drop_empty_rows": [
        {
            "name": "how",
            "label": "Filas a quitar",
            "widget": "select",
            "options": DROP_EMPTY_OPTIONS,
            "default": "all",
        },
    ],
    "drop_rows": [
        {
            "name": "mode",
            "label": "Modo",
            "widget": "select",
            "options": DROP_ROWS_MODE_OPTIONS,
            "default": "range",
            "save": False,
        },
        {
            "name": "start",
            "label": "Fila inicial (0 = primera)",
            "widget": "number",
            "default": 0,
            "min": 0,
            "visible_if": {"name": "mode", "equals": "range"},
        },
        {
            "name": "count",
            "label": "Cantidad de filas",
            "widget": "number",
            "default": 1,
            "min": 0,
            "visible_if": {"name": "mode", "equals": "range"},
        },
        {
            "name": "rows",
            "label": "Posiciones",
            "widget": "text",
            "default": "",
            "parse": "int_list",
            "help": "Índices 0-based separados por coma.",
            "visible_if": {"name": "mode", "equals": "positions"},
        },
    ],
    "skip_top_rows": [
        {
            "name": "rows",
            "label": "Cantidad de filas",
            "widget": "number",
            "default": 1,
            "min": 0,
        },
    ],
    "skip_bottom_rows": [
        {
            "name": "rows",
            "label": "Cantidad de filas",
            "widget": "number",
            "default": 1,
            "min": 0,
        },
    ],
    "filter_rows": [
        {
            "name": "column",
            "label": "Columna",
            "widget": "column",
            "default": "",
        },
        {
            "name": "operator",
            "label": "Operador",
            "widget": "select",
            "options": FILTER_SELECT_OPTIONS,
            "default": "==",
        },
        {
            "name": "value",
            "label": "Valor",
            "widget": "filter_value",
            "default": "",
            "help": "Para 'En lista' o 'No en lista', separá los valores con coma.",
            "visible_if": {"name": "operator", "not_in": sorted(NULL_FILTER_OPERATORS)},
        },
    ],
    "sort_rows": [
        {
            "name": "columns",
            "label": "Columnas",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "ascending",
            "label": "Orden",
            "widget": "select",
            "options": ASCENDING_OPTIONS,
            "default": True,
        },
        {
            "name": "na_position",
            "label": "Vacíos",
            "widget": "select",
            "options": NA_POSITION_OPTIONS,
            "default": "last",
        },
    ],
    "drop_duplicates": [
        {
            "name": "columns",
            "label": "Columnas (vacío = todas)",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "keep",
            "label": "Conservar",
            "widget": "select",
            "options": KEEP_OPTIONS,
            "default": "first",
        },
    ],
    "fill_missing": [
        {
            "name": "columns",
            "label": "Columnas (vacío = todas)",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "method",
            "label": "Método",
            "widget": "select",
            "options": FILL_METHOD_OPTIONS,
            "default": "value",
        },
        {
            "name": "value",
            "label": "Valor para rellenar",
            "widget": "text",
            "default": "",
            "visible_if": {"name": "method", "equals": "value"},
        },
    ],
    "group_by": [
        {
            "name": "by",
            "label": "Agrupar por",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "aggregations",
            "label": "Agregaciones",
            "widget": "aggregations",
            "default": [],
            "help": "Cada fila agrega una columna calculada al resultado.",
        },
        {
            "name": "dropna",
            "label": "Descartar grupos con valores vacíos",
            "widget": "checkbox",
            "default": True,
        },
    ],
    "select_columns": [
        {
            "name": "columns",
            "label": "Columnas a conservar",
            "widget": "columns",
            "default": [],
        },
    ],
    "remove_columns": [
        {
            "name": "columns",
            "label": "Columnas a quitar",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "ignore_missing",
            "label": "Ignorar columnas inexistentes",
            "widget": "checkbox",
            "default": False,
        },
    ],
    "reorder_columns": [
        {
            "name": "columns",
            "label": "Columnas a mover",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "position",
            "label": "Posición",
            "widget": "select",
            "options": REORDER_POSITION_OPTIONS,
            "default": "first",
        },
    ],
    "rename_columns": [
        {
            "name": "old",
            "label": "Columna a renombrar",
            "widget": "column",
            "default": "",
        },
        {
            "name": "new",
            "label": "Nombre nuevo",
            "widget": "text",
            "default": "",
        },
    ],
    "duplicate_column": [
        {
            "name": "source",
            "label": "Columna a copiar",
            "widget": "column",
            "default": "",
        },
        {
            "name": "target",
            "label": "Nombre de la copia",
            "widget": "text",
            "default": "",
        },
        {
            "name": "position",
            "label": "Posición (opcional)",
            "widget": "number",
            "default": None,
            "min": 0,
            "optional": True,
            "omit_blank": True,
        },
        {
            "name": "overwrite",
            "label": "Sobrescribir si ya existe",
            "widget": "checkbox",
            "default": False,
        },
    ],
    "split_column": [
        {
            "name": "column",
            "label": "Columna a separar",
            "widget": "column",
            "default": "",
        },
        {
            "name": "separator",
            "label": "Separador",
            "widget": "choice_text",
            "options": SEPARATOR_OPTIONS,
            "default": ",",
            "other_label": "Otro separador",
        },
        {
            "name": "into",
            "label": "Nombres separados por coma",
            "widget": "text",
            "default": "",
            "parse": "text_list",
        },
        {
            "name": "regex",
            "label": "El separador es una expresión regular",
            "widget": "checkbox",
            "default": False,
        },
        {
            "name": "limit",
            "label": "Cantidad máxima de divisiones",
            "widget": "number",
            "default": -1,
            "min": -1,
        },
        {
            "name": "drop",
            "label": "Quitar la columna original",
            "widget": "checkbox",
            "default": True,
        },
    ],
    "merge_columns": [
        {
            "name": "columns",
            "label": "Columnas a unir",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "target",
            "label": "Nombre de la columna combinada",
            "widget": "text",
            "default": "",
        },
        {
            "name": "separator",
            "label": "Separador",
            "widget": "choice_text",
            "options": SEPARATOR_OPTIONS,
            "default": " ",
            "other_label": "Otro separador",
        },
        {
            "name": "skip_empty",
            "label": "Omitir valores vacíos",
            "widget": "checkbox",
            "default": True,
        },
        {
            "name": "drop",
            "label": "Quitar las columnas originales",
            "widget": "checkbox",
            "default": True,
        },
    ],
    "format_text": [
        {
            "name": "columns",
            "label": "Columnas a limpiar",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "trim",
            "label": "Quitar espacios",
            "widget": "checkbox",
            "default": True,
        },
        {
            "name": "upper",
            "label": "Mayúsculas",
            "widget": "checkbox",
            "default": False,
        },
        {
            "name": "lower",
            "label": "Minúsculas",
            "widget": "checkbox",
            "default": False,
        },
    ],
    "round_column": [
        {
            "name": "columns",
            "label": "Columnas a redondear",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "decimals",
            "label": "Cantidad de decimales",
            "widget": "number",
            "default": 2,
            "min": 0,
            "max": 10,
        },
    ],
    "change_type": [
        {
            "name": "columns",
            "label": "Columnas",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "type",
            "label": "Tipo",
            "widget": "select",
            "options": TYPE_SELECT_OPTIONS,
            "default": "text",
        },
        {
            "name": "thousands",
            "label": "Separador de miles",
            "widget": "text",
            "default": "",
            "omit_blank": True,
            "visible_if": {"name": "type", "equals": "number"},
        },
        {
            "name": "decimal",
            "label": "Separador decimal",
            "widget": "text",
            "default": ".",
            "visible_if": {"name": "type", "equals": "number"},
        },
        {
            "name": "format",
            "label": "Formato de fecha",
            "widget": "text",
            "default": "",
            "placeholder": "%d/%m/%Y",
            "omit_blank": True,
            "visible_if": {"name": "type", "equals": "date"},
        },
        {
            "name": "dayfirst",
            "label": "Interpretar fechas como día/mes/año",
            "widget": "checkbox",
            "default": True,
            "visible_if": {"name": "type", "equals": "date"},
        },
    ],
    "cast_column": [
        {
            "name": "column",
            "label": "Columna",
            "widget": "column",
            "default": "",
        },
        {
            "name": "type",
            "label": "Tipo",
            "widget": "select",
            "options": TYPE_SELECT_OPTIONS,
            "default": "text",
        },
        {
            "name": "thousands",
            "label": "Separador de miles",
            "widget": "text",
            "default": "",
            "omit_blank": True,
            "visible_if": {"name": "type", "equals": "number"},
        },
        {
            "name": "decimal",
            "label": "Separador decimal",
            "widget": "text",
            "default": ".",
            "visible_if": {"name": "type", "equals": "number"},
        },
        {
            "name": "format",
            "label": "Formato de fecha",
            "widget": "text",
            "default": "",
            "placeholder": "%d/%m/%Y",
            "omit_blank": True,
            "visible_if": {"name": "type", "equals": "date"},
        },
        {
            "name": "dayfirst",
            "label": "Interpretar fechas como día/mes/año",
            "widget": "checkbox",
            "default": True,
            "visible_if": {"name": "type", "equals": "date"},
        },
    ],
    "replace_values": [
        {
            "name": "columns",
            "label": "Columnas",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "replacements",
            "label": "Reemplazos",
            "widget": "replacements",
            "default": {},
            "help": (
                "Cada fila reemplaza 'Desde' por 'Hasta'. Agregá filas con "
                "'+ Agregar reemplazo'."
            ),
        },
        {
            "name": "null_value",
            "label": "Reemplazar vacíos (nulos) con",
            "widget": "text",
            "default": "",
            "omit_blank": True,
            "help": (
                "Opcional. Se aplica después de los reemplazos de la grilla. "
                "Ejemplo: SIN DATO."
            ),
        },
        {
            "name": "regex",
            "label": "Usar expresiones regulares",
            "widget": "checkbox",
            "default": False,
        },
        {
            "name": "trim",
            "label": "Ignorar espacios al inicio/fin",
            "widget": "checkbox",
            "default": True,
            "help": (
                "Si el archivo trae espacios alrededor de los valores "
                "(típico en archivos separados por pipe), activá esta opción "
                "para que 'Audio-Video' coincida con ' Audio-Video '."
            ),
        },
        {
            "name": "ignore_case",
            "label": "Ignorar mayúsculas/minúsculas",
            "widget": "checkbox",
            "default": False,
        },
    ],
    "keep_max_value": [
        {
            "name": "column",
            "label": "Columna con el mayor valor",
            "widget": "column",
            "default": "",
            "help": (
                "Conserva solo las filas donde esta columna tiene su valor "
                "máximo. Ejemplo: IsoYearWeek para quedarte con la última "
                "semana."
            ),
        },
    ],
    "columns_by_position": [
        {
            "name": "start",
            "label": "Desde la posición (1 = primera)",
            "widget": "number",
            "default": 1,
            "min": 1,
        },
        {
            "name": "end",
            "label": "Hasta la posición (-1 = última, -2 = anteúltima)",
            "widget": "number",
            "default": -1,
            "help": (
                "El rango incluye las dos puntas. Para quitar desde la tercera "
                "hasta la anteúltima usá: desde 3, hasta -2."
            ),
        },
        {
            "name": "action",
            "label": "Acción",
            "widget": "select",
            "options": [("Quitar", "remove"), ("Conservar", "keep")],
            "default": "remove",
        },
    ],
    "columns_by_pattern": [
        {
            "name": "pattern",
            "label": "Patrón",
            "widget": "text",
            "default": "",
        },
        {
            "name": "action",
            "label": "Acción",
            "widget": "select",
            "options": ACTION_OPTIONS,
            "default": "keep",
        },
        {
            "name": "regex",
            "label": "El patrón es una expresión regular",
            "widget": "checkbox",
            "default": True,
        },
        {
            "name": "case",
            "label": "Distinguir mayúsculas y minúsculas",
            "widget": "checkbox",
            "default": False,
        },
    ],
    "promote_header": [
        {
            "name": "row",
            "label": "Fila a usar como encabezado (0 = primera)",
            "widget": "number",
            "default": 0,
            "min": 0,
        },
        {
            "name": "clean",
            "label": "Limpiar nombres de columnas",
            "widget": "checkbox",
            "default": True,
        },
        {
            "name": "drop_rows",
            "label": "Descartar filas anteriores",
            "widget": "checkbox",
            "default": True,
        },
    ],
    "unpivot": [
        {
            "name": "mode",
            "label": "Modo",
            "widget": "select",
            "options": UNPIVOT_MODE_OPTIONS,
            "default": "columns",
            "save": False,
        },
        {
            "name": "id_vars",
            "label": "Columnas fijas",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "value_vars",
            "label": "Columnas a despivotar",
            "widget": "columns",
            "default": [],
            "visible_if": {"name": "mode", "equals": "columns"},
        },
        {
            "name": "pattern",
            "label": "Patrón de columnas",
            "widget": "text",
            "default": "",
            "visible_if": {"name": "mode", "equals": "pattern"},
        },
        {
            "name": "var_name",
            "label": "Nombre columna variable",
            "widget": "text",
            "default": "variable",
        },
        {
            "name": "value_name",
            "label": "Nombre columna valor",
            "widget": "text",
            "default": "valor",
        },
        {
            "name": "drop_empty",
            "label": "Quitar valores vacíos",
            "widget": "checkbox",
            "default": False,
        },
    ],
    "pivot_table": [
        {
            "name": "index",
            "label": "Filas (índice)",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "columns",
            "label": "Columnas a pivotar (opcional)",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "values",
            "label": "Valores",
            "widget": "columns",
            "default": [],
        },
        {
            "name": "aggfunc",
            "label": "Función",
            "widget": "select",
            "options": AGGREGATION_OPTIONS,
            "default": "sum",
        },
        {
            "name": "fill_value",
            "label": "Valor para vacíos",
            "widget": "text",
            "default": "",
            "omit_blank": True,
        },
        {
            "name": "dropna",
            "label": "Descartar columnas completamente vacías",
            "widget": "checkbox",
            "default": True,
        },
    ],
    "transpose": [
        {
            "name": "index_name",
            "label": "Nombre de la columna de campos",
            "widget": "text",
            "default": "campo",
        },
    ],
    "append_sheets": [
        {
            "name": "sheets",
            "label": "Hojas a adjuntar",
            "widget": "sheets",
            "default": [],
            "help": "Se listan las hojas del Excel de ejemplo.",
        },
        {
            "name": "source_column",
            "label": "Columna de origen",
            "widget": "text",
            "default": "Origen",
        },
        {
            "name": "header_row",
            "label": "Fila del encabezado (0 = primera)",
            "widget": "number",
            "default": 0,
            "min": 0,
        },
        {
            "name": "promote_header_row",
            "label": "Fila a promover como encabezado (opcional)",
            "widget": "number",
            "default": None,
            "min": 0,
            "optional": True,
            "omit_blank": True,
        },
        {
            "name": "skip_rows",
            "label": "Filas a saltear al inicio",
            "widget": "number",
            "default": 0,
            "min": 0,
        },
        {
            "name": "skip_footer",
            "label": "Filas a saltear al final",
            "widget": "number",
            "default": 0,
            "min": 0,
        },
        {
            "name": "columns_pattern",
            "label": "Patrón de columnas a conservar",
            "widget": "text",
            "default": "",
            "omit_blank": True,
        },
        {
            "name": "include_current",
            "label": "Incluir los datos actuales",
            "widget": "checkbox",
            "default": False,
        },
    ],
    "merge_table": [
        {
            "name": "table",
            "label": "Tabla de AdditionalSources",
            "widget": "lookup_table",
            "default": "",
        },
        {
            "name": "columns",
            "label": "Columnas a traer (vacío = todas)",
            "widget": "lookup_columns",
            "default": [],
        },
        {
            "name": "left_on",
            "label": "Columna de la receta",
            "widget": "column",
            "default": "",
        },
        {
            "name": "right_on",
            "label": "Columna de la tabla",
            "widget": "lookup_right_on",
            "default": "",
        },
        {
            "name": "how",
            "label": "Tipo de combinación",
            "widget": "select",
            "options": LOOKUP_HOW_OPTIONS,
            "default": "left",
        },
        {
            "name": "filters",
            "label": "Filtros de la consulta (opcional)",
            "widget": "lookup_filters",
            "default": [],
            "omit_blank": True,
            "help": (
                "Una fila por filtro. Para 'En lista' o 'No en lista', "
                "separá los valores con coma."
            ),
        },
        {
            "name": "drop_right_on",
            "label": "Quitar la clave de la tabla del resultado",
            "widget": "checkbox",
            "default": True,
        },
    ],
    "add_constant": [
        {
            "name": "name",
            "label": "Nombre de la columna",
            "widget": "text",
            "default": "",
        },
        {
            "name": "value",
            "label": "Valor",
            "widget": "text",
            "default": "",
        },
        {
            "name": "type",
            "label": "Tipo",
            "widget": "select",
            "options": TYPE_SELECT_OPTIONS,
            "default": "text",
        },
    ],
    "add_variable": [
        {
            "name": "name",
            "label": "Nombre de la columna",
            "widget": "text",
            "default": "",
        },
        {
            "name": "variable",
            "label": "Variable de la receta",
            "widget": "variables",
            "default": "",
        },
    ],
    "add_formula": [
        {
            "name": "name",
            "label": "Nombre de la columna",
            "widget": "text",
            "default": "",
        },
        {
            "name": "expression",
            "label": "Expresión",
            "widget": "textarea",
            "default": "",
            "help": FORMULA_HELP,
        },
        {
            "name": "type",
            "label": "Tipo",
            "widget": "select",
            "options": TYPE_SELECT_OPTIONAL_OPTIONS,
            "default": "",
            "omit_blank": True,
        },
    ],
    "calculated_column": [
        {
            "name": "target",
            "label": "Nombre de la columna",
            "widget": "text",
            "default": "",
        },
        {
            "name": "expression",
            "label": "Expresión",
            "widget": "textarea",
            "default": "",
            "help": FORMULA_HELP,
        },
        {
            "name": "type",
            "label": "Tipo",
            "widget": "select",
            "options": TYPE_SELECT_OPTIONAL_OPTIONS,
            "default": "",
            "omit_blank": True,
        },
    ],
    "add_conditional": [
        {
            "name": "mode",
            "label": "Condición",
            "widget": "select",
            "options": CONDITIONAL_MODE_OPTIONS,
            "default": "formula",
            "save": False,
        },
        {
            "name": "name",
            "label": "Nombre de la columna",
            "widget": "text",
            "default": "",
        },
        {
            "name": "expression",
            "label": "Expresión",
            "widget": "textarea",
            "default": "",
            "help": FORMULA_HELP,
            "visible_if": {"name": "mode", "equals": "formula"},
        },
        {
            "name": "column",
            "label": "Columna",
            "widget": "column",
            "default": "",
            "visible_if": {"name": "mode", "equals": "rule"},
        },
        {
            "name": "operator",
            "label": "Operador",
            "widget": "select",
            "options": FILTER_SELECT_OPTIONS,
            "default": "==",
            "visible_if": {"name": "mode", "equals": "rule"},
        },
        {
            "name": "value",
            "label": "Valor",
            "widget": "text",
            "default": "",
            "visible_if": {
                "all": [
                    {"name": "mode", "equals": "rule"},
                    {"name": "operator", "not_in": sorted(NULL_FILTER_OPERATORS)},
                ]
            },
        },
        {
            "name": "when_true",
            "label": "Valor si cumple",
            "widget": "text",
            "default": "",
        },
        {
            "name": "when_false",
            "label": "Valor si no cumple",
            "widget": "text",
            "default": "",
        },
        {
            "name": "type",
            "label": "Tipo",
            "widget": "select",
            "options": TYPE_SELECT_OPTIONAL_OPTIONS,
            "default": "",
            "omit_blank": True,
        },
    ],
}


def _editor_defaults(operation_id: str, params: dict) -> dict:
    """Valores de campos que son solo de UI (modo) inferidos de los params."""
    defaults = {}
    if operation_id == "drop_rows":
        defaults["mode"] = "positions" if "rows" in params else "range"
    elif operation_id == "unpivot":
        defaults["mode"] = "pattern" if _text(params.get("pattern")) else "columns"
    elif operation_id == "add_conditional":
        defaults["mode"] = (
            "formula"
            if _text(params.get("expression"))
            else (
                "rule"
                if any(key in params for key in ("column", "operator", "value"))
                else "formula"
            )
        )
    return defaults


def _aliases(params: dict, canonical: str, aliases: tuple):
    for alias in aliases:
        if alias in params and canonical not in params:
            params[canonical] = params[alias]
        params.pop(alias, None)


def _normalize_step_params(operation_id: str, params: dict) -> dict:
    """Lleva params viejos o con alias a los nombres canonicos del motor."""
    data = dict(params or {})

    if operation_id == "filter_rows":
        _aliases(data, "operator", ("op",))
    elif operation_id == "drop_rows":
        if "count" not in data and "n" in data:
            data["count"] = data["n"]
        data.pop("n", None)
    elif operation_id == "skip_top_rows":
        _aliases(data, "rows", ("n",))
    elif operation_id == "skip_bottom_rows":
        _aliases(data, "rows", ("n",))
    elif operation_id == "sort_rows":
        _aliases(data, "columns", ("by",))
    elif operation_id == "drop_duplicates":
        _aliases(data, "columns", ("subset",))
    elif operation_id == "fill_missing":
        _aliases(data, "method", ("strategy",))
    elif operation_id == "split_column":
        _aliases(data, "separator", ("sep", "delimiter"))
        _aliases(data, "into", ("names", "new_columns"))
    elif operation_id == "merge_columns":
        _aliases(data, "columns", ("sources",))
        _aliases(data, "target", ("new_name",))
        _aliases(data, "separator", ("sep",))
    elif operation_id == "duplicate_column":
        _aliases(data, "target", ("new_name",))
    elif operation_id == "change_type":
        _aliases(data, "type", ("dtype",))
        if not data.get("columns") and data.get("column"):
            data["columns"] = [data["column"]]
        data.pop("column", None)
    elif operation_id == "cast_column":
        _aliases(data, "type", ("dtype",))
        if not data.get("column") and data.get("columns"):
            data["column"] = data["columns"][0]
        data.pop("columns", None)
    elif operation_id == "replace_values":
        _aliases(data, "columns", ("column",))
        _aliases(data, "replacements", ("mapping",))
    elif operation_id == "rename_columns":
        raw = data.get("mapping") or data.get("columns")
        if not _text(data.get("old")):
            first = None
            if isinstance(raw, dict):
                first = next(iter(raw.items()), None)
            elif isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], dict):
                item = raw[0]
                first = (
                    item.get("old") or item.get("source") or item.get("from"),
                    item.get("new") or item.get("target") or item.get("to"),
                )
            if first:
                data["old"], data["new"] = first
        data.pop("mapping", None)
        data.pop("columns", None)
    elif operation_id == "columns_by_pattern":
        action = str(data.get("action") or "keep").lower()
        data["action"] = {
            "include": "keep",
            "conservar": "keep",
            "exclude": "drop",
            "quitar": "drop",
        }.get(action, action)
    elif operation_id == "unpivot":
        _aliases(data, "id_vars", ("id_columns",))
        _aliases(data, "value_vars", ("value_columns",))
        _aliases(data, "var_name", ("variable_name",))
    elif operation_id == "pivot_table":
        _aliases(data, "aggfunc", ("agg",))
    elif operation_id == "group_by":
        _aliases(data, "aggregations", ("aggs", "agg"))
    elif operation_id == "append_sheets":
        _aliases(data, "sheets", ("sheet_names",))
        _aliases(data, "source_column", ("label_column",))
    elif operation_id == "add_constant":
        _aliases(data, "name", ("target", "column"))
    elif operation_id == "add_variable":
        _aliases(data, "name", ("target",))
    elif operation_id == "add_formula":
        _aliases(data, "name", ("target", "column"))
        _aliases(data, "expression", ("expr",))
    elif operation_id == "calculated_column":
        _aliases(data, "target", ("name",))
        _aliases(data, "expression", ("expr",))
    elif operation_id == "add_conditional":
        _aliases(data, "name", ("target",))
        _aliases(data, "expression", ("condition_expression",))
        condition = data.pop("condition", None)
        if isinstance(condition, str) and not data.get("expression"):
            data["expression"] = condition
        elif isinstance(condition, dict):
            for key, value in condition.items():
                data.setdefault(key, value)
    elif operation_id == "keep_latest_period":
        _aliases(data, "period_column", ("month_column",))
    elif operation_id == "reorder_columns":
        position = data.get("position")
        data["position"] = "first" if position in (None, "first", 0) else "last"
    elif operation_id == "drop_duplicates":
        keep = data.get("keep", "first")
        if isinstance(keep, str) and keep.lower() in ("none", "false"):
            keep = False
        data["keep"] = keep
    elif operation_id == "sort_rows":
        ascending = data.get("ascending", True)
        if isinstance(ascending, str):
            ascending = ascending.strip().lower() not in ("false", "0", "no", "desc")
        data["ascending"] = bool(ascending)

    return data


def _is_blank_param(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _visible_condition(condition: dict, values: dict) -> bool:
    if "all" in condition:
        return all(_visible_condition(item, values) for item in condition["all"])
    current = values.get(condition.get("name"))
    if "equals" in condition:
        return current == condition["equals"]
    if "in" in condition:
        return current in condition["in"]
    if "not_in" in condition:
        return current not in condition["not_in"]
    return True


def _field_visible(field: dict, values: dict) -> bool:
    condition = field.get("visible_if")
    if not condition:
        return True
    return _visible_condition(condition, values)


def _summary_value(value) -> str:
    if isinstance(value, bool):
        return "Sí" if value else "No"
    if isinstance(value, (list, tuple)):
        if value and isinstance(value[0], dict):
            return f"{len(value)} renglón(es)"
        return ", ".join(str(item) for item in value)
    if isinstance(value, dict):
        return f"{len(value)} valor(es)"
    return str(value)


def _field_option_label(field: dict, value) -> str | None:
    options = field.get("options")
    if not isinstance(options, list):
        return None
    for label, code in options:
        if code == value and type(code) is type(value):
            return label
    for label, code in options:
        if code == value:
            return label
    return None


def _step_spec_summary(operation_id: str, params: dict) -> str:
    fields = STEP_FIELDS.get(operation_id)
    if not fields:
        return f"{len(params)} parámetros configurados." if params else "Sin parámetros."
    values = {**params, **_editor_defaults(operation_id, params)}
    parts = []
    for field in fields:
        if not field.get("save", True):
            continue
        if not _field_visible(field, values):
            continue
        name = field["name"]
        if name not in params or _is_blank_param(params[name]):
            continue
        option_label = _field_option_label(field, params[name])
        display = option_label if option_label is not None else _summary_value(params[name])
        parts.append(f"{field['label']}: {display}")
        if len(parts) == 3:
            parts.append("…")
            break
    return " · ".join(parts) if parts else "Sin parámetros."


def _step_summary(step: dict, operations_by_id: dict) -> str:
    operation = step.get("operation") or ""
    label = (operations_by_id.get(operation) or {}).get("label") or operation
    kind = _operation_kind({"id": operation, "label": label})
    params = _normalize_step_params(operation, step.get("params") or {})

    if kind == "drop_empty":
        how = "todas las filas vacías" if str(params.get("how") or "all") == "all" else "filas con algún vacío"
        return f"Quita {how}."
    if kind == "latest_period":
        date_column = _text(params.get("date_column"))
        if date_column:
            return f"Último periodo según la fecha de '{date_column}'."
        year_column = _text(params.get("year_column"))
        period_column = _text(params.get("period_column"))
        if year_column and period_column:
            return (
                f"Último periodo según año '{year_column}' y "
                f"periodo '{period_column}'."
            )
        return "Último periodo (sin columnas configuradas)."
    if kind in {"skip_top", "skip_bottom"}:
        rows = params.get("rows", params.get("n", 1))
        where = "al inicio" if kind == "skip_top" else "al final"
        return f"Quita {rows} fila(s) {where}."
    if kind == "filter":
        operator = OPERATOR_LABELS.get(params.get("operator"), params.get("operator") or "")
        value = params.get("value")
        value_text = ", ".join(str(item) for item in value) if isinstance(value, list) else value
        return f"{params.get('column', '')} {operator} {value_text or ''}".strip()
    if kind == "select":
        columns = params.get("columns") or []
        return ", ".join(str(column) for column in columns)
    if kind == "rename":
        return f"{params.get('old', '')} → {params.get('new', '')}"
    if kind == "cast":
        target = _text(params.get("column"))
        if not target:
            target = ", ".join(str(item) for item in params.get("columns") or [])
        kind_label = TYPE_LABELS.get(params.get("type"), params.get("type") or "")
        return f"{target} → {kind_label}".strip()
    if kind == "unpivot":
        pattern = _text(params.get("pattern"))
        if pattern:
            return f"Patrón de columnas: {pattern}"
        ids = params.get("id_vars") or params.get("id_columns") or []
        values = params.get("value_vars") or params.get("value_columns") or []
        return f"{len(ids)} columna(s) fija(s) · {len(values)} a despivotar"
    if kind == "calculated":
        return f"{params.get('target', '')} = {params.get('expression', '')}"
    return _step_spec_summary(operation, params)


def _render_latest_period_fields(
    params: dict, columns: list, token: str, scope: str
) -> dict:
    prefix = f"step_field_{token}_{scope}"
    values = {}
    has_date = bool(_text(params.get("date_column")))
    has_year = bool(_text(params.get("year_column")))
    strategy = st.radio(
        "Criterio del periodo",
        ["Por columna de fecha", "Por año y periodo"],
        index=0 if has_date or not has_year else 1,
        horizontal=True,
        key=f"{prefix}_period_strategy",
    )
    if strategy == "Por columna de fecha":
        values["date_column"] = _column_input(
            "Columna de fecha",
            params.get("date_column", ""),
            columns,
            f"{prefix}_date_column",
        )
        values["dayfirst"] = st.checkbox(
            "Interpretar fechas como día/mes/año",
            value=_flag(params.get("dayfirst", True)),
            key=f"{prefix}_dayfirst",
        )
        date_format = st.text_input(
            "Formato de fecha (opcional)",
            value=_text(params.get("format")),
            placeholder="%d/%m/%Y",
            key=f"{prefix}_format",
        ).strip()
        if date_format:
            values["format"] = date_format
    else:
        values["year_column"] = _column_input(
            "Columna de año",
            params.get("year_column", ""),
            columns,
            f"{prefix}_year_column",
        )
        values["period_column"] = _column_input(
            "Columna de periodo (mes)",
            params.get("period_column", ""),
            columns,
            f"{prefix}_period_column",
        )
    return values


def _render_advanced_fields(
    params: dict, operation: dict, token: str, scope: str
) -> dict:
    """Fallback solo para operaciones desconocidas."""
    prefix = f"step_field_{token}_{scope}"
    declared = [
        str(name)
        for name in operation.get("params") or []
        if str(name) not in ("", "None")
    ]
    seeded = [
        {"Parámetro": name, "Valor": _param_text(params.get(name, ""))}
        for name in declared
    ]
    for name, value in params.items():
        if name not in declared:
            seeded.append({"Parámetro": name, "Valor": _param_text(value)})

    with st.expander("Parámetros avanzados", expanded=True):
        frame = pd.DataFrame(seeded, columns=["Parámetro", "Valor"])
        editor = DataTable(
            frame,
            column_config={"Parámetro": "text", "Valor": "text"},
            num_rows="dynamic",
            key=f"{prefix}_params",
        )
        st.caption(
            "Operación sin formulario específico. Para listas usá JSON, "
            'por ejemplo ["Columna A", "Columna B"].'
        )
        edited = editor.edited_df if editor.edited_df is not None else frame
        values = {}
        for _, row in edited.iterrows():
            name = _text(row["Parámetro"])
            raw_value = _text(row["Valor"])
            if name and raw_value:
                values[name] = _parse_param(raw_value)
    return values


def _option_index(codes: list, current) -> int:
    for index, code in enumerate(codes):
        if code == current and type(code) is type(current):
            return index
    for index, code in enumerate(codes):
        if code == current:
            return index
    return 0


def _resolve_field_options(
    field: dict, context: dict, current
) -> list:
    raw = field.get("options")
    if raw == "columns":
        pairs = [(str(column), str(column)) for column in context.get("columns") or []]
    elif raw == "variables":
        pairs = [
            (
                str(item.get("label") or item.get("name")),
                str(item.get("name")),
            )
            for item in context.get("variables") or []
            if item.get("name")
        ]
    elif raw == "sheets":
        pairs = [(str(sheet), str(sheet)) for sheet in context.get("sheets") or []]
    else:
        pairs = list(raw or [])

    if not pairs:
        pairs = [("(sin opciones)", "")]
    if current not in (None, "") and not any(code == current for _, code in pairs):
        pairs.append((str(current), current))
    return pairs


def _current_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _as_current_list(value) -> list:
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item) != ""]
    return [str(value)]


def _render_number_field(field: dict, current, key: str):
    optional = bool(field.get("optional"))
    value = None
    if current not in (None, ""):
        try:
            value = int(float(current))
        except (TypeError, ValueError):
            value = None
    if value is None and not optional:
        try:
            value = int(field.get("default") or 0)
        except (TypeError, ValueError):
            value = 0
    rendered = st.number_input(
        field["label"],
        min_value=field.get("min"),
        max_value=field.get("max"),
        value=value,
        step=1,
        key=key,
        placeholder="Opcional" if optional else None,
    )
    return None if rendered is None else int(rendered)


def _render_text_field(field: dict, current, key: str) -> str | list:
    current_text = _current_text(current)
    if field["widget"] == "textarea":
        raw = st.text_area(
            field["label"],
            value=current_text,
            height=120,
            key=key,
            placeholder=field.get("placeholder") or None,
        )
    else:
        raw = st.text_input(
            field["label"],
            value=current_text,
            key=key,
            placeholder=field.get("placeholder") or None,
        )

    if field.get("parse") == "text_list":
        return [item.strip() for item in raw.split(",") if item.strip()]
    if field.get("parse") == "int_list":
        parsed = []
        for item in raw.split(","):
            item = item.strip()
            if not item:
                continue
            try:
                parsed.append(int(item))
            except ValueError:
                continue
        return parsed
    return raw


def _render_variables_field(
    field: dict, current, context: dict, key: str
) -> str:
    variables = context.get("variables") or []
    if not variables:
        st.selectbox(
            field["label"],
            ["(sin variables definidas)"],
            index=0,
            disabled=True,
            key=key,
        )
        st.caption("Definí variables en la etapa Entrada para usarlas aquí.")
        return ""

    options = _resolve_field_options({"options": "variables"}, context, current)
    labels = [label for label, _ in options]
    codes = [code for _, code in options]
    selected = st.selectbox(
        field["label"], labels, index=_option_index(codes, current), key=key
    )
    return codes[labels.index(selected)]


def _render_sheets_field(
    field: dict, current, context: dict, key: str
) -> list:
    sheets = [str(sheet) for sheet in context.get("sheets") or []]
    current_list = _as_current_list(current)
    options = list(sheets)
    for sheet in current_list:
        if sheet not in options:
            options.append(sheet)
    if not sheets:
        st.caption("Subí un Excel de ejemplo para elegir las hojas.")
    return st.multiselect(
        field["label"],
        options,
        default=[sheet for sheet in current_list if sheet in options],
        key=key,
    )


def _render_choice_text_field(field: dict, current, key: str) -> str:
    options = list(field.get("options") or [])
    codes = [code for _, code in options]
    is_other = current not in (None, "") and current not in codes
    labels = [label for label, _ in options] + ["Otro"]
    index = labels.index("Otro") if is_other else _option_index(codes, current)
    selected = st.selectbox(
        field["label"], labels, index=index, key=f"{key}_choice"
    )
    if selected == "Otro":
        return st.text_input(
            field.get("other_label") or "Otro valor",
            value="" if not is_other else str(current),
            key=f"{key}_other",
        )
    return codes[labels.index(selected)]


def _render_filter_value_field(
    field: dict, current, values: dict, key: str
):
    operator = values.get("operator")
    if operator in {"in", "not_in"}:
        raw = st.text_input(
            field["label"],
            value=_current_text(current),
            key=f"{key}_{operator}",
        )
        st.caption("Separá los valores con coma.")
        return [item.strip() for item in raw.split(",") if item.strip()]
    if operator in FILTER_VALUE_OPERATORS:
        number = None
        if current not in (None, ""):
            try:
                number = float(str(current).replace(",", "."))
            except (TypeError, ValueError):
                number = None
        return st.number_input(
            field["label"],
            value=number,
            step=1.0,
            key=f"{key}_{operator}",
        )
    return st.text_input(
        field["label"],
        value=_current_text(current),
        key=f"{key}_{operator}",
    )


def _function_label(code) -> str:
    for label, option_code in AGGREGATION_OPTIONS:
        if option_code == code:
            return label
    return str(code)


def _function_code(label: str) -> str:
    for option_label, code in AGGREGATION_OPTIONS:
        if option_label == label:
            return code
    return label


def _aggregation_rows(current) -> list:
    rows = []
    if isinstance(current, dict):
        for target, spec in current.items():
            if isinstance(spec, dict):
                column = spec.get("column")
                function = spec.get("function")
            elif isinstance(spec, (list, tuple)) and len(spec) >= 2:
                column, function = spec[0], spec[1]
            else:
                column, function = target, spec
            rows.append(
                {
                    "Destino": target,
                    "Columna": "" if column is None else str(column),
                    "Función": _function_label(function or "sum"),
                }
            )
    elif isinstance(current, (list, tuple)):
        for item in current:
            if not isinstance(item, dict):
                continue
            rows.append(
                {
                    "Destino": item.get("target") or item.get("name") or "",
                    "Columna": item.get("column") or item.get("source") or "",
                    "Función": _function_label(
                        item.get("function") or item.get("agg") or "sum"
                    ),
                }
            )
    return rows


def _render_aggregations_field(
    field: dict, current, columns: list, key: str
) -> list:
    rows_key = f"{key}_rows"
    if rows_key not in st.session_state:
        st.session_state[rows_key] = [
            {"id": uuid.uuid4().hex[:8], **row}
            for row in _aggregation_rows(current)
        ]
    rows = st.session_state[rows_key]

    column_options = [str(column) for column in columns] or [""]
    function_labels = [label for label, _ in AGGREGATION_OPTIONS]
    for row in rows:
        if row["Columna"] and row["Columna"] not in column_options:
            column_options.append(row["Columna"])
        if row["Función"] not in function_labels:
            function_labels.append(row["Función"])

    if rows:
        head_target, head_column, head_function, head_del = st.columns(
            [2, 2, 2, 0.35]
        )
        head_target.caption("Destino")
        head_column.caption("Columna")
        head_function.caption("Función")
        head_del.caption(" ")

    for row in list(rows):
        target_col, column_col, function_col, delete_col = st.columns(
            [2, 2, 2, 0.35]
        )
        row["Destino"] = target_col.text_input(
            "Destino",
            value=row.get("Destino", ""),
            key=f"{key}_{row['id']}_target",
            label_visibility="collapsed",
            placeholder="Nombre resultante",
        )
        if row.get("Columna") not in column_options:
            row["Columna"] = column_options[0]
        row["Columna"] = column_col.selectbox(
            "Columna",
            options=column_options,
            index=column_options.index(row["Columna"]),
            key=f"{key}_{row['id']}_column",
            label_visibility="collapsed",
        )
        if row.get("Función") not in function_labels:
            row["Función"] = function_labels[0]
        row["Función"] = function_col.selectbox(
            "Función",
            options=function_labels,
            index=function_labels.index(row["Función"]),
            key=f"{key}_{row['id']}_function",
            label_visibility="collapsed",
        )
        if delete_col.button(
            "✕",
            key=f"{key}_{row['id']}_delete",
            help="Quitar esta agregación",
        ):
            rows.remove(row)
            st.rerun()

    if st.button("+ Agregar agregación", key=f"{key}_add"):
        rows.append(
            {
                "id": uuid.uuid4().hex[:8],
                "Destino": "",
                "Columna": column_options[0],
                "Función": function_labels[0],
            }
        )
        st.rerun()

    values = []
    for row in rows:
        target = _text(row.get("Destino"))
        if not target:
            continue
        values.append(
            {
                "target": target,
                "column": _text(row.get("Columna")),
                "function": _function_code(_text(row.get("Función"))),
            }
        )
    return values


def _replacements_from_params(current) -> list:
    rows = []
    if isinstance(current, dict):
        items = current.items()
    elif isinstance(current, (list, tuple)):
        items = [
            (
                item.get("from", item.get("old")),
                item.get("to", item.get("new")),
            )
            for item in current
            if isinstance(item, dict)
        ]
    else:
        items = []

    for source, target in items:
        rows.append(
            {
                "id": uuid.uuid4().hex[:8],
                "from": "" if source is None else str(source),
                "to": "" if target is None else str(target),
            }
        )
    return rows


def _render_replacements_field(field: dict, current, key: str) -> dict:
    rows_key = f"{key}_rows"
    if rows_key not in st.session_state:
        st.session_state[rows_key] = _replacements_from_params(current)
    rows = st.session_state[rows_key]

    if rows:
        head_from, head_to, head_del = st.columns([2, 2, 0.35])
        head_from.caption("Desde")
        head_to.caption("Hasta")
        head_del.caption(" ")

    for row in list(rows):
        col_from, col_to, col_del = st.columns([2, 2, 0.35])
        row["from"] = col_from.text_input(
            "Desde",
            value=row.get("from", ""),
            key=f"{key}_{row['id']}_from",
            label_visibility="collapsed",
        )
        row["to"] = col_to.text_input(
            "Hasta",
            value=row.get("to", ""),
            key=f"{key}_{row['id']}_to",
            label_visibility="collapsed",
        )
        if col_del.button(
            "✕",
            key=f"{key}_{row['id']}_delete",
            help="Quitar este reemplazo",
        ):
            rows.remove(row)
            st.rerun()

    if st.button("+ Agregar reemplazo", key=f"{key}_add"):
        rows.append({"id": uuid.uuid4().hex[:8], "from": "", "to": ""})
        st.rerun()

    replacements = {}
    for row in rows:
        source = _text(row.get("from"))
        if source:
            replacements[source] = row.get("to")
    return replacements


def _lookup_column_names(table: str, tables: dict | None = None) -> list:
    metadata = tables if tables is not None else _lookup_tables()
    columns = metadata.get(table) or []
    names = []
    for item in columns:
        if not item:
            continue
        name = str(item[0]) if isinstance(item, (list, tuple)) else str(item)
        if name not in names:
            names.append(name)
    return names


def _lookup_filter_rows(current) -> list:
    rows = []
    if isinstance(current, (list, tuple)):
        for item in current:
            if not isinstance(item, dict):
                continue
            operator = item.get("operator") or item.get("op") or "=="
            value = item.get("value")
            if isinstance(value, (list, tuple, set)):
                value = ", ".join(str(part) for part in value)
            rows.append(
                {
                    "Columna": item.get("column") or "",
                    "Operador": OPERATOR_LABELS.get(operator, str(operator)),
                    "Valor": "" if value is None else str(value),
                }
            )
    return rows


def _render_lookup_table_field(field: dict, current, key: str) -> str:
    tables = _lookup_tables()
    names = sorted(
        name
        for name in tables
        if str(name).strip().lower() not in LOOKUP_EXCLUDED_TABLES
    )
    current_text = _text(current)

    if not names:
        if current_text:
            st.selectbox(field["label"], [current_text], index=0, key=key)
            st.caption(
                "No se pudo consultar AdditionalSources; se conserva la tabla guardada."
            )
            return current_text
        st.selectbox(
            field["label"],
            ["(Sin tablas disponibles)"],
            index=0,
            disabled=True,
            key=key,
        )
        st.caption("No se pudieron leer las tablas de AdditionalSources.")
        return ""

    codes = [""] + names
    labels = ["(Seleccionar tabla)"] + names
    if current_text and current_text not in codes:
        codes.append(current_text)
        labels.append(current_text)
    selected = st.selectbox(
        field["label"], labels, index=_option_index(codes, current_text), key=key
    )
    return codes[labels.index(selected)]


def _render_lookup_columns_field(
    field: dict, current, values: dict, key: str
) -> list:
    table = _text(values.get("table"))
    current_list = _as_current_list(current)
    if not table:
        st.multiselect(field["label"], [], default=[], disabled=True, key=key)
        st.caption("Elegí una tabla primero.")
        return []

    options = _lookup_column_names(table)
    for item in current_list:
        if item not in options:
            options.append(item)
    return st.multiselect(
        field["label"],
        options,
        default=[item for item in current_list if item in options],
        key=key,
    )


def _render_lookup_right_on_field(
    field: dict, current, values: dict, key: str
) -> str:
    table = _text(values.get("table"))
    current_text = _text(current)
    if not table:
        st.selectbox(
            field["label"],
            ["(Elegí una tabla primero)"],
            index=0,
            disabled=True,
            key=key,
        )
        return ""

    columns = _lookup_column_names(table)
    codes = [""] + columns
    labels = ["(Seleccionar columna)"] + columns
    if current_text and current_text not in codes:
        codes.append(current_text)
        labels.append(current_text)
    selected = st.selectbox(
        field["label"], labels, index=_option_index(codes, current_text), key=key
    )
    return codes[labels.index(selected)]


def _render_lookup_filters_field(
    field: dict, current, values: dict, key: str
) -> list:
    table = _text(values.get("table"))
    if not table:
        st.caption("Elegí una tabla primero.")
        return []

    rows_key = f"{key}_rows"
    if rows_key not in st.session_state:
        st.session_state[rows_key] = [
            {"id": uuid.uuid4().hex[:8], **row}
            for row in _lookup_filter_rows(current)
        ]
    rows = st.session_state[rows_key]

    column_options = _lookup_column_names(table) or [""]
    operator_labels = list(FILTER_LABELS)
    for row in rows:
        if row["Columna"] and row["Columna"] not in column_options:
            column_options.append(row["Columna"])
        if row["Operador"] and row["Operador"] not in operator_labels:
            operator_labels.append(row["Operador"])

    if rows:
        head_column, head_operator, head_value, head_del = st.columns(
            [2, 2, 2, 0.35]
        )
        head_column.caption("Columna")
        head_operator.caption("Operador")
        head_value.caption("Valor")
        head_del.caption(" ")

    for row in list(rows):
        column_col, operator_col, value_col, delete_col = st.columns(
            [2, 2, 2, 0.35]
        )
        if row.get("Columna") not in column_options:
            row["Columna"] = column_options[0]
        row["Columna"] = column_col.selectbox(
            "Columna",
            options=column_options,
            index=column_options.index(row["Columna"]),
            key=f"{key}_{row['id']}_column",
            label_visibility="collapsed",
        )
        if row.get("Operador") not in operator_labels:
            row["Operador"] = operator_labels[0]
        row["Operador"] = operator_col.selectbox(
            "Operador",
            options=operator_labels,
            index=operator_labels.index(row["Operador"]),
            key=f"{key}_{row['id']}_operator",
            label_visibility="collapsed",
        )
        row["Valor"] = value_col.text_input(
            "Valor",
            value=row.get("Valor", ""),
            key=f"{key}_{row['id']}_value",
            label_visibility="collapsed",
        )
        if delete_col.button(
            "✕",
            key=f"{key}_{row['id']}_delete",
            help="Quitar este filtro",
        ):
            rows.remove(row)
            st.rerun()

    if st.button("+ Agregar filtro", key=f"{key}_add"):
        rows.append(
            {
                "id": uuid.uuid4().hex[:8],
                "Columna": column_options[0],
                "Operador": operator_labels[0],
                "Valor": "",
            }
        )
        st.rerun()

    filters = []
    for row in rows:
        column = _text(row.get("Columna"))
        if not column:
            continue
        operator = FILTER_LABELS.get(
            _text(row.get("Operador")), _text(row.get("Operador")) or "=="
        )
        item = {"column": column, "operator": operator}
        if operator not in NULL_FILTER_OPERATORS:
            raw_value = _text(row.get("Valor"))
            if operator in {"in", "not_in"}:
                item["value"] = [
                    part.strip() for part in raw_value.split(",") if part.strip()
                ]
            else:
                item["value"] = raw_value
        filters.append(item)
    return filters


def _render_lookup_preview(values: dict, token: str, scope: str) -> None:
    table = _text(values.get("table"))
    if not table:
        return
    provider = getattr(dbs, "read_lookup_table", None)
    if not callable(provider):
        st.caption(
            "Vista previa no disponible: falta el proveedor de AdditionalSources."
        )
        return

    with st.expander("Vista previa de la tabla consultada", expanded=False):
        try:
            preview = provider(
                table,
                columns=values.get("columns") or None,
                filters=values.get("filters") or None,
                limit=5,
            )
        except Exception as exc:  # noqa: BLE001
            st.caption(f"No se pudo previsualizar la tabla: {exc}")
            return
        if not isinstance(preview, pd.DataFrame) or preview.empty:
            st.caption("La tabla no devolvió filas.")
            return
        DataTable(
            preview.head(5),
            edition_enabled=False,
            num_rows="fixed",
            key=f"lookup_preview_{token}_{scope}",
        )


def _render_spec_field(
    field: dict,
    current,
    context: dict,
    prefix: str,
    values: dict,
):
    name = field["name"]
    label = field["label"]
    widget = field["widget"]
    key = f"{prefix}_{name}"
    columns = context.get("columns") or []

    if widget == "column":
        value = _column_input(label, _text(current), columns, key)
    elif widget == "columns":
        value = _columns_input(
            label, _as_current_list(current), columns, key
        )
    elif widget == "select":
        options = _resolve_field_options(field, context, current)
        labels = [option_label for option_label, _ in options]
        codes = [code for _, code in options]
        selected = st.selectbox(
            label, labels, index=_option_index(codes, current), key=key
        )
        value = codes[labels.index(selected)]
    elif widget == "checkbox":
        value = st.checkbox(label, value=_flag(current), key=key)
    elif widget == "number":
        value = _render_number_field(field, current, key)
    elif widget in {"text", "textarea"}:
        value = _render_text_field(field, current, key)
    elif widget == "variables":
        value = _render_variables_field(field, current, context, key)
    elif widget == "sheets":
        value = _render_sheets_field(field, current, context, key)
    elif widget == "choice_text":
        value = _render_choice_text_field(field, current, key)
    elif widget == "filter_value":
        value = _render_filter_value_field(field, current, values, key)
    elif widget == "aggregations":
        value = _render_aggregations_field(field, current, columns, key)
    elif widget == "replacements":
        value = _render_replacements_field(field, current, key)
    elif widget == "lookup_table":
        value = _render_lookup_table_field(field, current, key)
    elif widget == "lookup_columns":
        value = _render_lookup_columns_field(field, current, values, key)
    elif widget == "lookup_right_on":
        value = _render_lookup_right_on_field(field, current, values, key)
    elif widget == "lookup_filters":
        value = _render_lookup_filters_field(field, current, values, key)
    else:
        value = current

    help_text = _text(field.get("help"))
    if help_text and widget != "filter_value":
        st.caption(help_text)
    return value


def _render_spec_fields(
    fields: list, params: dict, context: dict, prefix: str
) -> dict:
    values = {}
    result = {}
    for field in fields:
        if not _field_visible(field, values):
            continue
        name = field["name"]
        current = params[name] if name in params else field.get("default")
        value = _render_spec_field(field, current, context, prefix, values)
        values[name] = value
        if not field.get("save", True):
            continue
        if field.get("omit_blank") and _is_blank_param(value):
            continue
        result[name] = value
    return result


def _short_columns(names: list, limit: int = 8) -> str:
    shown = ", ".join(names[:limit])
    if len(names) > limit:
        shown += f" … (+{len(names) - limit})"
    return shown


def _render_columns_by_position_preview(values: dict, context: dict) -> None:
    columns = [str(column) for column in context.get("columns") or []]
    if not columns:
        return
    action = str(values.get("action") or "remove").lower()
    try:
        frame = pd.DataFrame(columns=columns)
        result = transform.select_columns_by_position(
            frame,
            values.get("start"),
            values.get("end"),
            action=action,
        )
    except Exception as exc:  # noqa: BLE001
        st.caption(f"No se puede aplicar ese rango: {exc}")
        return

    kept = [str(column) for column in result.columns]
    if action in ("keep", "conservar", "include"):
        affected = kept
        label = "Se conservarán"
    else:
        affected = [column for column in columns if column not in kept]
        label = "Se quitarán"

    detail = _short_columns(affected) if affected else "(ninguna)"
    st.caption(
        f"{label}: {detail}. Quedarán {len(kept)} de {len(columns)} columnas."
    )


def _render_operation_fields(
    operation: dict,
    params: dict,
    context: dict,
    token: str,
    scope: str,
) -> dict:
    operation_id = operation.get("id") or ""

    if _operation_kind(operation) == "latest_period":
        return _render_latest_period_fields(
            params, context.get("columns") or [], token, scope
        )

    fields = STEP_FIELDS.get(operation_id)
    if not fields:
        return _render_advanced_fields(params, operation, token, scope)

    normalized = {
        **_normalize_step_params(operation_id, params),
        **_editor_defaults(operation_id, params),
    }
    values = _render_spec_fields(
        fields, normalized, context, f"step_field_{token}_{scope}"
    )
    if operation_id == "merge_table":
        _render_lookup_preview(values, token, scope)
    elif operation_id == "columns_by_position":
        _render_columns_by_position_preview(values, context)
    return values


def _column_input(label: str, current: str, columns: list, key: str) -> str:
    if not columns:
        return st.text_input(label, value=current, key=key)
    options = [""] + list(columns)
    if current and current not in options:
        options.append(current)
    index = options.index(current) if current in options else 0
    return st.selectbox(label, options, index=index, key=key)


def _columns_input(label: str, current: list, columns: list, key: str) -> list:
    if not columns:
        raw = st.text_input(
            f"{label} (separadas por coma)",
            value=", ".join(str(item) for item in current),
            key=key,
        )
        return [item.strip() for item in raw.split(",") if item.strip()]

    options = list(columns)
    for item in current:
        if item and item not in options:
            options.append(item)
    return st.multiselect(label, options, default=[item for item in current if item in options], key=key)


def _make_step_context(raw_bytes, input_config) -> object:
    provider = getattr(dbs, "read_lookup_table", None)
    kwargs = {
        "raw_bytes": raw_bytes,
        "input_config": dict(input_config or {}),
    }
    try:
        if "data_provider" in inspect.signature(transform.StepContext).parameters:
            kwargs["data_provider"] = provider
    except (TypeError, ValueError):
        pass
    return transform.StepContext(**kwargs)


def _run_recipe(raw_bytes: bytes, recipe: dict, variables: dict):
    provider = getattr(dbs, "read_lookup_table", None)
    kwargs = {}
    try:
        if "data_provider" in inspect.signature(transform.run_recipe).parameters:
            kwargs["data_provider"] = provider
    except (TypeError, ValueError):
        pass
    return transform.run_recipe(raw_bytes, recipe, variables, **kwargs)


def _columns_before_step(
    sample_bytes: bytes | None,
    input_config: dict,
    steps: list,
    index: int | None,
    variables: dict,
    token: str,
    fallback: list,
) -> list:
    """Columnas disponibles inmediatamente antes del paso que se edita."""
    if not sample_bytes:
        return list(fallback or [])

    prior = list(steps if index is None else steps[:index])
    signature = _signature(
        {
            "input": input_config,
            "steps": prior,
            "variables": variables,
            "sample": hashlib.sha256(sample_bytes).hexdigest(),
        }
    )
    cache_key = f"recipe_step_columns_{token}"
    cached = st.session_state.get(cache_key) or {}
    if cached.get("signature") == signature:
        return cached.get("columns") or list(fallback or [])

    try:
        frame = transform.read_input(sample_bytes, input_config)
        step_context = _make_step_context(sample_bytes, input_config)
        for step in prior:
            frame = transform.apply_step(
                frame, step, variables or {}, context=step_context
            )
        columns = [str(column) for column in frame.columns]
    except Exception:  # noqa: BLE001
        columns = list(fallback or [])

    st.session_state[cache_key] = {"signature": signature, "columns": columns}
    return columns


def _render_steps_stage(
    steps: list,
    operations: list,
    columns: list,
    token: str,
    steps_key: str,
    variables: list | None = None,
    runtime_variables: dict | None = None,
    input_config: dict | None = None,
    sample_bytes: bytes | None = None,
) -> list:
    operations_by_id = {operation.get("id"): operation for operation in operations}
    editor_key = f"recipe_step_editor_{token}"

    st.markdown("**Pasos de transformación**")
    st.caption(
        "Los pasos se aplican en orden, de arriba hacia abajo, antes del mapeo. "
        "Podés agregar, editar, mover o quitar pasos."
    )

    if not steps:
        st.info("La receta todavía no tiene pasos: la entrada se usa tal como llega.")

    for index, step in enumerate(steps):
        operation = operations_by_id.get(step.get("operation")) or {
            "label": step.get("operation") or "Paso"
        }
        with st.container(border=True):
            title_col, up_col, down_col, edit_col, delete_col = st.columns(
                [0.52, 0.12, 0.12, 0.12, 0.12]
            )
            title_col.markdown(f"**{index + 1}. {operation.get('label') or 'Paso'}**")
            title_col.caption(_step_summary(step, operations_by_id))
            if up_col.button(
                "Subir",
                key=f"step_up_{token}_{index}",
                disabled=index == 0,
                width="stretch",
            ):
                steps[index - 1], steps[index] = steps[index], steps[index - 1]
                st.session_state[steps_key] = steps
                st.rerun()
            if down_col.button(
                "Bajar",
                key=f"step_down_{token}_{index}",
                disabled=index == len(steps) - 1,
                width="stretch",
            ):
                steps[index + 1], steps[index] = steps[index], steps[index + 1]
                st.session_state[steps_key] = steps
                st.rerun()
            if edit_col.button("Editar", key=f"step_edit_{token}_{index}", width="stretch"):
                st.session_state[editor_key] = {
                    "index": index,
                    "operation": step.get("operation"),
                    "params": dict(step.get("params") or {}),
                    "draft": uuid.uuid4().hex[:8],
                }
                st.rerun()
            if delete_col.button("Quitar", key=f"step_delete_{token}_{index}", width="stretch"):
                steps.pop(index)
                st.session_state[steps_key] = steps
                st.session_state.pop(editor_key, None)
                st.rerun()

    if operations:
        if st.button("Agregar paso", key=f"step_add_{token}"):
            default_operation = next(
                (
                    operation
                    for operation in operations
                    if operation.get("id") == "drop_empty_rows"
                ),
                operations[0],
            )
            st.session_state[editor_key] = {
                "index": None,
                "operation": default_operation.get("id"),
                "params": {},
                "draft": uuid.uuid4().hex[:8],
            }
            st.rerun()
    else:
        st.warning("El motor de transformaciones no informó operaciones disponibles.")

    editor = st.session_state.get(editor_key)
    if not editor or not operations:
        return steps

    options = list(operations)
    if editor.get("operation") not in {operation.get("id") for operation in options}:
        options.append(
            {
                "id": editor.get("operation"),
                "label": editor.get("operation") or "Paso",
                "category": "Otros",
            }
        )

    option_map = {}
    for operation in options:
        category = _text(operation.get("category"))
        label = operation.get("label") or operation.get("id") or "Paso"
        text = f"{category} · {label}" if category else label
        base_text = text
        suffix = 2
        while text in option_map:
            text = f"{base_text} ({suffix})"
            suffix += 1
        option_map[text] = operation

    target_index = editor.get("index")
    current_operation = editor.get("operation")
    current_label = next(
        (
            text
            for text, operation in option_map.items()
            if operation.get("id") == current_operation
        ),
        next(iter(option_map)),
    )

    with st.container(border=True):
        st.markdown(
            "**Editar paso**" if target_index is not None else "**Nuevo paso**"
        )
        selected_label = st.selectbox(
            "Operación",
            list(option_map),
            index=list(option_map).index(current_label),
            key=f"step_editor_operation_{token}_{target_index if target_index is not None else 'new'}",
        )
        selected_operation = option_map[selected_label]
        if selected_operation.get("id") != editor.get("operation"):
            editor["operation"] = selected_operation.get("id")
            editor["params"] = {}
            st.session_state[editor_key] = editor

        params = editor.get("params") or {}
        scope = (
            f"{target_index if target_index is not None else 'new'}_"
            f"{selected_operation.get('id')}_{editor.get('draft', '')}"
        )
        editor_columns = _columns_before_step(
            sample_bytes,
            input_config or {},
            st.session_state[steps_key],
            target_index,
            runtime_variables or {},
            token,
            columns,
        )
        context = {
            "columns": editor_columns,
            "variables": variables or [],
            "sheets": _sheet_names(sample_bytes) if sample_bytes else [],
        }
        values = _render_operation_fields(
            selected_operation, params, context, token, scope
        )

        save_col, cancel_col = st.columns(2)
        if save_col.button("Guardar paso", type="primary", key=f"step_save_{token}_{scope}"):
            step_id = (
                (steps[target_index] or {}).get("id")
                if target_index is not None and 0 <= target_index < len(steps)
                else None
            )
            new_step = {
                "id": step_id or f"step_{uuid.uuid4().hex[:8]}",
                "operation": selected_operation.get("id"),
                "params": values,
            }
            if target_index is None:
                steps.append(new_step)
            else:
                steps[target_index] = new_step
            st.session_state[steps_key] = steps
            st.session_state.pop(editor_key, None)
            st.rerun()
        if cancel_col.button("Cancelar", key=f"step_cancel_{token}_{scope}"):
            st.session_state.pop(editor_key, None)
            st.rerun()

    return steps


def _script_display_path(table_name: str) -> str:
    try:
        script_path = transform.recipe_script_path(table_name)
        try:
            display = script_path.relative_to(transform.SCRIPTS_DIR.parents[1])
        except ValueError:
            display = script_path
        return str(display).replace("\\", "/")
    except Exception:  # noqa: BLE001
        return f"Data/SourceTransformScripts/{table_name}.py"


def _render_python_stage(table_name: str, recipe: dict) -> None:
    try:
        generated = transform.render_python(recipe)
    except Exception as exc:  # noqa: BLE001
        st.error(f"No se pudo generar el script de la receta: {exc}")
        return

    st.markdown("**Script de la receta**")
    st.caption(
        "Salida de inspección y exportación. La carga aplica los pasos y el "
        "mapeo; este script no se ejecuta ni reemplaza la receta."
    )
    st.code(
        generated or "# La receta todavía no genera código.",
        language="python",
    )
    st.download_button(
        "Descargar script",
        data=generated,
        file_name=f"{table_name}.py",
        mime="text/x-python",
        key=f"python_download_{table_name}",
    )
    st.caption(
        f"Copia .py para inspección: `{_script_display_path(table_name)}` "
        "(se actualiza al guardar la receta)."
    )


def _replacement_diagnostics(frame: pd.DataFrame, step: dict) -> list[str]:
    """Avisa cuando un reemplazo configurado no coincide con ningun valor."""
    params = step.get("params") or {}
    raw = params.get("replacements") or params.get("mapping")
    if isinstance(raw, (list, tuple)):
        replacements = {
            item.get("from"): item.get("to")
            for item in raw
            if isinstance(item, dict)
        }
    elif isinstance(raw, dict):
        replacements = raw
    else:
        replacements = {}

    columns = params.get("columns") or []
    if not replacements or not columns:
        return []

    trim = bool(params.get("trim"))
    ignore_case = bool(params.get("ignore_case"))
    regex = bool(params.get("regex"))
    messages = []
    for column in columns:
        name = str(column)
        if name not in frame.columns:
            continue
        series = frame[name]
        comparable = transform.match_series(
            series, trim=trim, ignore_case=ignore_case
        )
        text_series = bool(
            pd.api.types.is_object_dtype(series)
            or pd.api.types.is_string_dtype(series)
        )
        for source in replacements:
            if source is None:
                continue
            if regex:
                try:
                    found = bool(
                        series.astype("string")
                        .str.contains(str(source), regex=True, na=False)
                        .any()
                    )
                except Exception:  # noqa: BLE001
                    found = False
            else:
                key = (
                    transform.normalize_match_key(
                        source, trim=trim, ignore_case=ignore_case
                    )
                    if text_series
                    else transform.coerce_key_for_series(source, series)
                )
                found = bool(comparable.eq(key).fillna(False).any())

            if found:
                continue

            trimmed = str(source).strip()
            near = [
                value
                for value in series.dropna().astype("string").unique()
                if value.strip() == trimmed
                or value.strip().casefold() == trimmed.casefold()
            ]
            if near:
                messages.append(
                    f"En '{name}', {source!r} no coincide exactamente con "
                    f"{near[0]!r}. Activá 'Ignorar espacios al inicio/fin' "
                    "o 'Ignorar mayúsculas/minúsculas'."
                )
            else:
                messages.append(
                    f"En '{name}', {source!r} no aparece en los datos. "
                    "Revisá el texto del reemplazo."
                )
    return messages[:5]


def _pipeline_state(
    sample_bytes: bytes,
    recipe: dict,
    variables: dict,
    token: str,
) -> dict:
    payload = {
        "input": recipe.get("input"),
        "steps": recipe.get("steps"),
        "variables": variables,
        "sample": hashlib.sha256(sample_bytes).hexdigest(),
    }
    signature = _signature(payload)
    cache_key = f"recipe_pipeline_{token}"
    cached = st.session_state.get(cache_key)
    if cached and cached.get("signature") == signature:
        return cached

    state = {
        "signature": signature,
        "frame": None,
        "columns": [],
        "error": None,
        "warnings": [],
    }
    warnings = []
    try:
        frame = transform.read_input(sample_bytes, recipe.get("input") or {})
        step_context = _make_step_context(
            sample_bytes, recipe.get("input") or {}
        )
        for index, step in enumerate(recipe.get("steps") or []):
            if step.get("operation") == "replace_values":
                warnings.extend(_replacement_diagnostics(frame, step))
            try:
                frame = transform.apply_step(
                    frame, step, variables, context=step_context
                )
            except Exception as exc:  # noqa: BLE001
                label = (step.get("operation") or "Paso").replace("_", " ")
                raise _StepFailure(index, label, exc) from exc
        state["frame"] = frame
        state["columns"] = list(frame.columns)
        state["warnings"] = warnings
    except _StepFailure as exc:
        state["error"] = (
            f"El paso {exc.index + 1} ({exc.label}) falló: {exc.cause}"
        )
        state["failed_step"] = exc.index
    except Exception as exc:  # noqa: BLE001
        state["error"] = f"No se pudo aplicar la transformación: {exc}"

    st.session_state[cache_key] = state
    return state


def _render_mapping_stage(
    config: dict,
    schema: list,
    columns: list,
    pipeline_error: str | None,
    token: str,
) -> list:
    st.markdown("**Mapeo al esquema destino**")
    st.caption(
        "Relacioná cada columna destino con una columna del resultado "
        "transformado. El mapeo se aplica después de la transformación."
    )

    if pipeline_error:
        st.warning(
            "La transformación tiene un error, así que las columnas disponibles "
            "pueden estar incompletas."
        )
    elif columns:
        st.caption("Columnas disponibles: " + ", ".join(str(column) for column in columns))
    else:
        st.info("Subí un archivo de ejemplo para ver las columnas transformadas.")

    existing = {
        item.get("target"): item.get("source")
        for item in config.get("mapping") or []
        if item.get("target")
    }
    options = ["(vacío)"] + list(columns)
    if not columns:
        # Sin archivo de ejemplo no podemos validar; conservamos lo guardado.
        for source in existing.values():
            if source and source not in options:
                options.append(source)

    lower_columns = {str(column).lower(): column for column in columns}
    grid_signature = _signature(
        {"columns": list(columns), "schema": [name for name, _, _ in schema]}
    )[:10]

    mapping = []
    for name, _, _ in schema:
        source = existing.get(name)
        if not source or (columns and source not in columns):
            source = (
                name
                if name in columns
                else lower_columns.get(str(name).lower(), "(vacío)")
            )
        if source not in options:
            source = "(vacío)"

        label_col, select_col = st.columns([1.1, 2])
        label_col.markdown(f"**{name}**")
        selected = select_col.selectbox(
            name,
            options,
            index=options.index(source),
            key=f"mapping_{token}_{grid_signature}_{name}",
            label_visibility="collapsed",
        )
        if selected not in ("", "(vacío)"):
            mapping.append({"target": name, "source": selected})

    return mapping


def _build_recipe(
    input_config: dict,
    variables: list,
    steps: list,
    mapping: list,
) -> dict:
    return {
        "input": input_config,
        "variables": variables,
        "steps": steps,
        "mapping": mapping,
    }


def _render_save(
    table_name: str,
    recipe: dict,
    schema: list,
    sample_bytes: bytes | None,
    runtime_variables: dict,
    record: dict | None,
    user_email: str,
) -> None:
    note = st.text_input(
        "Comentario del cambio (opcional)",
        key=f"recipe_note_{table_name}",
    )

    if not st.button("Guardar receta", key=f"save_recipe_{table_name}"):
        return

    errors = transform.validate_recipe(recipe, schema)
    if errors:
        for error in errors:
            st.error(error)
        return

    if sample_bytes:
        with LoadingSpinner("Validando la receta con el archivo de ejemplo...", overlay=True):
            try:
                result = _run_recipe(sample_bytes, recipe, runtime_variables)
            except Exception as exc:  # noqa: BLE001
                st.error(f"No se pudo aplicar la receta: {exc}")
                return
        if not isinstance(result, pd.DataFrame):
            st.error("La receta no devolvió un DataFrame.")
            return

    result = recipe_store.save_recipe(
        table_name=table_name,
        mode=RECIPE_MODE,
        config=recipe,
        user_email=user_email,
        note=note or None,
        expected_version=record["version"] if record else None,
    )

    if result.ok:
        message = result.message
        try:
            code = transform.render_python(recipe)
            path = transform.write_recipe_script(
                table_name,
                code,
                version=result.version,
                user=user_email,
            )
            message = f"{message} Script guardado en {path}."
        except Exception as exc:  # noqa: BLE001
            st.warning(
                "La receta se guardó, pero no se pudo escribir la copia del "
                f"script en Data: {exc}"
            )
        st.session_state["recipe_flash"] = message
        st.rerun()
    elif result.conflict:
        st.error(result.message)
        st.info("Recargá la página para ver los cambios del otro usuario antes de volver a guardar.")
    else:
        st.error(result.message)


def Show():
    table_name = st.session_state.get("recipe_target_table")
    if not table_name:
        st.warning("No se seleccionó ninguna fuente de datos.")
        if st.button("Volver a Fuentes de Datos"):
            st.session_state["current_page"] = "Fuentes de Datos"
            st.rerun()
        return

    user_email = _user_email()
    schema_dict = dbs.import_schema(table_name)
    schema = _target_schema(schema_dict, table_name)
    if not schema:
        st.error(f"No se pudo leer el esquema de '{table_name}'.")
        if st.button("Volver a la tabla"):
            _go_back()
        return

    flash = st.session_state.pop("recipe_flash", None)
    if flash:
        st.success(flash)

    record = recipe_store.get_recipe(table_name)
    config = record["config"] if record else {}
    token = _draft_token(table_name, record)

    if record:
        try:
            script_file = transform.recipe_script_path(table_name)
            if not script_file.exists():
                transform.write_recipe_script(
                    table_name,
                    transform.render_python(record["config"]),
                    version=record["version"],
                    user=record["updated_by"],
                )
        except Exception:  # noqa: BLE001
            pass

    _render_header(table_name, record)

    if record:
        _render_actions(table_name, record, user_email)
        _render_history(table_name, record, user_email)

    if record and not _is_v2_recipe(config):
        st.warning(
            "La receta guardada usa el formato anterior. Esta página guarda "
            "recetas v2: revisá la entrada, los pasos y el mapeo antes de guardar. "
            "Al guardar se reemplaza la receta anterior."
        )

    sample_bytes, sample_name = _render_sample_uploader(table_name)

    steps_key = f"recipe_steps_{token}"
    if steps_key not in st.session_state:
        st.session_state[steps_key] = [
            dict(step) for step in config.get("steps") or []
        ]

    operations = transform.list_operations()

    tab_input, tab_transform, tab_mapping, tab_python = st.tabs(
        ["1 · Entrada", "2 · Transformar", "3 · Mapear", "4 · Python"]
    )

    with tab_input:
        input_config, _ = _render_input_stage(config, sample_bytes, sample_name, token)
        variables = _render_variables_stage(config, token)
        runtime_variables = _render_variable_values(variables, token)

    with tab_transform:
        steps = st.session_state[steps_key]
        recipe_preview = {
            "input": input_config,
            "variables": variables,
            "steps": steps,
        }

        pipeline = (
            _pipeline_state(sample_bytes, recipe_preview, runtime_variables, token)
            if sample_bytes
            else {"frame": None, "columns": [], "error": None}
        )
        steps = _render_steps_stage(
            steps,
            operations,
            pipeline.get("columns") or [],
            token,
            steps_key,
            variables=variables,
            runtime_variables=runtime_variables,
            input_config=input_config,
            sample_bytes=sample_bytes,
        )

        st.markdown("**Vista previa de la transformación**")
        if not sample_bytes:
            st.info("Subí un archivo de ejemplo para ver el resultado de los pasos.")
        elif pipeline.get("error"):
            st.error(pipeline["error"])
        else:
            frame = pipeline.get("frame")
            st.success(
                f"Resultado de los pasos: {len(frame)} filas y "
                f"{len(frame.columns)} columnas."
            )
            for warning in pipeline.get("warnings") or []:
                st.warning(warning)
            DataTable(
                frame.head(50),
                edition_enabled=False,
                num_rows="fixed",
                key=f"transform_preview_{token}",
            )

    with tab_python:
        python_container = st.container()

    with tab_mapping:
        mapping = _render_mapping_stage(
            config,
            schema,
            pipeline.get("columns") or [],
            pipeline.get("error"),
            token,
        )

    base_recipe = {
        "input": input_config,
        "variables": variables,
        "steps": steps,
        "mapping": mapping,
    }
    with python_container:
        _render_python_stage(table_name, base_recipe)

    recipe = _build_recipe(
        input_config,
        variables,
        steps,
        mapping,
    )

    errors = transform.validate_recipe(recipe, schema)
    if errors:
        with st.expander("Revisar la receta antes de guardar"):
            for error in errors:
                st.warning(error)

    _render_save(
        table_name,
        recipe,
        schema,
        sample_bytes,
        runtime_variables,
        record,
        user_email,
    )

    if st.button("Volver a la tabla", key=f"back_{table_name}"):
        _go_back()
