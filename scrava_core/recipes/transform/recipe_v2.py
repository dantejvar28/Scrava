"""Motor de recetas v2 (flujo estilo Power Query).

Contrato publico (se reexporta desde ``scrava_core.recipes.transform``):

- ``read_input(raw_bytes, input_config)``: lee CSV/Excel configurable.
- ``apply_step(frame, step, variables=None)``: aplica un paso del catalogo.
- ``run_recipe(raw_bytes, recipe, variables=None)``: lee, resuelve variables,
  aplica los pasos en orden y mapea al destino.
- ``render_python(recipe)``: devuelve una salida Python derivada, de solo
  lectura, para inspeccion/exportacion (no se ejecuta desde el motor).
- ``list_operations()``: catalogo de operaciones.
- ``validate_recipe(recipe, target_schema)``: errores de configuracion.

Forma de la receta v2::

    {
        "version": 2,
        "input": {
            "format": "excel" | "csv",
            "sheet": "Hoja1" | None,
            "header_row": 0 | None,
            "delimiter": "," | ";" | "auto",
            "encoding": "utf-8",
            "skip_rows": 0,
            "skip_footer": 0
        },
        "variables": [
            {"name": "tc", "label": "Tipo de cambio", "type": "number",
             "mode": "prompt" | "constant", "value": 1000, "required": True}
        ],
        "steps": [
            {"id": "paso-1", "operation": "filter_rows", "params": {...}}
        ],
        "mapping": [
            {"target": "Cliente", "source": "Razon Social", "type": "text",
             "required": False, "default": None}
        ]
    }

El mapeo tambien acepta la forma corta ``{"Destino": "Origen"}``.

La receta se define exclusivamente con pasos visuales y mapeo. Si una receta
antigua conserva un campo ``python_override``, se ignora: el motor nunca
ejecuta codigo Python desde la receta.
"""

from __future__ import annotations

import io
import re

import pandas as pd

from scrava_core.recipes.transform.mapping import (
    COLUMN_TYPES,
    RecipeError,
    _cast,
    _clean_headers,
    _is_blank,
    _sniff_delimiter,
    default_input,
)
from scrava_core.recipes.transform.operations import (
    StepContext,
    apply_step,
    get_operation,
)


INPUT_FORMATS = ("excel", "csv")
VARIABLE_MODES = ("prompt", "constant")
V2_MARKERS = ("steps", "variables", "mapping")


# ---------------------------------------------------------------------------
# Lectura de entrada
# ---------------------------------------------------------------------------


def read_input(raw_bytes: bytes, input_config: dict | None = None) -> pd.DataFrame:
    """Lee el archivo de entrada segun la configuracion de la receta.

    Soporta CSV (delimitador explicito o ``auto``, encoding configurable) y
    Excel (hoja por nombre/indice, o lista de hojas). ``header_row=None`` deja
    las columnas numericas para poder promover un encabezado luego con el paso
    ``promote_header``.
    """
    if not raw_bytes:
        raise RecipeError("El archivo de entrada esta vacio.")

    config = {**default_input(), **(input_config or {})}
    file_format = str(config.get("format") or "excel").lower()
    header_row = config.get("header_row", 0)
    if config.get("header") is False:
        header_row = None
    elif config.get("header") is True and header_row in (None, ""):
        header_row = 0
    header_row = None if header_row in (None, "") else int(header_row)
    skip_rows = max(int(config.get("skip_rows") or 0), 0)
    skip_footer = max(int(config.get("skip_footer") or 0), 0)

    try:
        if file_format == "csv":
            delimiter = config.get("delimiter") or ","
            if delimiter == "auto":
                delimiter = _sniff_delimiter(raw_bytes)
            frame = pd.read_csv(
                io.BytesIO(raw_bytes),
                sep=delimiter,
                encoding=config.get("encoding") or "utf-8",
                header=header_row,
            )
        elif file_format in ("excel", "xlsx", "xls", "xlsm"):
            sheet = config.get("sheet")
            if isinstance(sheet, (list, tuple)):
                with pd.ExcelFile(io.BytesIO(raw_bytes)) as workbook:
                    available = list(workbook.sheet_names)
                    names = [str(name) for name in sheet]
                    missing = [name for name in names if name not in available]
                    if missing:
                        raise RecipeError(
                            f"No existen las hojas: {', '.join(missing)}. "
                            f"Disponibles: {', '.join(available)}"
                        )
                    sheets = pd.read_excel(
                        workbook, sheet_name=names, header=header_row
                    )
                source_column = config.get("source_column")
                frames = []
                for name, sheet_frame in sheets.items():
                    if source_column:
                        sheet_frame = sheet_frame.copy()
                        sheet_frame[source_column] = name
                    frames.append(sheet_frame)
                frame = pd.concat(frames, ignore_index=True, sort=False)
            else:
                read_kwargs = {"header": header_row}
                if sheet not in (None, ""):
                    read_kwargs["sheet_name"] = sheet
                frame = pd.read_excel(io.BytesIO(raw_bytes), **read_kwargs)
        else:
            raise RecipeError(
                f"Formato de entrada no soportado: {file_format!r}. "
                "Usa 'excel' o 'csv'."
            )
    except RecipeError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RecipeError(f"No se pudo leer el archivo de entrada: {exc}") from exc

    if skip_rows:
        frame = frame.iloc[skip_rows:]
    if skip_footer:
        frame = frame.iloc[:-skip_footer]

    frame = frame.dropna(how="all").reset_index(drop=True)
    if header_row is None:
        frame.columns = [f"Columna {index + 1}" for index in range(len(frame.columns))]
    else:
        frame.columns = _clean_headers(frame.columns)
    frame.attrs["scrava_source_bytes"] = raw_bytes
    frame.attrs["scrava_input_config"] = dict(config)
    return frame


# ---------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------


def _normalize_variable_type(value) -> str | None:
    kind = str(value or "text").strip().lower()
    if kind in ("number", "integer", "int", "float", "decimal", "numeric"):
        return "number"
    if kind in ("date", "datetime", "timestamp"):
        return "date"
    if kind in ("boolean", "bool"):
        return "boolean"
    if kind in ("text", "string", "str", "select", "choice", "enum"):
        return "text"
    return None


def _clean_variable_value(raw, spec: dict, name: str):
    kind = _normalize_variable_type(spec.get("type"))
    if kind is None:
        raise RecipeError(
            f"La variable '{name}' tiene un tipo no soportado: {spec.get('type')!r}."
        )

    series = pd.Series([raw])
    cast_spec = {**spec, "type": kind}
    if kind == "date" and isinstance(raw, str) and re.match(
        r"^\d{4}-\d{1,2}-\d{1,2}", raw.strip()
    ):
        cast_spec["dayfirst"] = False
    casted = _cast(series, cast_spec)
    value = casted.iloc[0]

    if kind == "number":
        if pd.isna(value):
            raise RecipeError(f"La variable '{name}' no es un numero valido: {raw!r}.")
        return value
    if kind == "date":
        if pd.isna(value):
            raise RecipeError(f"La variable '{name}' no es una fecha valida: {raw!r}.")
        return value
    if kind == "boolean":
        if value is None:
            raise RecipeError(f"La variable '{name}' no es un booleano valido: {raw!r}.")
        return bool(value)
    return value


def resolve_variables(recipe: dict, variables: dict | None = None) -> dict:
    """Resuelve variables constantes y valores pedidos al usuario.

    Las variables ``prompt`` toman el valor del diccionario recibido (lo que la
    UI haya pedido); si no viene, se usa ``value`` como valor por defecto.
    Las variables ``constant`` usan siempre ``value`` de la receta.
    """
    provided = dict(variables or {})
    resolved: dict = {}

    for spec in recipe.get("variables") or []:
        if not isinstance(spec, dict):
            raise RecipeError("Cada variable debe ser un objeto.")
        name = str(spec.get("name") or "").strip()
        if not name:
            raise RecipeError("Hay una variable sin nombre.")

        mode = str(spec.get("mode") or "constant").lower()
        if mode not in VARIABLE_MODES:
            raise RecipeError(
                f"La variable '{name}' tiene un modo invalido: {mode!r}."
            )

        if mode == "constant":
            raw = spec.get("value", spec.get("default"))
        else:
            raw = provided.get(name, spec.get("value", spec.get("default")))

        if _is_blank(raw):
            if spec.get("required"):
                raise RecipeError(f"Falta el valor de la variable obligatoria '{name}'.")
            resolved[name] = None
            continue

        resolved[name] = _clean_variable_value(raw, spec, name)

    # Variables extra de la carga pasan tal cual.
    for name, value in provided.items():
        resolved.setdefault(name, value)

    return resolved


# ---------------------------------------------------------------------------
# Mapeo destino
# ---------------------------------------------------------------------------


def normalize_mapping(mapping) -> list:
    """Normaliza el mapeo a una lista de ``{"target", "source", ...}``."""
    if not mapping:
        return []

    if isinstance(mapping, dict):
        entries = []
        for target, value in mapping.items():
            if isinstance(value, dict):
                entries.append({"target": target, **value})
            else:
                entries.append({"target": target, "source": value})
        return entries

    if isinstance(mapping, (list, tuple)):
        entries = []
        for item in mapping:
            if isinstance(item, str):
                entries.append({"target": item, "source": item})
            elif isinstance(item, dict):
                entries.append(dict(item))
            else:
                raise RecipeError(
                    "Cada entrada del mapeo debe ser un objeto {target, source}."
                )
        return entries

    raise RecipeError("'mapping' debe ser una lista o un objeto.")


def cast_series(series: pd.Series, spec: dict) -> pd.Series:
    """Convierte una serie a text/number/date/boolean (usado tambien en render_python)."""
    return _cast(series, spec)


def apply_target_mapping(
    frame: pd.DataFrame,
    mapping,
    variables: dict | None = None,
) -> pd.DataFrame:
    """Selecciona, renombra y convierte columnas hacia el esquema destino.

    ``source`` puede ser una columna del DataFrame de entrada o una columna
    destino ya generada antes en el mismo mapeo. Si no hay ``source`` se usa
    ``constant``/``default``.
    """
    entries = normalize_mapping(mapping)
    if not entries:
        return frame.reset_index(drop=True).copy()

    result = pd.DataFrame(index=frame.index)
    used_targets: set[str] = set()

    for entry in entries:
        target = str(entry.get("target") or "").strip()
        if not target:
            raise RecipeError("Hay una columna destino sin nombre.")
        if target in used_targets:
            raise RecipeError(f"La columna destino '{target}' esta repetida.")
        used_targets.add(target)

        source = entry.get("source")
        if source not in (None, ""):
            source = str(source)
            if source in frame.columns:
                series = frame[source].copy()
            elif source in result.columns:
                series = result[source].copy()
            elif "constant" in entry or "default" in entry:
                constant = entry.get("constant", entry.get("default"))
                series = pd.Series([constant] * len(frame), index=frame.index)
            else:
                raise RecipeError(
                    f"La columna origen '{source}' no existe. "
                    f"Disponibles: {', '.join(map(str, frame.columns))}"
                )
        else:
            constant = entry.get("constant", entry.get("default"))
            series = pd.Series([constant] * len(frame), index=frame.index)

        if entry.get("trim"):
            series = series.astype("string").str.strip()
        if entry.get("upper"):
            series = series.astype("string").str.upper()
        if entry.get("lower"):
            series = series.astype("string").str.lower()

        if entry.get("type"):
            column_type = str(entry.get("type")).lower()
            if column_type not in COLUMN_TYPES:
                raise RecipeError(
                    f"Tipo no soportado para '{target}': {column_type!r}."
                )
            series = _cast(series, entry)

        if "default" in entry and source not in (None, ""):
            default_value = _cast(
                pd.Series([entry.get("default")]),
                {**entry, "type": entry.get("type") or "text"},
            ).iloc[0]
            series = series.where(series.notna(), default_value)

        if entry.get("required"):
            blank = series.isna() | series.map(_is_blank)
            missing = int(blank.sum())
            if missing:
                raise RecipeError(
                    f"La columna obligatoria '{target}' tiene {missing} valor(es) vacio(s)."
                )

        result[target] = series

    return result.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Ejecucion
# ---------------------------------------------------------------------------


def is_v2_recipe(recipe: dict | None) -> bool:
    if not isinstance(recipe, dict):
        return False
    if int(recipe.get("version") or 0) >= 2:
        return True
    return any(key in recipe for key in V2_MARKERS)


def run_recipe(
    raw_bytes: bytes,
    recipe: dict,
    variables: dict | None = None,
    data_provider=None,
) -> pd.DataFrame:
    """Ejecuta una receta completa y devuelve el DataFrame listo para cargar.

    Orden estricto: leer entrada -> resolver variables -> aplicar pasos en
    orden -> mapeo destino -> conversion/validacion basica. No se ejecuta
    codigo Python de la receta.

    ``data_provider`` lo inyecta la UI para las operaciones que leen tablas
    externas (``merge_table``). El motor no abre conexiones SQL.
    """
    if not isinstance(recipe, dict) or not recipe:
        raise RecipeError("La receta esta vacia.")
    if not raw_bytes:
        raise RecipeError("El archivo de entrada esta vacio.")

    # Compatibilidad con recetas legacy de mapeo (mode=mapping).
    if not is_v2_recipe(recipe):
        from scrava_core.recipes.transform.mapping import apply_recipe

        _, transformed = apply_recipe(raw_bytes, recipe, dict(variables or {}))
        return transformed

    frame = read_input(raw_bytes, recipe.get("input") or {})
    resolved = resolve_variables(recipe, variables)

    context = StepContext(
        raw_bytes=raw_bytes,
        input_config=dict(recipe.get("input") or {}),
        data_provider=data_provider,
    )
    for index, step in enumerate(recipe.get("steps") or [], start=1):
        try:
            frame = apply_step(frame, step, resolved, context=context)
        except RecipeError as exc:
            operation = "-"
            if isinstance(step, dict):
                operation = (
                    step.get("operation") or step.get("op") or step.get("id") or "-"
                )
            raise RecipeError(f"Paso {index} ({operation}): {exc}") from exc

    return apply_target_mapping(frame, recipe.get("mapping"), resolved)


# ---------------------------------------------------------------------------
# Validacion
# ---------------------------------------------------------------------------


def _schema_lookup(target_schema) -> dict:
    """Normaliza el esquema destino a ``{nombre: {"type", "nullable"}}``."""
    lookup: dict[str, dict] = {}
    if not target_schema:
        return lookup

    if isinstance(target_schema, dict):
        iterable = target_schema.items()
        for name, info in iterable:
            if isinstance(info, dict):
                lookup[str(name)] = {
                    "type": info.get("type"),
                    "nullable": info.get("nullable", "YES"),
                }
            elif isinstance(info, (list, tuple)):
                lookup[str(name)] = {
                    "type": info[0] if len(info) > 0 else None,
                    "nullable": info[1] if len(info) > 1 else "YES",
                }
            else:
                lookup[str(name)] = {"type": info, "nullable": "YES"}
        return lookup

    for item in target_schema:
        if isinstance(item, str):
            lookup[item] = {"type": None, "nullable": "YES"}
        elif isinstance(item, (list, tuple)):
            name = str(item[0])
            column_type = item[1] if len(item) > 1 else None
            nullable = item[2] if len(item) > 2 else "YES"
            lookup[name] = {"type": column_type, "nullable": nullable}
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            if name:
                lookup[name] = {
                    "type": item.get("type"),
                    "nullable": item.get("nullable", "YES"),
                }
    return lookup


def validate_recipe_v2(recipe: dict, target_schema=None) -> list:
    """Valida una receta v2 contra el esquema destino. Devuelve errores."""
    errors: list[str] = []
    if not isinstance(recipe, dict) or not recipe:
        return ["La receta esta vacia."]

    config_input = recipe.get("input") or {}
    if not isinstance(config_input, dict):
        errors.append("'input' debe ser un objeto.")
    else:
        file_format = str(config_input.get("format") or "excel").lower()
        if file_format not in ("excel", "xlsx", "xls", "xlsm", "csv"):
            errors.append(f"Formato de entrada no soportado: {file_format!r}.")
        header_row = config_input.get("header_row", 0)
        if header_row not in (None, "") and not isinstance(header_row, int):
            errors.append("'header_row' debe ser un entero o null.")
        elif isinstance(header_row, int) and header_row < 0:
            errors.append("'header_row' no puede ser negativo.")
        for key in ("skip_rows", "skip_footer"):
            value = config_input.get(key, 0)
            try:
                if int(value or 0) < 0:
                    errors.append(f"'{key}' no puede ser negativo.")
            except (TypeError, ValueError):
                errors.append(f"'{key}' debe ser un entero.")

    variables = recipe.get("variables") or []
    if not isinstance(variables, (list, tuple)):
        errors.append("'variables' debe ser una lista.")
        variables = []
    seen_variables: set[str] = set()
    for spec in variables:
        if not isinstance(spec, dict):
            errors.append("Cada variable debe ser un objeto.")
            continue
        name = str(spec.get("name") or "").strip()
        if not name:
            errors.append("Hay una variable sin nombre.")
            continue
        if name in seen_variables:
            errors.append(f"La variable '{name}' esta repetida.")
        seen_variables.add(name)
        mode = str(spec.get("mode") or "constant").lower()
        if mode not in VARIABLE_MODES:
            errors.append(f"La variable '{name}' tiene un modo invalido: {mode!r}.")
        kind = str(spec.get("type") or "text").lower()
        if _normalize_variable_type(kind) is None:
            errors.append(f"La variable '{name}' tiene un tipo invalido: {kind!r}.")
        if mode == "constant" and "value" not in spec and "default" not in spec:
            errors.append(f"La variable constante '{name}' no tiene valor.")

    steps = recipe.get("steps") or []
    if not isinstance(steps, (list, tuple)):
        errors.append("'steps' debe ser una lista.")
        steps = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            errors.append(f"El paso {index} debe ser un objeto.")
            continue
        operation = step.get("operation") or step.get("op") or step.get("type")
        if not operation:
            errors.append(f"El paso {index} no tiene 'operation'.")
            continue
        try:
            spec = get_operation(str(operation))
        except RecipeError as exc:
            errors.append(f"Paso {index}: {exc}")
            continue
        params = step.get("params") or {}
        if not isinstance(params, dict):
            errors.append(f"Paso {index} ({spec.id}): 'params' debe ser un objeto.")
            continue
        missing = [name for name in spec.required if name not in params]
        if missing:
            errors.append(
                f"Paso {index} ({spec.id}): faltan parametros: {', '.join(missing)}."
            )

    entries = normalize_mapping(recipe.get("mapping"))
    if not steps and not entries:
        errors.append("La receta no tiene pasos ni mapeo.")
    seen_targets: set[str] = set()
    for entry in entries:
        target = str(entry.get("target") or "").strip()
        if not target:
            errors.append("Hay una columna destino sin nombre.")
            continue
        if target in seen_targets:
            errors.append(f"La columna destino '{target}' esta repetida.")
        seen_targets.add(target)
        source = entry.get("source")
        if source in (None, "") and entry.get("constant") is None and "default" not in entry:
            errors.append(
                f"'{target}' no tiene columna origen, constante ni valor por defecto."
            )
        if entry.get("type") and str(entry.get("type")).lower() not in COLUMN_TYPES:
            errors.append(
                f"'{target}' tiene un tipo invalido: {entry.get('type')!r}."
            )

    schema = _schema_lookup(target_schema)
    if schema:
        if not entries:
            errors.append("Agrega al menos una columna al mapeo destino.")
        for target in seen_targets:
            if target not in schema:
                errors.append(f"'{target}' no existe en la tabla destino.")
        missing = [
            name
            for name in schema
            if name not in seen_targets and name != "systemID"
        ]
        if missing:
            errors.append(
                f"Faltan columnas del esquema destino: {', '.join(sorted(missing))}"
            )
        for entry in entries:
            target = str(entry.get("target") or "").strip()
            info = schema.get(target)
            if not info or str(info.get("nullable")).upper() != "NO":
                continue
            has_value = (
                entry.get("source") not in (None, "")
                or entry.get("constant") is not None
                or entry.get("default") is not None
            )
            if not has_value:
                errors.append(
                    f"'{target}' es obligatoria y no tiene columna origen ni valor por defecto."
                )

    return errors


def validate_recipe(recipe: dict, target_schema=None) -> list:
    """Valida recetas v2 y delega las recetas legacy al validador anterior."""
    recipe = recipe or {}
    if not recipe:
        return ["La receta esta vacia."]
    if is_v2_recipe(recipe):
        return validate_recipe_v2(recipe, target_schema)

    from scrava_core.recipes.transform.mapping import validate_recipe as validate_legacy

    return validate_legacy(recipe, target_schema or [])
