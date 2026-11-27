"""Catalogo de operaciones del motor de recetas v2.

Cada paso de una receta se ejecuta con :func:`apply_step`. Las operaciones
trabajan solo con pandas/numpy y no conocen Streamlit ni la base de datos.

Un paso tiene la forma::

    {"id": "paso-1", "operation": "filter_rows", "params": {...}}

``id`` es un identificador libre del paso (para la UI); ``operation`` debe
existir en :func:`list_operations`.

Los valores de ``params`` pueden referenciar variables resueltas con la
sintaxis ``{{nombre}}``. Si el valor completo es ``"{{tc}}"`` se reemplaza por
el valor tipado (numero, fecha, etc.); dentro de un texto se interpola como
texto.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd

from scrava_core.recipes.transform.formulas import FormulaError, evaluate
from scrava_core.recipes.transform.mapping import (
    COLUMN_TYPES,
    FILTER_OPERATORS,
    RecipeError,
    _cast,
    _clean_headers,
    _filter_mask,
    _is_blank,
)

CATEGORY_ORDER = ("Filas", "Columnas", "Estructura", "Cálculos")

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")


@dataclass
class StepContext:
    """Datos externos que algunas operaciones necesitan.

    ``raw_bytes``/``input_config`` permiten leer otras hojas y
    ``data_provider`` inyecta la lectura de tablas SQL desde la UI (el motor no
    abre conexiones por si mismo).
    """

    raw_bytes: bytes | None = None
    input_config: dict = field(default_factory=dict)
    data_provider: Callable | None = None


@dataclass(frozen=True)
class OperationSpec:
    id: str
    label: str
    category: str
    func: Callable
    required: tuple = ()
    params: tuple = ()
    description: str = ""


_OPERATIONS: dict[str, OperationSpec] = {}

# Alias de compatibilidad con recetas anteriores (no se muestran en el catalogo).
_OPERATION_ALIASES = {
    "filter_columns": "columns_by_pattern",
    "filter_latest_period": "keep_latest_period",
    "keep_last_period": "keep_latest_period",
}


def _operation(
    operation_id: str,
    label: str,
    category: str,
    *,
    required: tuple = (),
    params: tuple = (),
    description: str = "",
):
    def decorator(func):
        if operation_id in _OPERATIONS:
            raise ValueError(f"La operacion '{operation_id}' ya esta registrada.")
        _OPERATIONS[operation_id] = OperationSpec(
            id=operation_id,
            label=label,
            category=category,
            func=func,
            required=tuple(required),
            params=tuple(params),
            description=description,
        )
        return func

    return decorator


def list_operations() -> list:
    """Devuelve el catalogo de operaciones disponible para la UI."""
    order = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    specs = sorted(
        _OPERATIONS.values(),
        key=lambda spec: (order.get(spec.category, 99), spec.label.lower()),
    )
    return [
        {
            "id": spec.id,
            "label": spec.label,
            "category": spec.category,
            "description": spec.description,
            "params": list(spec.params),
            "required": list(spec.required),
        }
        for spec in specs
    ]


def get_operation(operation_id: str) -> OperationSpec:
    key = str(operation_id or "")
    key = _OPERATION_ALIASES.get(key, key)
    spec = _OPERATIONS.get(key)
    if spec is None:
        raise RecipeError(f"Operacion desconocida: {operation_id!r}.")
    return spec


def operation_ids() -> list:
    return list(_OPERATIONS)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_placeholders(value, variables: dict):
    if isinstance(value, str):
        exact = _PLACEHOLDER.fullmatch(value.strip())
        if exact:
            name = exact.group(1)
            if name not in variables:
                raise RecipeError(f"La variable '{{{{{name}}}}}' no esta definida.")
            return variables[name]

        def replace(match):
            name = match.group(1)
            if name not in variables:
                raise RecipeError(f"La variable '{{{{{name}}}}}' no esta definida.")
            resolved = variables[name]
            return "" if resolved is None else str(resolved)

        return _PLACEHOLDER.sub(replace, value)

    if isinstance(value, list):
        return [_resolve_placeholders(item, variables) for item in value]
    if isinstance(value, tuple):
        return tuple(_resolve_placeholders(item, variables) for item in value)
    if isinstance(value, dict):
        return {key: _resolve_placeholders(item, variables) for key, item in value.items()}
    return value


def _as_list(value) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item) != ""]
    return [str(value)]


def _require_columns(frame: pd.DataFrame, columns, parameter: str = "columns") -> list:
    names = _as_list(columns)
    missing = [name for name in names if name not in frame.columns]
    if missing:
        raise RecipeError(
            f"El parametro '{parameter}' usa columnas inexistentes: "
            f"{', '.join(missing)}. Disponibles: {', '.join(map(str, frame.columns))}"
        )
    return names


def _blank_mask(frame: pd.DataFrame) -> pd.DataFrame:
    mapper = getattr(frame, "map", None)
    if mapper is not None:
        return mapper(_is_blank)
    return frame.applymap(_is_blank)  # pandas < 2.1


def _flatten_columns(columns) -> list:
    if not getattr(columns, "nlevels", 1) or columns.nlevels == 1:
        return [str(column) for column in columns]
    flattened = []
    for column in columns:
        parts = [str(part) for part in column if str(part) not in ("", "nan", "None")]
        flattened.append("_".join(parts) if parts else "valor")
    return flattened


def _text_join(row, separator: str, skip_empty: bool) -> str:
    values = []
    for value in row:
        if _is_blank(value):
            if skip_empty:
                continue
            values.append("")
        else:
            values.append(str(value).strip())
    return separator.join(values)


def _is_text_series(series: pd.Series) -> bool:
    return bool(
        pd.api.types.is_object_dtype(series)
        or pd.api.types.is_string_dtype(series)
    )


def match_series(series: pd.Series, trim: bool = False, ignore_case: bool = False):
    """Vista de la serie usada para comparar valores en los reemplazos.

    Con ``trim`` ignora espacios al inicio/fin y con ``ignore_case`` compara
    sin distinguir mayusculas. Los valores originales no se modifican: solo se
    normaliza la copia que se usa para buscar coincidencias. En columnas que no
    son de texto (numeros, fechas) se devuelve la serie original porque esos
    ajustes no aplican.
    """
    if not trim and not ignore_case:
        return series
    if not _is_text_series(series):
        return series
    text = series.astype("string")
    if trim:
        text = text.str.strip()
    if ignore_case:
        text = text.str.casefold()
    return text


def normalize_match_key(key, trim: bool = False, ignore_case: bool = False):
    """Normaliza una clave de reemplazo igual que ``match_series``."""
    if not trim and not ignore_case:
        return key
    text = str(key)
    if trim:
        text = text.strip()
    if ignore_case:
        text = text.casefold()
    return text


def coerce_key_for_series(key, series: pd.Series):
    """Adapta la clave al tipo de la columna para que ``0`` matchee ``0.0``."""
    if _is_text_series(series) or not isinstance(key, str):
        return key
    if pd.api.types.is_numeric_dtype(series):
        try:
            return pd.to_numeric(pd.Series([key])).iloc[0]
        except (TypeError, ValueError):
            return key
    return key


def replace_exact_series(
    series: pd.Series,
    replacements: dict,
    *,
    trim: bool = False,
    ignore_case: bool = False,
) -> pd.Series:
    """Reemplaza valores exactos permitiendo cambiar de tipo sin FutureWarning.

    Se aplica de forma simultanea sobre el valor original (no encadena
    reemplazos) y devuelve una serie con los valores destino en su tipo
    original: ``{"January": 1}`` deja el entero ``1``, no ``"1"``.

    Las claves nulas (``None``/``NaN``) reemplazan los valores nulos. Las filas
    sin coincidencia conservan su valor y, si no hay ninguna coincidencia, se
    devuelve la serie original sin tocar su dtype.

    ``trim`` ignora espacios al inicio/fin y ``ignore_case`` ignora
    mayusculas/minusculas al comparar; el valor original no se recorta.
    """
    if not isinstance(series, pd.Series):
        raise RecipeError("replace_exact_series espera una Serie de pandas.")
    replacements = dict(replacements or {})
    if not replacements:
        return series.copy()

    comparable = match_series(series, trim=trim, ignore_case=ignore_case)
    text_mode = _is_text_series(series)
    masks = []
    matched = pd.Series(False, index=series.index)
    for key, value in replacements.items():
        try:
            blank_key = bool(pd.isna(key))
        except (TypeError, ValueError):
            blank_key = False

        if blank_key:
            mask = series.isna()
        else:
            comparable_key = (
                normalize_match_key(key, trim=trim, ignore_case=ignore_case)
                if text_mode
                else coerce_key_for_series(key, series)
            )
            mask = comparable.eq(comparable_key)
            mask = mask.fillna(False).astype(bool)
        masks.append((mask, value))
        matched = matched | mask

    if not matched.any():
        return series.copy()

    result = series.astype(object).copy()
    for mask, value in masks:
        if mask.any():
            result.loc[mask] = value

    try:
        result = result.infer_objects()
    except (TypeError, ValueError):
        pass

    # Si el origen era StringDtype y todos los destinos son texto/nulos,
    # conservamos el dtype de texto.
    targets = list(replacements.values())
    if isinstance(series.dtype, pd.StringDtype) and all(
        value is None or isinstance(value, str) for value in targets
    ):
        return result.astype("string")
    return result


def fill_nulls(series: pd.Series, value):
    """Rellena nulos y textos vacios respetando el tipo cuando es posible."""
    if value in (None, ""):
        return series
    if pd.api.types.is_numeric_dtype(series):
        try:
            value = pd.to_numeric(pd.Series([value])).iloc[0]
        except (TypeError, ValueError):
            pass
    elif pd.api.types.is_datetime64_any_dtype(series):
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.notna(parsed):
            value = parsed

    result = series.fillna(value)
    if pd.api.types.is_object_dtype(result) or pd.api.types.is_string_dtype(result):
        blanks = result.astype("string").str.strip().eq("")
        result = result.mask(blanks, value)
    return result


def _apply_filter(frame: pd.DataFrame, params: dict) -> pd.DataFrame:
    column = params.get("column")
    if column in (None, ""):
        raise RecipeError("El filtro necesita una columna.")
    _require_columns(frame, [column], "column")
    operator = params.get("operator") or params.get("op") or "=="
    if operator not in FILTER_OPERATORS:
        raise RecipeError(f"Operador de filtro no soportado: {operator}")
    mask = _filter_mask(frame[column], operator, params.get("value"))
    return frame[mask.fillna(False)].reset_index(drop=True)


# ---------------------------------------------------------------------------
# Filas
# ---------------------------------------------------------------------------


@_operation(
    "drop_empty_rows",
    "Quitar filas vacias",
    "Filas",
    params=("how",),
    description="Elimina filas completamente vacias (how=all) o con algun vacio (how=any).",
)
def _drop_empty_rows(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    how = str(params.get("how") or "all").lower()
    if how not in ("all", "any"):
        raise RecipeError("El parametro 'how' debe ser 'all' o 'any'.")
    mask = _blank_mask(frame)
    drop = mask.all(axis=1) if how == "all" else mask.any(axis=1)
    return frame.loc[~drop].reset_index(drop=True)


@_operation(
    "drop_rows",
    "Quitar filas por posicion",
    "Filas",
    required=(),
    params=("start", "count", "rows"),
    description="Quita filas por posicion (0 = primera fila de datos) o una lista de posiciones.",
)
def _drop_rows(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    rows = params.get("rows")
    if rows is not None and rows != "":
        positions = [int(value) for value in _as_list(rows)]
    else:
        start = int(params.get("start", 0))
        if start < 0:
            raise RecipeError("'start' no puede ser negativo.")
        count = params.get("count", params.get("n", 1))
        if count is None:
            positions = list(range(start, len(frame)))
        else:
            count = int(count)
            if count < 0:
                raise RecipeError("'count' no puede ser negativo.")
            positions = list(range(start, min(start + count, len(frame))))
    keep = [index for index in range(len(frame)) if index not in set(positions)]
    return frame.iloc[keep].reset_index(drop=True)


@_operation(
    "skip_top_rows",
    "Quitar filas del inicio",
    "Filas",
    params=("rows",),
    description="Quita las primeras N filas (por ejemplo filas de titulo).",
)
def _skip_top_rows(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    rows = int(params.get("rows", params.get("n", 1)) or 0)
    if rows < 0:
        raise RecipeError("'rows' no puede ser negativo.")
    return frame.iloc[rows:].reset_index(drop=True)


@_operation(
    "skip_bottom_rows",
    "Quitar filas del final",
    "Filas",
    params=("rows",),
    description="Quita las ultimas N filas (por ejemplo totales o notas al pie).",
)
def _skip_bottom_rows(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    rows = int(params.get("rows", params.get("n", 1)) or 0)
    if rows < 0:
        raise RecipeError("'rows' no puede ser negativo.")
    if rows == 0:
        return frame.copy()
    return frame.iloc[:-rows].reset_index(drop=True)


@_operation(
    "keep_latest_period",
    "Conservar periodo mas reciente",
    "Filas",
    params=("date_column", "year_column", "period_column", "dayfirst", "format"),
    description=(
        "Conserva solo las filas del periodo maximo global y descarta filas con "
        "periodo nulo. Usa 'date_column' (fecha) o 'year_column' + "
        "'period_column' (numeros, ej. anio y mes). Si hay empate conserva todas."
    ),
)
def _keep_latest_period(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    date_column = params.get("date_column")
    year_column = params.get("year_column")
    period_column = params.get("period_column") or params.get("month_column")

    if date_column not in (None, ""):
        _require_columns(frame, [date_column], "date_column")
        dates = pd.to_datetime(
            frame[date_column],
            errors="coerce",
            dayfirst=bool(params.get("dayfirst", True)),
            format=params.get("format") or None,
        )
        valid = dates.notna()
        if not valid.any():
            return frame.iloc[0:0].copy().reset_index(drop=True)
        latest = dates[valid].max()
        mask = valid & dates.eq(latest)
        return frame[mask.fillna(False)].reset_index(drop=True)

    if year_column in (None, "") or period_column in (None, ""):
        raise RecipeError(
            "Indica 'date_column' o los parametros 'year_column' y 'period_column'."
        )

    _require_columns(frame, [year_column], "year_column")
    _require_columns(frame, [period_column], "period_column")
    years = pd.to_numeric(frame[year_column], errors="coerce")
    periods = pd.to_numeric(frame[period_column], errors="coerce")
    valid = years.notna() & periods.notna()
    if not valid.any():
        return frame.iloc[0:0].copy().reset_index(drop=True)

    latest_year = years[valid].max()
    same_year = valid & years.eq(latest_year)
    latest_period = periods[same_year].max()
    mask = same_year & periods.eq(latest_period)
    return frame[mask.fillna(False)].reset_index(drop=True)


def keep_max_rows(frame: pd.DataFrame, column) -> pd.DataFrame:
    """Conserva las filas donde ``column`` alcanza su valor maximo global.

    Si la columna es de texto pero todos sus valores no nulos se pueden leer
    como numeros (ej. "9", "10"), compara numericamente para que 10 gane a 9.
    En otro caso compara como texto, lo que funciona con ISO week ("2026-W45").
    """
    if column in (None, ""):
        raise RecipeError("Indica la columna de la que se toma el mayor valor.")
    _require_columns(frame, [column], "column")
    series = frame[column]

    comparable = series
    numeric_types = (pd.api.types.is_numeric_dtype, pd.api.types.is_datetime64_any_dtype)
    if not any(check(series) for check in numeric_types):
        numeric = pd.to_numeric(series, errors="coerce")
        present = series.notna()
        if present.any() and numeric[present].notna().all():
            comparable = numeric

    valid = comparable.notna()
    if not valid.any():
        return frame.iloc[0:0].copy().reset_index(drop=True)

    latest = comparable[valid].max()
    mask = valid & comparable.eq(latest)
    return frame[mask.fillna(False)].reset_index(drop=True)


@_operation(
    "keep_max_value",
    "Conservar solo el mayor valor",
    "Filas",
    required=("column",),
    params=("column",),
    description=(
        "Conserva unicamente las filas donde la columna elegida tiene su valor "
        "maximo. Sirve para quedarse con la ultima semana (IsoYearWeek), el "
        "ultimo anio o la version mas reciente, sea numerica o texto."
    ),
)
def _keep_max_value(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    column = params.get("column") or params.get("columns")
    if isinstance(column, (list, tuple)):
        column = column[0] if column else None
    return keep_max_rows(frame, column)


@_operation(
    "filter_rows",
    "Filtrar filas",
    "Filas",
    required=("column",),
    params=("column", "operator", "value"),
    description=(
        "Filtra por columna y operador (==, !=, >, >=, <, <=, in, not_in, "
        "contains, is_null, not_null)."
    ),
)
def _filter_rows(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    return _apply_filter(frame, params)


@_operation(
    "sort_rows",
    "Ordenar filas",
    "Filas",
    params=("columns", "ascending", "na_position"),
    description="Ordena por una o varias columnas.",
)
def _sort_rows(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _require_columns(frame, params.get("columns") or params.get("by"))
    if not columns:
        raise RecipeError("Indica al menos una columna para ordenar.")
    ascending = params.get("ascending", True)
    na_position = params.get("na_position") or "last"
    if na_position not in ("first", "last"):
        raise RecipeError("'na_position' debe ser 'first' o 'last'.")
    result = frame.sort_values(
        by=columns, ascending=ascending, na_position=na_position, kind="stable"
    )
    return result.reset_index(drop=True)


@_operation(
    "drop_duplicates",
    "Quitar duplicados",
    "Filas",
    params=("columns", "keep"),
    description="Elimina filas duplicadas (por todas las columnas o por una lista).",
)
def _drop_duplicates(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = params.get("columns") or params.get("subset")
    subset = _require_columns(frame, columns) if columns else None
    keep = params.get("keep", "first")
    if isinstance(keep, str) and keep.lower() in ("none", "false"):
        keep = False
    if keep not in ("first", "last", False):
        raise RecipeError("'keep' debe ser 'first', 'last' o False.")
    return frame.drop_duplicates(subset=subset, keep=keep).reset_index(drop=True)


@_operation(
    "fill_missing",
    "Rellenar vacios",
    "Filas",
    params=("columns", "method", "value"),
    description=(
        "Rellena vacios con un valor o por metodo: ffill, bfill, mean, median, mode."
    ),
)
def _fill_missing(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    result = frame.copy()
    columns = _as_list(params.get("columns")) or list(result.columns)
    _require_columns(result, columns)
    method = str(params.get("method") or params.get("strategy") or "value").lower()

    if method == "value":
        if "value" not in params:
            raise RecipeError("Falta el valor para rellenar.")
        value = params.get("value")
        result[columns] = result[columns].fillna(value)
    elif method in ("ffill", "bfill"):
        result[columns] = getattr(result[columns], method)()
    elif method in ("mean", "median"):
        for column in columns:
            series = pd.to_numeric(result[column], errors="coerce")
            if method == "mean":
                replacement = series.mean()
            else:
                replacement = series.median()
            result[column] = result[column].where(result[column].notna(), replacement)
    elif method == "mode":
        for column in columns:
            modes = result[column].dropna().mode()
            if not modes.empty:
                result[column] = result[column].where(result[column].notna(), modes.iloc[0])
    else:
        raise RecipeError(
            "Metodo de relleno no soportado. Usa value, ffill, bfill, mean, median o mode."
        )
    return result


def _normalize_aggregations(params: dict) -> dict:
    raw = params.get("aggregations") or params.get("aggs") or params.get("agg") or {}
    named = {}

    def add(target, column, function):
        target = str(target or "").strip()
        if not target:
            raise RecipeError("Cada agregacion necesita un nombre destino.")
        if not column:
            raise RecipeError(f"La agregacion '{target}' no tiene columna.")
        named[target] = (str(column), str(function or "sum").lower())

    if isinstance(raw, dict):
        for target, spec in raw.items():
            if isinstance(spec, dict):
                add(target, spec.get("column"), spec.get("function"))
            elif isinstance(spec, (list, tuple)) and len(spec) >= 2:
                add(target, spec[0], spec[1])
            else:
                add(target, target, spec)
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, dict):
                raise RecipeError("Cada agregacion debe ser un objeto.")
            add(
                item.get("target") or item.get("name"),
                item.get("column") or item.get("source"),
                item.get("function") or item.get("agg"),
            )
    else:
        raise RecipeError("'aggregations' debe ser un objeto o una lista.")

    if not named:
        raise RecipeError("Indica al menos una agregacion.")
    return named


@_operation(
    "group_by",
    "Agrupar filas",
    "Filas",
    required=("by",),
    params=("by", "aggregations", "dropna"),
    description="Agrupa por columnas y calcula agregaciones con nombre destino.",
)
def _group_by(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    by = _require_columns(frame, params.get("by"), "by")
    if not by:
        raise RecipeError("Indica al menos una columna para agrupar.")
    dropna = bool(params.get("dropna", True))
    named = _normalize_aggregations(params)

    available = [column for column in frame.columns if column not in by]
    for target, (column, function) in list(named.items()):
        if column not in frame.columns:
            numeric = [
                name
                for name in available
                if pd.api.types.is_numeric_dtype(frame[name])
            ]
            if len(numeric) == 1:
                named[target] = (numeric[0], function)

    for target, (column, _) in named.items():
        _require_columns(frame, [column], f"aggregations.{target}")

    try:
        grouped = frame.groupby(by, dropna=dropna, sort=False).agg(**named)
    except (KeyError, ValueError, TypeError) as exc:
        raise RecipeError(f"No se pudo agrupar: {exc}") from exc
    return grouped.reset_index()


@_operation(
    "promote_header",
    "Promover fila a encabezado",
    "Estructura",
    params=("row", "clean", "drop_rows"),
    description=(
        "Usa la fila indicada (0 = primera fila de datos) como encabezado y "
        "descarta las filas anteriores."
    ),
)
def _promote_header(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    row = int(params.get("row", 0))
    if row < 0 or row >= len(frame):
        raise RecipeError(
            f"La fila {row} no existe; el DataFrame tiene {len(frame)} filas."
        )
    headers = frame.iloc[row].tolist()
    result = frame.iloc[row + 1:].copy()
    result.columns = _clean_headers(headers) if params.get("clean", True) else headers
    return result.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Columnas
# ---------------------------------------------------------------------------


@_operation(
    "select_columns",
    "Seleccionar columnas",
    "Columnas",
    required=("columns",),
    params=("columns",),
    description="Conserva solo las columnas indicadas, en ese orden.",
)
def _select_columns(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _require_columns(frame, params.get("columns"))
    if not columns:
        raise RecipeError("Indica al menos una columna para conservar.")
    return frame[columns].copy()


@_operation(
    "remove_columns",
    "Quitar columnas",
    "Columnas",
    required=("columns",),
    params=("columns", "ignore_missing"),
    description="Elimina las columnas indicadas.",
)
def _remove_columns(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _as_list(params.get("columns"))
    if not columns:
        raise RecipeError("Indica al menos una columna para quitar.")
    if not params.get("ignore_missing"):
        _require_columns(frame, columns)
    result = frame.drop(columns=columns, errors="ignore")
    return result.reset_index(drop=True)


@_operation(
    "reorder_columns",
    "Reordenar columnas",
    "Columnas",
    required=("columns",),
    params=("columns", "position"),
    description="Mueve las columnas indicadas al inicio o al final, conservando el resto.",
)
def _reorder_columns(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _require_columns(frame, params.get("columns"))
    if not columns:
        raise RecipeError("Indica al menos una columna para reordenar.")
    rest = [column for column in frame.columns if column not in columns]
    order = columns + rest if (params.get("position") or "first") == "first" else rest + columns
    return frame[order].copy()


@_operation(
    "rename_columns",
    "Renombrar columnas",
    "Columnas",
    params=("mapping", "old", "new"),
    description=(
        "Renombra columnas usando un objeto {origen: destino}, una lista o "
        "los parametros old/new."
    ),
)
def _rename_columns(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    raw = params.get("mapping") or params.get("columns") or {}
    mapping = {}
    if isinstance(raw, dict):
        mapping = {str(key): str(value) for key, value in raw.items()}
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, dict):
                raise RecipeError("Cada renombrado debe ser un objeto {source, target}.")
            source = item.get("source") or item.get("from")
            target = item.get("target") or item.get("to")
            if source in (None, "") or target in (None, ""):
                raise RecipeError("Cada renombrado necesita origen y destino.")
            mapping[str(source)] = str(target)
    elif raw:
        raise RecipeError("'mapping' debe ser un objeto o una lista.")

    if params.get("old") not in (None, ""):
        if params.get("new") in (None, ""):
            raise RecipeError("El renombrado necesita 'old' y 'new'.")
        mapping[str(params["old"])] = str(params["new"])

    if not mapping:
        raise RecipeError("El renombrado esta vacio.")
    if not params.get("ignore_missing"):
        _require_columns(frame, list(mapping), "mapping")
    return frame.rename(columns=mapping).copy()


@_operation(
    "duplicate_column",
    "Duplicar columna",
    "Columnas",
    required=("source", "target"),
    params=("source", "target", "position", "overwrite"),
    description="Copia una columna en una nueva.",
)
def _duplicate_column(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    source = params.get("source")
    target = params.get("target") or params.get("new_name")
    _require_columns(frame, [source], "source")
    if target in frame.columns and not params.get("overwrite"):
        raise RecipeError(f"La columna destino '{target}' ya existe.")

    result = frame.copy()
    result[target] = result[source]
    position = params.get("position")
    if position is not None:
        position = int(position)
        series = result.pop(target)
        result.insert(max(0, min(position, len(result.columns))), target, series)
    return result


@_operation(
    "split_column",
    "Separar columna",
    "Columnas",
    required=("column",),
    params=("column", "separator", "into", "regex", "limit", "drop"),
    description="Separa una columna en varias usando un separador.",
)
def _split_column(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    column = params.get("column")
    _require_columns(frame, [column], "column")
    separator = params.get("separator", params.get("sep"))
    regex = bool(params.get("regex", False))
    delimiter = params.get("delimiter")
    if separator in (None, "") and delimiter not in (None, ""):
        separator = delimiter
    limit = params.get("limit", -1)
    limit = int(limit) if limit is not None else -1

    series = frame[column].astype("string")
    if separator in (None, ""):
        parts = series.str.split(expand=True)
    else:
        parts = series.str.split(
            str(separator), n=limit, expand=True, regex=regex
        )

    names = _as_list(
        params.get("into") or params.get("names") or params.get("new_columns")
    )
    if not names:
        names = [f"{column}_{index + 1}" for index in range(parts.shape[1])]
    if len(names) < parts.shape[1]:
        names += [f"{column}_{index + 1}" for index in range(len(names), parts.shape[1])]

    result = frame.copy()
    for index, name in enumerate(names):
        if index < parts.shape[1]:
            result[name] = parts.iloc[:, index].values
        else:
            result[name] = pd.NA
    if params.get("drop", True):
        result = result.drop(columns=[column])
    return result


@_operation(
    "merge_columns",
    "Unir columnas",
    "Columnas",
    required=("columns", "target"),
    params=("columns", "target", "separator", "skip_empty", "drop"),
    description="Combina varias columnas en una sola columna de texto.",
)
def _merge_columns(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _require_columns(
        frame, params.get("columns") or params.get("sources")
    )
    target = params.get("target") or params.get("new_name")
    if not target:
        raise RecipeError("Falta el nombre de la columna destino.")
    if not columns:
        raise RecipeError("Indica al menos una columna para unir.")
    separator = str(params.get("separator", params.get("sep", " ")))
    skip_empty = bool(params.get("skip_empty", True))

    result = frame.copy()
    result[target] = result[columns].apply(
        lambda row: _text_join(row, separator, skip_empty), axis=1
    )
    if params.get("drop", True):
        remaining = [column for column in result.columns if column not in columns or column == target]
        result = result[remaining]
    return result


@_operation(
    "replace_values",
    "Reemplazar valores",
    "Columnas",
    required=("columns",),
    params=(
        "columns",
        "replacements",
        "null_value",
        "regex",
        "trim",
        "ignore_case",
    ),
    description=(
        "Reemplaza valores exactos o por expresion regular. Tambien permite "
        "rellenar vacios/nulos con un valor y comparar ignorando espacios o "
        "mayusculas."
    ),
)
def _replace_values(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _as_list(params.get("columns") or params.get("column"))
    if not columns:
        raise RecipeError("Indica al menos una columna.")
    _require_columns(frame, columns)
    raw = params.get("replacements") or params.get("mapping")
    if isinstance(raw, dict):
        replacements = raw
    elif isinstance(raw, (list, tuple)):
        replacements = {}
        for item in raw:
            if not isinstance(item, dict):
                raise RecipeError("Cada reemplazo debe ser un objeto {from, to}.")
            replacements[item.get("from")] = item.get("to")
    elif raw in (None, ""):
        replacements = {}
    else:
        raise RecipeError("'replacements' debe ser un objeto o una lista.")

    null_value = params.get("null_value", params.get("fill_null"))
    if not replacements and null_value in (None, ""):
        raise RecipeError(
            "No hay reemplazos configurados. Agrega un reemplazo o indica un "
            "valor para vacios/nulos."
        )

    result = frame.copy()
    regex = bool(params.get("regex", False))
    trim = bool(params.get("trim", False))
    ignore_case = bool(params.get("ignore_case", False))
    for column in columns:
        if regex and replacements:
            series = result[column].astype("string")
            for pattern, replacement in replacements.items():
                series = series.str.replace(
                    str(pattern),
                    "" if replacement is None else str(replacement),
                    regex=True,
                )
            result[column] = series
        elif replacements:
            result[column] = replace_exact_series(
                result[column],
                replacements,
                trim=trim,
                ignore_case=ignore_case,
            )

        if null_value not in (None, ""):
            result[column] = fill_nulls(result[column], null_value)
    return result


@_operation(
    "change_type",
    "Cambiar tipo",
    "Columnas",
    params=("columns", "type", "thousands", "decimal", "format", "dayfirst"),
    description="Convierte columnas a text, number, date o boolean.",
)
def _change_type(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = params.get("columns")
    if columns in (None, "") and params.get("column") not in (None, ""):
        columns = [params.get("column")]
    columns = _require_columns(frame, columns)
    column_type = str(params.get("type") or params.get("dtype") or "").lower()
    if column_type not in COLUMN_TYPES:
        raise RecipeError(f"Tipo de columna no soportado: {column_type!r}.")
    if not columns:
        raise RecipeError("Indica al menos una columna.")

    spec = {**params, "type": column_type}
    result = frame.copy()
    for column in columns:
        result[column] = _cast(result[column], spec)
    return result


@_operation(
    "cast_column",
    "Convertir tipo de columna",
    "Columnas",
    required=("column", "type"),
    params=("column", "type", "thousands", "decimal", "format", "dayfirst"),
    description="Convierte una columna a text, number, date o boolean.",
)
def _cast_column(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    return _change_type(
        frame,
        {**params, "columns": [params.get("column")]},
        variables,
        context,
    )


@_operation(
    "format_text",
    "Limpiar texto",
    "Columnas",
    params=("columns", "trim", "upper", "lower"),
    description="Aplica trim, mayusculas o minusculas a columnas de texto.",
)
def _format_text(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _as_list(params.get("columns")) or list(frame.columns)
    _require_columns(frame, columns)
    result = frame.copy()
    for column in columns:
        series = result[column]
        if params.get("trim"):
            series = series.astype("string").str.strip()
        if params.get("upper"):
            series = series.astype("string").str.upper()
        if params.get("lower"):
            series = series.astype("string").str.lower()
        result[column] = series
    return result


@_operation(
    "round_column",
    "Redondear",
    "Columnas",
    required=("columns",),
    params=("columns", "decimals"),
    description=(
        "Redondea columnas numéricas a la cantidad de decimales indicada. "
        "Si una columna viene como texto, se convierte a número."
    ),
)
def _round_column(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    columns = _require_columns(
        frame, params.get("columns") or params.get("column"), "columns"
    )
    if not columns:
        raise RecipeError("Indica al menos una columna para redondear.")

    decimals = params.get("decimals", 2)
    try:
        decimals = int(decimals)
    except (TypeError, ValueError) as exc:
        raise RecipeError("La cantidad de decimales debe ser un número entero.") from exc
    if decimals < 0:
        raise RecipeError("La cantidad de decimales no puede ser negativa.")
    if decimals > 10:
        raise RecipeError("La cantidad de decimales no puede superar 10.")

    result = frame.copy()
    for column in columns:
        series = result[column]
        if not pd.api.types.is_numeric_dtype(series):
            series = pd.to_numeric(series, errors="coerce")
        result[column] = series.round(decimals)
    return result


@_operation(
    "columns_by_pattern",
    "Columnas por patron (regex)",
    "Columnas",
    required=("pattern",),
    params=("pattern", "action", "regex", "case"),
    description=(
        "Conserva o quita columnas cuyo nombre coincide con un patron. "
        "Sirve para filtrar columnas sin listarlas una por una."
    ),
)
def _filter_columns(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    pattern = params.get("pattern")
    if pattern in (None, ""):
        raise RecipeError("Falta el patron de columnas.")
    action = str(params.get("action") or "keep").lower()
    if action in ("include", "conservar"):
        action = "keep"
    if action in ("exclude", "quitar"):
        action = "drop"
    if action not in ("keep", "drop"):
        raise RecipeError("'action' debe ser 'keep' o 'drop'.")
    use_regex = bool(params.get("regex", True))
    flags = 0 if params.get("case") else re.IGNORECASE

    if use_regex:
        matcher = re.compile(str(pattern), flags)
        matched = [column for column in frame.columns if matcher.search(str(column))]
    else:
        needle = str(pattern).lower()
        matched = [column for column in frame.columns if needle in str(column).lower()]

    keep = [column for column in frame.columns if (column in matched) == (action == "keep")]
    return frame[keep].copy()


def select_columns_by_position(
    frame: pd.DataFrame,
    start=1,
    end=None,
    action: str = "remove",
) -> pd.DataFrame:
    """Quita o conserva columnas por posicion (1 = primera).

    ``end`` es inclusivo y admite negativos contando desde el final: ``-1`` es
    la ultima columna y ``-2`` la anteultima. Por ejemplo ``start=3, end=-2,
    action="remove"`` quita desde la tercera hasta la anteultima.
    """
    total = len(frame.columns)
    if total == 0:
        return frame.copy()

    try:
        start = int(start)
    except (TypeError, ValueError) as exc:
        raise RecipeError("La posicion inicial debe ser un numero entero.") from exc

    if end in (None, ""):
        end = total
    else:
        try:
            end = int(end)
        except (TypeError, ValueError) as exc:
            raise RecipeError("La posicion final debe ser un numero entero.") from exc

    if start < 1:
        raise RecipeError("La posicion inicial empieza en 1.")
    if start > total:
        raise RecipeError(
            f"La posicion inicial ({start}) supera la cantidad de columnas ({total})."
        )
    if end == 0:
        raise RecipeError(
            "La posicion final no puede ser 0. Usa -1 para la ultima columna."
        )

    start_index = start - 1
    end_index = end - 1 if end > 0 else total + end
    end_index = min(end_index, total - 1)
    if end_index < 0:
        raise RecipeError(
            f"La posicion final ({end}) queda antes de la primera columna."
        )
    if end_index < start_index:
        raise RecipeError(
            f"El rango de columnas es invalido: desde {start} hasta {end}."
        )

    selected = list(frame.columns[start_index : end_index + 1])
    action = str(action or "remove").lower()
    if action in ("keep", "conservar", "include"):
        return frame[selected].copy()
    if action in ("drop", "quitar", "remove", "delete"):
        return frame.drop(columns=selected)
    raise RecipeError("'action' debe ser 'remove' o 'keep'.")


@_operation(
    "columns_by_position",
    "Columnas por posicion",
    "Columnas",
    required=("start",),
    params=("start", "end", "action"),
    description=(
        "Quita o conserva un rango de columnas por su posicion. La primera es 1 "
        "y en 'hasta' se aceptan negativos: -1 es la ultima y -2 la anteultima."
    ),
)
def _columns_by_position(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    return select_columns_by_position(
        frame,
        params.get("start", 1),
        params.get("end"),
        params.get("action", "remove"),
    )


# ---------------------------------------------------------------------------
# Estructura
# ---------------------------------------------------------------------------


@_operation(
    "pivot_table",
    "Pivotar",
    "Estructura",
    required=("index", "values"),
    params=("index", "columns", "values", "aggfunc", "fill_value", "dropna"),
    description="Crea una tabla pivote (equivalente a Excel/Power Query).",
)
def _pivot_table(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    index = _require_columns(frame, params.get("index"), "index")
    values = _require_columns(frame, params.get("values"), "values")
    columns = params.get("columns")
    if columns:
        columns = _require_columns(frame, columns, "columns")
    if not values:
        raise RecipeError("Indica al menos una columna de valores.")
    try:
        result = pd.pivot_table(
            frame,
            index=index,
            columns=columns or None,
            values=values,
            aggfunc=params.get("aggfunc") or params.get("agg") or "sum",
            fill_value=params.get("fill_value"),
            dropna=bool(params.get("dropna", True)),
            observed=False,
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise RecipeError(f"No se pudo pivotar: {exc}") from exc

    result = result.reset_index()
    result.columns = _flatten_columns(result.columns)
    if columns and len(values) == 1:
        prefix = f"{values[0]}_"
        result.columns = [
            column[len(prefix):] if isinstance(column, str) and column.startswith(prefix) else column
            for column in result.columns
        ]
    return result


@_operation(
    "unpivot",
    "Despivotar",
    "Estructura",
    params=("id_vars", "value_vars", "pattern", "var_name", "value_name", "drop_empty"),
    description=(
        "Convierte columnas en filas. Si se indica 'pattern', despivota todas las "
        "columnas que coinciden con el patron."
    ),
)
def _unpivot(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    id_vars = _require_columns(
        frame, params.get("id_vars") or params.get("id_columns"), "id_vars"
    )
    value_vars = _require_columns(
        frame, params.get("value_vars") or params.get("value_columns"), "value_vars"
    )

    pattern = params.get("pattern")
    if pattern not in (None, ""):
        matcher = re.compile(
            str(pattern), 0 if params.get("case") else re.IGNORECASE
        )
        value_vars = [
            str(column)
            for column in frame.columns
            if column not in id_vars and matcher.search(str(column))
        ]
    if not value_vars:
        value_vars = [str(column) for column in frame.columns if column not in id_vars]

    var_name = params.get("var_name") or params.get("variable_name") or "variable"
    value_name = params.get("value_name") or "valor"
    try:
        result = frame.melt(
            id_vars=id_vars,
            value_vars=value_vars,
            var_name=var_name,
            value_name=value_name,
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise RecipeError(f"No se pudo despivotar: {exc}") from exc

    if params.get("drop_empty"):
        result = result[result[value_name].notna()]
    return result.reset_index(drop=True)


@_operation(
    "transpose",
    "Transponer",
    "Estructura",
    params=("index_name",),
    description="Transpone filas y columnas.",
)
def _transpose(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    if frame.empty and not len(frame.columns):
        return frame.copy()
    index_name = params.get("index_name") or "campo"
    result = frame.transpose()
    result.index.name = index_name
    result = result.reset_index()
    result.columns = _clean_headers(result.columns)
    return result


@_operation(
    "append_sheets",
    "Adjuntar hojas",
    "Estructura",
    params=(
        "sheets",
        "source_column",
        "header_row",
        "promote_header_row",
        "skip_rows",
        "skip_footer",
        "columns_pattern",
        "include_current",
    ),
    description=(
        "Lee varias hojas del Excel y las concatena agregando una columna con el "
        "nombre de la hoja de origen."
    ),
)
def _append_sheets(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    raw_bytes = getattr(context, "raw_bytes", None)
    if not raw_bytes:
        raise RecipeError(
            "La operacion append_sheets necesita los bytes del archivo; "
            "usala dentro de run_recipe o pasa StepContext(raw_bytes=...)."
        )

    input_config = dict(getattr(context, "input_config", None) or {})
    sheets = params.get("sheets") or params.get("sheet_names")
    source_column = params.get("source_column") or params.get("label_column")
    if source_column is None:
        source_column = "Origen"
    header_row = params.get("header_row", input_config.get("header_row", 0))
    if "header_row" not in params and input_config.get("header") is False:
        header_row = None
    header_row = None if header_row in (None, "") else int(header_row)
    promote_row = params.get("promote_header_row")
    skip_rows = max(int(params.get("skip_rows") or 0), 0)
    skip_footer = max(int(params.get("skip_footer") or 0), 0)
    pattern = params.get("columns_pattern")

    try:
        workbook = pd.ExcelFile(io.BytesIO(raw_bytes))
    except Exception as exc:  # noqa: BLE001
        raise RecipeError(f"No se pudo abrir el Excel: {exc}") from exc

    with workbook:
        available = list(workbook.sheet_names)
        names = _as_list(sheets) or available
        missing = [name for name in names if name not in available]
        if missing:
            raise RecipeError(
                f"No existen las hojas: {', '.join(missing)}. Disponibles: {', '.join(available)}"
            )

        frames = []
        if params.get("include_current"):
            current = frame.copy()
            if source_column:
                current[source_column] = params.get("base_label") or "actual"
            frames.append(current)

        for name in names:
            try:
                sheet = pd.read_excel(workbook, sheet_name=name, header=header_row)
            except Exception as exc:  # noqa: BLE001
                raise RecipeError(f"No se pudo leer la hoja '{name}': {exc}") from exc

            if skip_rows:
                sheet = sheet.iloc[skip_rows:]
            if skip_footer:
                sheet = sheet.iloc[:-skip_footer]
            sheet = sheet.dropna(how="all").reset_index(drop=True)
            if header_row is None:
                sheet.columns = [
                    f"Columna {index + 1}" for index in range(len(sheet.columns))
                ]
            else:
                sheet.columns = _clean_headers(sheet.columns)

            if promote_row is not None:
                row = int(promote_row)
                if row >= len(sheet):
                    raise RecipeError(
                        f"La hoja '{name}' no tiene la fila {row} para promover."
                    )
                sheet.columns = _clean_headers(sheet.iloc[row].tolist())
                sheet = sheet.iloc[row + 1:].reset_index(drop=True)

            if pattern not in (None, ""):
                matcher = re.compile(str(pattern), re.IGNORECASE)
                keep = [column for column in sheet.columns if matcher.search(str(column))]
                sheet = sheet[keep]

            if source_column:
                sheet[source_column] = name
            frames.append(sheet)

    if not frames:
        raise RecipeError("La operacion append_sheets no genero ninguna hoja.")
    result = pd.concat(frames, ignore_index=True, sort=False)
    return result.reset_index(drop=True)


@_operation(
    "merge_table",
    "Combinar con tabla (SELECT)",
    "Estructura",
    required=("table", "left_on", "right_on"),
    params=(
        "table",
        "columns",
        "left_on",
        "right_on",
        "how",
        "filter",
        "filters",
        "drop_right_on",
    ),
    description=(
        "Lee una tabla de AdditionalSources mediante el proveedor inyectado por "
        "la UI y la combina con el DataFrame por una o varias claves."
    ),
)
def _merge_table(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    provider = getattr(context, "data_provider", None)
    if not callable(provider):
        raise RecipeError(
            "La operacion merge_table necesita un proveedor de datos; "
            "la UI debe pasarlo con data_provider."
        )

    table = params.get("table")
    if not isinstance(table, str) or not table.strip():
        raise RecipeError("Falta el nombre de la tabla a combinar.")

    columns = _as_list(params.get("columns"))
    filters = params.get("filters")
    if filters in (None, "", []):
        filters = params.get("filter")
    if isinstance(filters, dict):
        filters = [filters]

    try:
        lookup = provider(
            table.strip(),
            columns=columns or None,
            filters=filters or None,
        )
    except RecipeError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RecipeError(f"No se pudo leer la tabla '{table}': {exc}") from exc

    if not isinstance(lookup, pd.DataFrame):
        raise RecipeError(
            f"El proveedor devolvio {type(lookup).__name__}, no un DataFrame."
        )

    left_on = _require_columns(frame, params.get("left_on"), "left_on")
    right_on = _require_columns(lookup, params.get("right_on"), "right_on")
    if not left_on or not right_on:
        raise RecipeError("Indica al menos una clave en 'left_on' y 'right_on'.")
    if len(left_on) != len(right_on):
        raise RecipeError(
            "'left_on' y 'right_on' deben tener la misma cantidad de columnas."
        )

    how = str(params.get("how") or "left").lower()
    if how not in ("left", "inner", "right", "outer"):
        raise RecipeError(
            f"Tipo de combinacion no soportado: {how!r}. Usa left, inner, right u outer."
        )

    left_columns = list(frame.columns)
    try:
        merged = frame.merge(
            lookup,
            left_on=left_on,
            right_on=right_on,
            how=how,
            suffixes=("", "_lookup"),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise RecipeError(f"No se pudo combinar con '{table}': {exc}") from exc

    if params.get("drop_right_on", True):
        drop_columns = []
        for key in right_on:
            if key in left_on:
                continue
            candidate = f"{key}_lookup" if key in left_columns else key
            if candidate in merged.columns:
                drop_columns.append(candidate)
        drop_columns = list(dict.fromkeys(drop_columns))
        if drop_columns:
            merged = merged.drop(columns=drop_columns, errors="ignore")

    return merged.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Calculos
# ---------------------------------------------------------------------------


@_operation(
    "add_constant",
    "Agregar columna constante",
    "Cálculos",
    params=("name", "value", "type"),
    description="Agrega una columna con un valor fijo.",
)
def _add_constant(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    name = params.get("name") or params.get("target") or params.get("column")
    if not name:
        raise RecipeError("Falta el nombre de la columna.")
    value = params.get("value")
    if params.get("type"):
        value = _cast(pd.Series([value]), {"type": params["type"]}).iloc[0]
    result = frame.copy()
    result[name] = value
    return result


@_operation(
    "add_variable",
    "Agregar variable",
    "Cálculos",
    required=("name", "variable"),
    params=("name", "variable"),
    description="Agrega una columna con el valor de una variable de la receta.",
)
def _add_variable(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    name = params.get("name") or params.get("target")
    variable = params.get("variable")
    if not name or not variable:
        raise RecipeError("Faltan 'name' y 'variable'.")
    if variable not in variables:
        raise RecipeError(f"La variable '{variable}' no esta definida en la receta.")
    result = frame.copy()
    result[name] = variables[variable]
    return result


def _condition_mask(frame: pd.DataFrame, params: dict, variables: dict) -> pd.Series:
    expression = params.get("expression") or params.get("condition_expression")
    condition = params.get("condition")
    if not expression and isinstance(condition, str):
        expression = condition
    if not expression and isinstance(condition, dict):
        params = {**params, **condition}
    if expression:
        context = {column: frame[column] for column in frame.columns}
        context["df"] = frame
        context.update(variables)
        try:
            value = evaluate(str(expression), context)
        except FormulaError as exc:
            raise RecipeError(f"Condicion invalida: {exc}") from exc
        if isinstance(value, pd.Series):
            return value.reindex(frame.index).fillna(False).astype(bool)
        return pd.Series([bool(value)] * len(frame), index=frame.index)

    column = params.get("column")
    if not column:
        raise RecipeError("La condicion necesita 'expression' o 'column'.")
    _require_columns(frame, [column], "column")
    operator = params.get("operator") or params.get("op") or "=="
    if operator not in FILTER_OPERATORS:
        raise RecipeError(f"Operador de filtro no soportado: {operator}")
    mask = _filter_mask(frame[column], operator, params.get("value"))
    return mask.reindex(frame.index).fillna(False).astype(bool)


@_operation(
    "add_conditional",
    "Agregar columna condicional",
    "Cálculos",
    params=("name", "expression", "column", "operator", "value", "when_true", "when_false", "type"),
    description="Agrega una columna segun una condicion (formula o columna/operador/valor).",
)
def _add_conditional(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    name = params.get("name") or params.get("target")
    if not name:
        raise RecipeError("Falta el nombre de la columna.")
    mask = _condition_mask(frame, params, variables)
    when_true = params.get("when_true")
    when_false = params.get("when_false")
    series = pd.Series(
        [when_true if flag else when_false for flag in mask], index=frame.index
    )
    if params.get("type"):
        series = _cast(series, {"type": params["type"]})
    result = frame.copy()
    result[name] = series
    return result


@_operation(
    "add_formula",
    "Agregar columna con formula",
    "Cálculos",
    params=("name", "expression", "type"),
    description=(
        "Agrega una columna calculada con el evaluador de formulas de Scrava "
        "(concat, round, if_else, date_serial, etc.)."
    ),
)
def _add_formula(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    name = params.get("name") or params.get("target") or params.get("column")
    expression = params.get("expression") or params.get("expr")
    if not name or not expression:
        raise RecipeError("La formula necesita 'name' y 'expression'.")

    context_values = {column: frame[column] for column in frame.columns}
    context_values["df"] = frame
    context_values.update(variables)
    try:
        value = evaluate(str(expression), context_values)
    except FormulaError as exc:
        raise RecipeError(f"Error en la formula de '{name}': {exc}") from exc

    if isinstance(value, pd.Series):
        series = value.reindex(frame.index)
    else:
        series = pd.Series([value] * len(frame), index=frame.index)

    if params.get("type"):
        series = _cast(series, {"type": params["type"]})

    result = frame.copy()
    result[name] = series
    return result


@_operation(
    "calculated_column",
    "Agregar columna calculada",
    "Cálculos",
    params=("target", "expression", "type"),
    description=(
        "Agrega una columna calculada. Acepta formulas de Scrava o expresiones "
        'con columnas, por ejemplo df["Precio"] * df["Cantidad"].'
    ),
)
def _calculated_column(frame: pd.DataFrame, params: dict, variables: dict, context) -> pd.DataFrame:
    return _add_formula(
        frame,
        {
            "name": params.get("target") or params.get("name"),
            "expression": params.get("expression") or params.get("expr"),
            "type": params.get("type"),
        },
        variables,
        context,
    )


# ---------------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------------


def apply_step(
    frame: pd.DataFrame,
    step: dict,
    variables: dict | None = None,
    context: StepContext | None = None,
) -> pd.DataFrame:
    """Aplica un paso de la receta v2 sobre un DataFrame.

    ``context`` es opcional y solo aporta los bytes del archivo a operaciones
    que leen otras hojas (``append_sheets``). No se admite ejecucion de codigo
    Python arbitrario aqui.
    """
    if not isinstance(frame, pd.DataFrame):
        raise RecipeError(
            f"apply_step espera un DataFrame, no {type(frame).__name__}."
        )
    if not isinstance(step, dict):
        raise RecipeError("Cada paso debe ser un objeto {operation, params}.")

    operation = step.get("operation") or step.get("op") or step.get("type")
    if not operation:
        candidate = step.get("id")
        if candidate in _OPERATIONS:
            operation = candidate
    operation = str(operation or "").strip()
    if not operation:
        raise RecipeError("El paso no tiene 'operation'.")

    spec = get_operation(operation)
    params = step.get("params") or {}
    if not isinstance(params, dict):
        raise RecipeError(f"Los parametros de '{operation}' deben ser un objeto.")

    if context is None:
        raw_bytes = frame.attrs.get("scrava_source_bytes")
        if raw_bytes is not None:
            context = StepContext(
                raw_bytes=raw_bytes,
                input_config=dict(frame.attrs.get("scrava_input_config") or {}),
            )

    resolved_params = _resolve_placeholders(params, variables or {})
    missing = [name for name in spec.required if name not in resolved_params]
    if missing:
        raise RecipeError(
            f"{spec.label}: faltan parametros: {', '.join(missing)}."
        )

    attrs = dict(frame.attrs)
    try:
        result = spec.func(frame.copy(), resolved_params, variables or {}, context)
    except RecipeError as exc:
        raise RecipeError(f"{spec.label}: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RecipeError(f"{spec.label}: {exc}") from exc

    if not isinstance(result, pd.DataFrame):
        raise RecipeError(
            f"La operacion '{operation}' devolvio {type(result).__name__}, no un DataFrame."
        )
    result.attrs.update(attrs)
    return result
