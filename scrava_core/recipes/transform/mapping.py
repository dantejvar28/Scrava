import io
import re
import unicodedata
from difflib import SequenceMatcher

import pandas as pd

from scrava_core.recipes.transform.formulas import FormulaError, evaluate


class RecipeError(ValueError):
    """Receta de transformacion invalida o no aplicable al archivo."""


COLUMN_TYPES = ("text", "number", "date", "boolean")

NUMBER_FORMATS = {
    "1.234,56": {"thousands": ".", "decimal": ","},
    "1,234.56": {"thousands": ",", "decimal": "."},
    "1234.56": {"thousands": None, "decimal": "."},
}

FILTER_OPERATORS = (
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


def default_input() -> dict:
    return {
        "format": "excel",
        "sheet": None,
        "header_row": 0,
        "skip_rows": 0,
        "skip_footer": 0,
        "delimiter": ",",
        "encoding": "utf-8",
    }


def default_recipe() -> dict:
    return {
        "mode": "mapping",
        "input": default_input(),
        "columns": [],
        "derived": [],
        "filters": [],
        "params": [],
        "output_columns": [],
    }


def target_schema(columns: list) -> list:
    """Filtra systemID y columnas autoincrementales del esquema destino."""
    result = []
    for name, column_type, nullable in columns:
        if str(name).lower() == "systemid":
            continue
        if "IDENTITY" in str(column_type).upper():
            continue
        result.append((name, column_type, nullable))
    return result


def list_sheets(raw_bytes: bytes) -> list:
    """Devuelve las hojas del Excel cargado en memoria."""
    try:
        with pd.ExcelFile(io.BytesIO(raw_bytes)) as workbook:
            return list(workbook.sheet_names)
    except Exception as exc:  # noqa: BLE001
        raise RecipeError(f"No se pudo leer el Excel: {exc}") from exc


def read_raw(raw_bytes: bytes, recipe: dict) -> pd.DataFrame:
    """Lee el archivo crudo aplicando formato, hoja, encabezado y recortes."""
    config = {**default_input(), **(recipe.get("input") or {})}
    file_format = str(config.get("format") or "excel").lower()
    header_row = int(config.get("header_row") or 0)
    skip_rows = max(int(config.get("skip_rows") or 0), 0)
    skip_footer = max(int(config.get("skip_footer") or 0), 0)

    if file_format == "csv":
        delimiter = config.get("delimiter") or ","
        if delimiter == "auto":
            delimiter = _sniff_delimiter(raw_bytes)
        encoding = config.get("encoding") or "utf-8"
        try:
            frame = pd.read_csv(
                io.BytesIO(raw_bytes),
                sep=delimiter,
                encoding=encoding,
                header=header_row,
            )
        except Exception as exc:  # noqa: BLE001
            raise RecipeError(f"No se pudo leer el CSV: {exc}") from exc
    else:
        sheet = config.get("sheet")
        read_kwargs = {"header": header_row}
        if sheet not in (None, ""):
            read_kwargs["sheet_name"] = sheet
        try:
            frame = pd.read_excel(io.BytesIO(raw_bytes), **read_kwargs)
        except Exception as exc:  # noqa: BLE001
            raise RecipeError(f"No se pudo leer la hoja indicada: {exc}") from exc

    if skip_rows:
        frame = frame.iloc[skip_rows:]
    if skip_footer:
        frame = frame.iloc[:-skip_footer]

    frame = frame.dropna(how="all").reset_index(drop=True)
    frame.columns = _clean_headers(frame.columns)
    return frame


def _sniff_delimiter(raw_bytes: bytes) -> str:
    import csv

    sample = raw_bytes[:8192].decode("utf-8", errors="replace")
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def _clean_headers(columns) -> list:
    headers = []
    seen = {}
    for index, column in enumerate(columns):
        name = str(column).strip()
        if not name or name.lower().startswith("unnamed"):
            name = f"Columna {index + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 0
        headers.append(name)
    return headers


def _is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _text_value(value):
    if _is_blank(value):
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, pd.Timestamp):
        return value.strftime("%d/%m/%Y")
    return str(value).strip()


def _as_text(series: pd.Series) -> pd.Series:
    return series.map(_text_value)


def _as_number(series: pd.Series, spec: dict) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce")

    thousands = spec.get("thousands")
    decimal = spec.get("decimal") or "."

    text = series.map(lambda value: "" if _is_blank(value) else str(value).strip())
    text = text.str.replace("$", "", regex=False).str.replace(" ", "", regex=False)
    if thousands:
        text = text.str.replace(thousands, "", regex=False)
    if decimal and decimal != ".":
        text = text.str.replace(decimal, ".", regex=False)
    return pd.to_numeric(text, errors="coerce")


def _as_date(series: pd.Series, spec: dict) -> pd.Series:
    date_format = spec.get("format") or None
    dayfirst = bool(spec.get("dayfirst", True))
    return pd.to_datetime(series, dayfirst=dayfirst, format=date_format, errors="coerce")


def _as_boolean(series: pd.Series) -> pd.Series:
    truthy = {"1", "si", "sí", "true", "yes", "y", "verdadero"}
    falsy = {"0", "no", "false", "n", "falso"}
    normalized = series.astype("string").str.strip().str.lower()
    return normalized.map(
        lambda value: True
        if value in truthy
        else (False if value in falsy else None)
    )


def _cast(series: pd.Series, spec: dict) -> pd.Series:
    column_type = (spec.get("type") or "text").lower()
    if column_type == "number":
        return _as_number(series, spec)
    if column_type == "date":
        return _as_date(series, spec)
    if column_type == "boolean":
        return _as_boolean(series)
    return _as_text(series)


def _cast_scalar(value, spec: dict):
    if value in (None, ""):
        return None
    scalar = pd.Series([value])
    return _cast(scalar, spec).iloc[0]


def _apply_default(series: pd.Series, spec: dict) -> pd.Series:
    default = spec.get("default")
    if default in (None, ""):
        return series
    default_value = _cast_scalar(default, spec)
    return series.where(~series.isna(), default_value)


def _column_series(frame: pd.DataFrame, spec: dict) -> pd.Series:
    source = spec.get("source")
    constant = spec.get("constant")

    if source not in (None, ""):
        if source not in frame.columns:
            raise RecipeError(
                f"La columna origen '{source}' no existe en el archivo. "
                f"Disponibles: {', '.join(map(str, frame.columns))}"
            )
        return frame[source].copy()

    if constant is not None:
        return pd.Series([constant] * len(frame), index=frame.index)

    return pd.Series([None] * len(frame), index=frame.index)


def _coerce_filter_value(series: pd.Series, value):
    if isinstance(value, (list, tuple, set)):
        return [_coerce_filter_value(series, item) for item in value]
    if isinstance(value, str) and not value.strip():
        return value
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(value, errors="coerce")
    if pd.api.types.is_numeric_dtype(series):
        try:
            number = float(str(value).replace(",", "."))
            return int(number) if number.is_integer() else number
        except (TypeError, ValueError):
            return value
    return value


def _filter_mask(series: pd.Series, operator: str, value) -> pd.Series:
    if operator == "is_null":
        return series.isna()
    if operator == "not_null":
        return series.notna()
    if operator == "in":
        values = value if isinstance(value, (list, tuple, set)) else [value]
        return series.isin(_coerce_filter_value(series, values))
    if operator == "not_in":
        values = value if isinstance(value, (list, tuple, set)) else [value]
        return ~series.isin(_coerce_filter_value(series, values))
    if operator == "contains":
        return series.astype("string").str.contains(str(value), case=False, na=False, regex=False)

    value = _coerce_filter_value(series, value)
    comparators = {
        "==": lambda left, right: left == right,
        "!=": lambda left, right: left != right,
        ">": lambda left, right: left > right,
        ">=": lambda left, right: left >= right,
        "<": lambda left, right: left < right,
        "<=": lambda left, right: left <= right,
    }
    comparator = comparators.get(operator)
    if comparator is None:
        raise RecipeError(f"Operador de filtro no soportado: {operator}")
    return comparator(series, value)


def _cast_derived(series: pd.Series, spec: dict) -> pd.Series:
    column_type = (spec.get("type") or "text").lower()
    if column_type == "number":
        return pd.to_numeric(series, errors="coerce")
    if column_type == "date":
        return pd.to_datetime(series, errors="coerce")
    if column_type == "boolean":
        return series.astype("boolean")
    return _as_text(series)


def apply_mapping(frame: pd.DataFrame, recipe: dict, params: dict | None = None) -> pd.DataFrame:
    """Aplica mapeo de columnas, derivadas y filtros sobre el DataFrame crudo."""
    params = params or {}
    specs = recipe.get("columns") or []
    if not specs:
        raise RecipeError("La receta no tiene columnas configuradas.")

    result = pd.DataFrame(index=frame.index)
    used_targets = set()

    for spec in specs:
        target = (spec.get("target") or "").strip()
        if not target:
            raise RecipeError("Hay una columna destino sin nombre.")
        if target in used_targets:
            raise RecipeError(f"La columna destino '{target}' esta repetida.")
        used_targets.add(target)

        series = _column_series(frame, spec)
        if spec.get("trim"):
            series = series.map(lambda value: value.strip() if isinstance(value, str) else value)
        if spec.get("upper"):
            series = series.map(lambda value: value.upper() if isinstance(value, str) else value)
        if spec.get("lower"):
            series = series.map(lambda value: value.lower() if isinstance(value, str) else value)

        series = _cast(series, spec)
        series = _apply_default(series, spec)
        result[target] = series

    context = {column: result[column] for column in result.columns}
    context.update(params)

    for spec in recipe.get("derived") or []:
        target = (spec.get("target") or "").strip()
        expression = (spec.get("expr") or "").strip()
        if not target or not expression:
            raise RecipeError("Cada columna derivada necesita nombre y expresion.")
        if target in result.columns:
            raise RecipeError(f"La columna derivada '{target}' ya existe.")

        try:
            value = evaluate(expression, context)
        except FormulaError as exc:
            raise RecipeError(f"Error en la formula de '{target}': {exc}") from exc

        if isinstance(value, pd.Series):
            series = value.reindex(result.index)
        else:
            series = pd.Series([value] * len(result), index=result.index)

        series = _cast_derived(series, spec)
        result[target] = series
        context[target] = result[target]

    filter_mask = pd.Series(True, index=frame.index)
    for item in recipe.get("filters") or []:
        column = item.get("column")
        if column in result.columns:
            series = result[column]
        elif column in frame.columns:
            series = frame[column]
        else:
            raise RecipeError(f"El filtro usa una columna inexistente: {column}")
        mask = _filter_mask(series, item.get("op"), item.get("value"))
        filter_mask &= mask.reindex(frame.index, fill_value=False)

    if not filter_mask.all():
        result = result[filter_mask.values].reset_index(drop=True)

    output_columns = [column for column in (recipe.get("output_columns") or []) if column]
    if output_columns:
        missing = [column for column in output_columns if column not in result.columns]
        if missing:
            raise RecipeError(f"Faltan columnas de salida: {', '.join(missing)}")
        result = result[output_columns]

    return result.reset_index(drop=True)


def apply_recipe(raw_bytes: bytes, recipe: dict, params: dict | None = None) -> tuple:
    """Devuelve (DataFrame crudo, DataFrame transformado)."""
    raw = read_raw(raw_bytes, recipe)
    transformed = apply_mapping(raw, recipe, params)
    return raw, transformed


def apply_output_map(frame: pd.DataFrame, output_map: dict | None, target_columns: list) -> pd.DataFrame:
    """Alinea la salida de una funcion custom con el esquema destino."""
    mapping = output_map or {}
    result = pd.DataFrame(index=frame.index)
    missing = []

    for target in target_columns:
        source = mapping.get(target) or target
        if source in frame.columns:
            result[target] = frame[source]
        else:
            missing.append(target)

    if missing:
        raise RecipeError(
            "La transformacion no devolvio columnas para: " + ", ".join(missing)
        )

    return result.reset_index(drop=True)


def validate_recipe(recipe: dict, schema: list) -> list:
    """Valida la receta contra el esquema destino. Devuelve una lista de errores."""
    errors = []
    schema_names = {name for name, _, _ in schema}

    if (recipe.get("mode") or "mapping") != "mapping":
        return ["validate_recipe solo aplica a recetas de mapeo."]

    specs = recipe.get("columns") or []
    if not specs:
        errors.append("Agrega al menos una columna al mapeo.")

    targets = set()
    nullable_by_name = {name: nullable for name, _, nullable in schema}
    for spec in specs:
        target = (spec.get("target") or "").strip()
        if not target:
            errors.append("Hay una columna destino sin nombre.")
            continue
        if target in targets:
            errors.append(f"La columna '{target}' esta repetida.")
        targets.add(target)
        if target not in schema_names:
            errors.append(f"'{target}' no existe en la tabla destino.")
        has_value = spec.get("source") not in (None, "") or spec.get("constant") is not None
        has_default = spec.get("default") not in (None, "")
        if not has_value and not has_default and nullable_by_name.get(target) == "NO":
            errors.append(f"'{target}' es obligatoria y no tiene columna origen ni valor por defecto.")

    for spec in recipe.get("derived") or []:
        target = (spec.get("target") or "").strip()
        if not target:
            errors.append("Hay una columna derivada sin nombre.")
            continue
        if target in targets:
            errors.append(f"La columna derivada '{target}' ya existe en el mapeo.")
        targets.add(target)
        if target not in schema_names:
            errors.append(f"'{target}' no existe en la tabla destino.")

    missing = [column for column in schema_names - targets if column != "systemID"]
    if missing:
        errors.append(f"Faltan columnas del esquema destino: {', '.join(sorted(missing))}")

    for item in recipe.get("filters") or []:
        if item.get("op") not in FILTER_OPERATORS:
            errors.append(f"Operador de filtro invalido: {item.get('op')}")

    for param in recipe.get("params") or []:
        if not (param.get("name") or "").strip():
            errors.append("Hay un parametro sin nombre.")

    return errors


def _normalize_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "", text)


def suggest_mapping(targets: list, sources: list) -> dict:
    """Sugiere una columna origen para cada columna destino."""
    normalized_sources = {source: _normalize_name(source) for source in sources}
    suggestions = {}

    for target in targets:
        normalized_target = _normalize_name(target)
        match = None

        for source, normalized_source in normalized_sources.items():
            if normalized_source and normalized_source == normalized_target:
                match = source
                break

        if match is None:
            best_score = 0.0
            for source, normalized_source in normalized_sources.items():
                if not normalized_source:
                    continue
                score = SequenceMatcher(None, normalized_target, normalized_source).ratio()
                if score > best_score:
                    best_score = score
                    match = source
            if best_score < 0.72:
                match = None

        suggestions[target] = match

    return suggestions


def value_to_text(value) -> str:
    if _is_blank(value):
        return ""
    if isinstance(value, pd.Timestamp):
        return value.strftime("%d/%m/%Y")
    return str(value)
