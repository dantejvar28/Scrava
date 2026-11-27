"""Generacion de la salida Python derivada de una receta v2.

El script generado define ``transform(df, variables)`` y es una salida de solo
lectura para inspeccion/exportacion. El motor NO lo ejecuta ni reemplaza los
pasos: la receta se edita unicamente en la app mediante pasos visuales y mapeo.
"""

from __future__ import annotations

import re

import pandas as pd

from scrava_core.recipes.transform.operations import get_operation, list_operations

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")


def _names(value) -> list:
    """Normaliza un parametro de columnas a lista (igual que el motor)."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return [item for item in value]
    return [value]


def _lit(value, variables: dict | None = None) -> str:
    """Representa un valor como codigo Python, resolviendo placeholders."""
    variables = variables or {}
    if isinstance(value, str):
        exact = _PLACEHOLDER.fullmatch(value.strip())
        if exact:
            return f"variables[{exact.group(1)!r}]"

        matches = list(_PLACEHOLDER.finditer(value))
        if not matches:
            return repr(value)

        parts = []
        position = 0
        for match in matches:
            if match.start() > position:
                parts.append(repr(value[position:match.start()]))
            parts.append(f"str(variables[{match.group(1)!r}])")
            position = match.end()
        if position < len(value):
            parts.append(repr(value[position:]))
        return " + ".join(parts)

    if isinstance(value, pd.Timestamp):
        return f"pd.Timestamp({value.isoformat()!r})"
    if isinstance(value, dict):
        inner = ", ".join(
            f"{_lit(key, variables)}: {_lit(item, variables)}"
            for key, item in value.items()
        )
        return "{" + inner + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_lit(item, variables) for item in value) + "]"
    return repr(value)


def _mask(column, operator, value, variables) -> str:
    column_expr = f"df[{column!r}]"
    if operator == "is_null":
        return f"{column_expr}.isna()"
    if operator == "not_null":
        return f"{column_expr}.notna()"
    if operator == "contains":
        return (
            f"{column_expr}.astype('string').str.contains("
            f"{_lit(value, variables)}, case=False, na=False, regex=False)"
        )
    if operator == "in":
        return f"{column_expr}.isin({_lit(value, variables)})"
    if operator == "not_in":
        return f"~{column_expr}.isin({_lit(value, variables)})"
    if operator in ("==", "!=", ">", ">=", "<", "<="):
        return f"{column_expr} {operator} {_lit(value, variables)}"
    raise ValueError(f"Operador no soportado: {operator}")


def _condition(params: dict, variables: dict) -> str:
    expression = params.get("expression") or params.get("condition_expression")
    if expression:
        return (
            "evaluate("
            f"{expression!r}, "
            "{**{c: df[c] for c in df.columns}, 'df': df, **variables})"
        )
    column = params.get("column")
    operator = params.get("operator") or params.get("op") or "=="
    return _mask(column, operator, params.get("value"), variables)


def _render_drop_empty_rows(params, variables):
    how = str(params.get("how") or "all")
    return [
        f'df = df.replace("", pd.NA).dropna(how={how!r}).reset_index(drop=True)'
    ]


def _render_drop_rows(params, variables):
    rows = params.get("rows")
    if rows:
        positions = [int(value) for value in rows]
        return [
            f"df = df.drop(df.index[{positions!r}]).reset_index(drop=True)"
        ]
    start = int(params.get("start", 0))
    count = params.get("count", 1)
    stop = None if count is None else start + int(count)
    return [f"df = df.drop(df.index[{start}:{'' if stop is None else stop}]).reset_index(drop=True)"]


def _render_keep_latest_period(params, variables):
    date_column = params.get("date_column")
    if date_column not in (None, ""):
        return [
            f"_periodo = pd.to_datetime(df[{date_column!r}], errors='coerce', "
            f"dayfirst={bool(params.get('dayfirst', True))}, "
            f"format={_lit(params.get('format') or None, variables)})",
            "_valid = _periodo.notna()",
            "if _valid.any():",
            "    _ultimo = _periodo[_valid].max()",
            "    df = df[_valid & _periodo.eq(_ultimo)].reset_index(drop=True)",
            "else:",
            "    df = df.iloc[0:0].copy().reset_index(drop=True)",
        ]

    year_column = params.get("year_column")
    period_column = params.get("period_column") or params.get("month_column")
    return [
        f"_anio = pd.to_numeric(df[{year_column!r}], errors='coerce')",
        f"_periodo = pd.to_numeric(df[{period_column!r}], errors='coerce')",
        "_valid = _anio.notna() & _periodo.notna()",
        "if _valid.any():",
        "    _ultimo_anio = _anio[_valid].max()",
        "    _mismo_anio = _valid & _anio.eq(_ultimo_anio)",
        "    _ultimo_periodo = _periodo[_mismo_anio].max()",
        "    df = df[_mismo_anio & _periodo.eq(_ultimo_periodo)].reset_index(drop=True)",
        "else:",
        "    df = df.iloc[0:0].copy().reset_index(drop=True)",
    ]


def _render_columns_by_position(params, variables):
    try:
        start = int(params.get("start") or 1)
    except (TypeError, ValueError):
        start = 1
    end = params.get("end")
    if end in (None, ""):
        end_literal = "None"
    else:
        try:
            end_literal = str(int(end))
        except (TypeError, ValueError):
            end_literal = "None"
    action = params.get("action") or "remove"
    return [
        f"df = select_columns_by_position("
        f"df, {start}, {end_literal}, action={action!r})"
    ]


def _render_keep_max_value(params, variables):
    column = params.get("column") or params.get("columns")
    if isinstance(column, (list, tuple)):
        column = column[0] if column else None
    return [f"df = keep_max_rows(df, {_lit(column, variables)})"]


def _render_filter_rows(params, variables):
    operator = params.get("operator") or params.get("op") or "=="
    mask = _mask(params.get("column"), operator, params.get("value"), variables)
    return [f"df = df[{mask}].reset_index(drop=True)"]


def _render_sort_rows(params, variables):
    return [
        "df = df.sort_values("
        f"by={_lit(_names(params.get('columns') or params.get('by')), variables)}, "
        f"ascending={_lit(params.get('ascending', True), variables)}, "
        f"na_position={_lit(params.get('na_position') or 'last', variables)}, "
        "kind='stable')"
        ".reset_index(drop=True)"
    ]


def _render_drop_duplicates(params, variables):
    keep = params.get("keep", "first")
    return [
        "df = df.drop_duplicates("
        f"subset={_lit(params.get('columns'), variables)}, "
        f"keep={_lit(keep, variables)}, ignore_index=True)"
    ]


def _render_fill_missing(params, variables):
    method = str(params.get("method") or "value").lower()
    if params.get("columns"):
        lines = [f"_columns = {_lit(params.get('columns'), variables)}"]
    else:
        lines = ["_columns = [c for c in df.columns]"]
    if method == "value":
        lines.append(
            "df[_columns] = df[_columns].fillna("
            f"{_lit(params.get('value'), variables)})"
        )
        return lines
    if method in ("ffill", "bfill"):
        lines.append(f"df[_columns] = df[_columns].{method}()")
        return lines
    if method in ("mean", "median"):
        lines.append(
            "df[_columns] = df[_columns].apply("
            f"lambda s: s.where(s.notna(), pd.to_numeric(s, errors='coerce').{method}()))"
        )
        return lines
    if method == "mode":
        lines.append(
            "df[_columns] = df[_columns].apply("
            "lambda s: s.where(s.notna(), s.dropna().mode().iloc[0] "
            "if not s.dropna().mode().empty else pd.NA))"
        )
        return lines
    raise ValueError(f"Metodo de relleno no soportado: {method}")


def _render_group_by(params, variables):
    by = _lit(params.get("by"), variables)
    raw = params.get("aggregations") or params.get("aggs") or params.get("agg") or {}
    named = {}
    if isinstance(raw, dict):
        for target, spec in raw.items():
            if isinstance(spec, dict):
                named[target] = (spec.get("column"), spec.get("function"))
            elif isinstance(spec, (list, tuple)) and len(spec) >= 2:
                named[target] = (spec[0], spec[1])
            else:
                raise ValueError(
                    "La forma corta de agregacion requiere ejecutar el motor."
                )
    else:
        for item in raw:
            named[item.get("target") or item.get("name")] = (
                item.get("column") or item.get("source"),
                item.get("function") or item.get("agg") or "sum",
            )
    lines = [
        "df = (",
        f"    df.groupby({by}, dropna={bool(params.get('dropna', True))})",
        "    .agg(**{",
    ]
    for target, (column, function) in named.items():
        lines.append(
            f"        {_lit(target, variables)}: "
            f"({_lit(column, variables)}, {_lit(function or 'sum', variables)}),"
        )
    lines += ["    })", "    .reset_index()", ")"]
    return lines


def _render_promote_header(params, variables):
    row = int(params.get("row", 0))
    clean = bool(params.get("clean", True))
    headers = (
        "_clean_headers(df.iloc[%d].tolist())" % row
        if clean
        else "df.iloc[%d].tolist()" % row
    )
    return [f"df.columns = {headers}", f"df = df.iloc[{row + 1}:].reset_index(drop=True)"]


def _render_select_columns(params, variables):
    return [f"df = df[{_lit(_names(params.get('columns')), variables)}]"]


def _render_remove_columns(params, variables):
    return [
        "df = df.drop(columns="
        f"{_lit(_names(params.get('columns')), variables)}, errors='ignore')"
        ".reset_index(drop=True)"
    ]


def _render_reorder_columns(params, variables):
    order = _lit(_names(params.get("columns")), variables)
    if (params.get("position") or "first") == "first":
        return [
            f"_order = {order}",
            "df = df[_order + [c for c in df.columns if c not in _order]]",
        ]
    return [
        f"_order = {order}",
        "df = df[[c for c in df.columns if c not in _order] + _order]",
    ]


def _render_rename_columns(params, variables):
    raw = params.get("mapping") or params.get("columns")
    if raw:
        return [f"df = df.rename(columns={_lit(raw, variables)})"]
    return [
        f"df = df.rename(columns={{{_lit(params.get('old'), variables)}: "
        f"{_lit(params.get('new'), variables)}}})"
    ]


def _render_duplicate_column(params, variables):
    target = params.get("target")
    lines = [f"df[{target!r}] = df[{params.get('source')!r}]"]
    if params.get("position") is not None:
        lines += [
            f"_column = df.pop({target!r})",
            f"df.insert({int(params['position'])}, {target!r}, _column)",
        ]
    return lines


def _render_split_column(params, variables):
    column = params.get("column")
    separator = params.get("separator", params.get("sep"))
    names = _names(params.get("into") or params.get("names"))
    limit = -1 if params.get("limit") in (None, "") else int(params.get("limit"))
    if separator in (None, ""):
        split = f"df[{column!r}].astype('string').str.split(expand=True)"
    else:
        split = (
            f"df[{column!r}].astype('string').str.split("
            f"{_lit(separator, variables)}, n={limit}, expand=True, "
            f"regex={bool(params.get('regex', False))})"
        )
    lines = [
        f"_parts = {split}",
        f"_names = {_lit(names, variables)}",
        "for _index in range(_parts.shape[1]):",
        f"    _name = _names[_index] if _index < len(_names) else f'{column}_{{_index + 1}}'",
        "    df[_name] = _parts.iloc[:, _index]",
    ]
    if params.get("drop", True):
        lines.append(f"df = df.drop(columns=[{column!r}])")
    return lines


def _render_merge_columns(params, variables):
    separator = _lit(params.get("separator", params.get("sep", " ")), variables)
    if params.get("skip_empty", True):
        join = (
            f"{separator}.join(str(v).strip() for v in row "
            "if pd.notna(v) and str(v).strip() != '')"
        )
    else:
        join = (
            f"{separator}.join('' if pd.isna(v) else str(v).strip() for v in row)"
        )
    lines = [
        f"df[{params.get('target')!r}] = df[{_lit(_names(params.get('columns')), variables)}]"
        f".apply(lambda row: {join}, axis=1)"
    ]
    if params.get("drop", True):
        lines.append(
            f"df = df.drop(columns=[c for c in {_lit(_names(params.get('columns')), variables)} "
            f"if c != {params.get('target')!r}])"
        )
    return lines


def _render_replace_values(params, variables):
    raw = params.get("replacements") or params.get("mapping")
    if isinstance(raw, (list, tuple)):
        raw = {
            item.get("from"): item.get("to")
            for item in raw
            if isinstance(item, dict)
        }
    replacements = _lit(raw, variables)
    null_value = params.get("null_value", params.get("fill_null"))
    has_replacements = bool(raw)
    options = []
    if params.get("trim"):
        options.append("trim=True")
    if params.get("ignore_case"):
        options.append("ignore_case=True")
    suffix = (", " + ", ".join(options)) if options else ""
    lines = []
    for column in _names(params.get("columns")):
        if params.get("regex") and has_replacements:
            lines += [
                f"for _pattern, _replacement in {replacements}.items():",
                f"    df[{column!r}] = df[{column!r}].astype('string').str.replace("
                "_pattern, '' if _replacement is None else str(_replacement), regex=True)",
            ]
        elif has_replacements:
            lines.append(
                f"df[{column!r}] = replace_exact_series("
                f"df[{column!r}], {replacements}{suffix})"
            )

        if null_value not in (None, ""):
            lines.append(
                f"df[{column!r}] = fill_nulls("
                f"df[{column!r}], {_lit(null_value, variables)})"
            )
    return lines


def _render_change_type(params, variables):
    spec = {
        key: params[key]
        for key in ("thousands", "decimal", "format", "dayfirst")
        if key in params
    }
    column_type = params.get("type") or params.get("dtype")
    if column_type:
        spec["type"] = column_type
    columns = _names(params.get("columns"))
    if not columns and params.get("column"):
        columns = [params.get("column")]
    return [
        f"df[{column!r}] = cast_series(df[{column!r}], {_lit(spec, variables)})"
        for column in columns or []
    ]


def _render_format_text(params, variables):
    if params.get("columns"):
        lines = [f"_columns = {_lit(_names(params.get('columns')), variables)}"]
    else:
        lines = ["_columns = [c for c in df.columns]"]
    lines.append("for _column in _columns:")
    if params.get("trim"):
        lines.append("    df[_column] = df[_column].astype('string').str.strip()")
    if params.get("upper"):
        lines.append("    df[_column] = df[_column].astype('string').str.upper()")
    if params.get("lower"):
        lines.append("    df[_column] = df[_column].astype('string').str.lower()")
    return lines


def _render_round_column(params, variables):
    columns = _names(params.get("columns") or params.get("column"))
    try:
        decimals = int(params.get("decimals", 2) or 0)
    except (TypeError, ValueError):
        decimals = 2
    lines = [f"_columns = {_lit(columns, variables)}"]
    lines.append("for _column in _columns:")
    lines.append(
        f"    df[_column] = pd.to_numeric(df[_column], errors='coerce').round({decimals})"
    )
    return lines


def _render_filter_columns(params, variables):
    pattern = _lit(params.get("pattern"), variables)
    flags = "" if params.get("case") else ", flags=re.IGNORECASE"
    lines = [
        f"_matched = [c for c in df.columns if re.search({pattern}, str(c){flags})]",
    ]
    if str(params.get("action") or "keep").lower() == "keep":
        lines.append("df = df[_matched]")
    else:
        lines.append("df = df[[c for c in df.columns if c not in _matched]]")
    return lines


def _render_pivot_table(params, variables):
    lines = [
        "df = pd.pivot_table(",
        "    df,",
        f"    index={_lit(params.get('index'), variables)},",
        f"    columns={_lit(params.get('columns'), variables)},",
        f"    values={_lit(params.get('values'), variables)},",
        f"    aggfunc={_lit(params.get('aggfunc') or params.get('agg') or 'sum', variables)},",
        f"    fill_value={_lit(params.get('fill_value'), variables)},",
        f"    dropna={bool(params.get('dropna', True))},",
        "    observed=False,",
        ").reset_index()",
        "df.columns = [",
        "    '_'.join(str(p) for p in c if str(p) not in ('', 'None')) "
        "if isinstance(c, tuple) else str(c)",
        "    for c in df.columns",
        "]",
    ]
    values = _names(params.get("values"))
    if params.get("columns") and len(values) == 1:
        prefix = f"{values[0]}_"
        lines += [
            f"_prefix = {prefix!r}",
            "df.columns = [",
            "    c[len(_prefix):] if isinstance(c, str) and c.startswith(_prefix) else c",
            "    for c in df.columns",
            "]",
        ]
    return lines


def _render_unpivot(params, variables):
    id_vars = _names(params.get("id_vars") or params.get("id_columns"))
    value_vars = _names(params.get("value_vars") or params.get("value_columns"))
    var_name = params.get("var_name") or params.get("variable_name") or "variable"
    value_name = params.get("value_name") or "valor"
    lines = []
    if params.get("pattern") not in (None, ""):
        flags = "" if params.get("case") else ", flags=re.IGNORECASE"
        lines.append(
            f"_value_vars = [c for c in df.columns if c not in "
            f"{_lit(id_vars, variables)} and "
            f"re.search({_lit(params.get('pattern'), variables)}, str(c){flags})]"
        )
    elif value_vars:
        lines.append(f"_value_vars = {_lit(value_vars, variables)}")
    else:
        lines.append(
            f"_value_vars = [c for c in df.columns if c not in "
            f"{_lit(id_vars, variables)}]"
        )
    lines.append(
        "df = df.melt("
        f"id_vars={_lit(id_vars, variables)}, "
        "value_vars=_value_vars, "
        f"var_name={_lit(var_name, variables)}, "
        f"value_name={_lit(value_name, variables)}"
        ").reset_index(drop=True)"
    )
    if params.get("drop_empty"):
        lines.append(f"df = df[df[{value_name!r}].notna()].reset_index(drop=True)")
    return lines


def _render_transpose(params, variables):
    return [
        "df = df.transpose()",
        f"df.index.name = {_lit(params.get('index_name') or 'campo', variables)}",
        "df = df.reset_index()",
        "df.columns = _clean_headers(df.columns)",
    ]


def _render_append_sheets(params, variables):
    sheets = _names(params.get("sheets") or params.get("sheet_names"))
    names = _lit(sheets, variables) if sheets else None
    source_column = params.get("source_column") or params.get("label_column") or "Origen"
    if "header_row" in params:
        header_expr = _lit(params.get("header_row"), variables)
    else:
        header_expr = (
            'None if INPUT_CONFIG.get("header") is False '
            'else INPUT_CONFIG.get("header_row", 0)'
        )
    promote = params.get("promote_header_row")
    skip_rows = max(int(params.get("skip_rows") or 0), 0)
    skip_footer = max(int(params.get("skip_footer") or 0), 0)
    pattern = params.get("columns_pattern")

    lines = ["_frames = []"]
    if params.get("include_current"):
        lines += [
            "_current = df.copy()",
        ]
        if source_column:
            lines.append(
                f"_current[{source_column!r}] = "
                f"{_lit(params.get('base_label') or 'actual', variables)}"
            )
        lines.append("_frames.append(_current)")

    lines += [
        "_source_bytes = df.attrs.get('scrava_source_bytes')",
        "with pd.ExcelFile(",
        "    io.BytesIO(_source_bytes) if _source_bytes else INPUT_PATH",
        ") as _book:",
        f"    _names = {names} or list(_book.sheet_names)",
        "    for _name in _names:",
        f"        _sheet = pd.read_excel(_book, sheet_name=_name, header={header_expr})",
    ]
    indent = "        "
    if skip_rows:
        lines.append(f"{indent}_sheet = _sheet.iloc[{skip_rows}:]")
    if skip_footer:
        lines.append(f"{indent}_sheet = _sheet.iloc[:-{skip_footer}]")
    lines += [
        f"{indent}_sheet = _sheet.dropna(how='all').reset_index(drop=True)",
        f"{indent}_sheet.columns = _clean_headers(_sheet.columns)",
    ]
    if promote is not None:
        row = int(promote)
        lines += [
            f"{indent}_sheet.columns = _clean_headers(_sheet.iloc[{row}].tolist())",
            f"{indent}_sheet = _sheet.iloc[{row + 1}:].reset_index(drop=True)",
        ]
    if pattern not in (None, ""):
        lines += [
            f"{indent}_matched = [c for c in _sheet.columns "
            f"if re.search({_lit(pattern, variables)}, str(c), re.IGNORECASE)]",
            f"{indent}_sheet = _sheet[_matched]",
        ]
    if source_column:
        lines.append(f"{indent}_sheet[{source_column!r}] = _name")
    lines += [
        f"{indent}_frames.append(_sheet)",
        "df = pd.concat(_frames, ignore_index=True, sort=False).reset_index(drop=True)",
    ]
    return lines


def _render_merge_table(params, variables):
    columns = _names(params.get("columns"))
    columns_expr = _lit(columns, variables) if columns else "None"
    filters = params.get("filters")
    if filters in (None, "", []):
        filters = params.get("filter")
    if isinstance(filters, dict):
        filters = [filters]
    filters_expr = _lit(filters or None, variables)
    left_on = _names(params.get("left_on"))
    right_on = _names(params.get("right_on"))
    left_expr = _lit(left_on, variables)
    right_expr = _lit(right_on, variables)
    how = str(params.get("how") or "left").lower()

    lines = [
        "from scrava_core.db.sources import read_lookup_table",
        "_lookup = read_lookup_table("
        f"{_lit(params.get('table'), variables)}, "
        f"columns={columns_expr}, filters={filters_expr})",
    ]
    if params.get("drop_right_on", True):
        lines.append("_left_columns = list(df.columns)")
    lines.append(
        "df = df.merge(_lookup, "
        f"left_on={left_expr}, right_on={right_expr}, "
        f"how={how!r}, suffixes=('', '_lookup'))"
    )
    if params.get("drop_right_on", True):
        lines += [
            "_drop_right = []",
            f"for _key in {right_expr}:",
            f"    if _key in {left_expr}:",
            "        continue",
            "    _candidate = f'{_key}_lookup' if _key in _left_columns else _key",
            "    if _candidate in df.columns:",
            "        _drop_right.append(_candidate)",
            "df = df.drop(columns=list(dict.fromkeys(_drop_right)), errors='ignore')",
        ]
    return lines


def _render_add_constant(params, variables):
    value = _lit(params.get("value"), variables)
    name = params.get("name") or params.get("target") or params.get("column")
    if params.get("type"):
        return [
            f"df[{name!r}] = cast_series(pd.Series([{value}]), "
            f"{_lit({'type': params['type']}, variables)}).iloc[0]"
        ]
    return [f"df[{name!r}] = {value}"]


def _render_add_variable(params, variables):
    name = params.get("name") or params.get("target")
    return [f"df[{name!r}] = variables[{params.get('variable')!r}]"]


def _render_add_conditional(params, variables):
    name = params.get("name") or params.get("target")
    image = (
        "np.where("
        f"{_condition(params, variables)}, "
        f"{_lit(params.get('when_true'), variables)}, "
        f"{_lit(params.get('when_false'), variables)})"
    )
    lines = [f"df[{name!r}] = {image}"]
    if params.get("type"):
        lines.append(
            f"df[{name!r}] = cast_series("
            f"df[{name!r}], {_lit({'type': params['type']}, variables)})"
        )
    return lines


def _render_add_formula(params, variables):
    name = params.get("name") or params.get("target") or params.get("column")
    expression = params.get("expression") or params.get("expr")
    lines = [
        f"df[{name!r}] = evaluate("
        f"{expression!r}, "
        "{**{c: df[c] for c in df.columns}, 'df': df, **variables})"
    ]
    if params.get("type"):
        lines.append(
            f"df[{name!r}] = cast_series("
            f"df[{name!r}], {_lit({'type': params['type']}, variables)})"
        )
    return lines


def _render_skip_top_rows(params, variables):
    return [
        f"df = df.iloc[{int(params.get('rows', params.get('n', 1)) or 0)}:]"
        ".reset_index(drop=True)"
    ]


def _render_skip_bottom_rows(params, variables):
    rows = int(params.get("rows", params.get("n", 1)) or 0)
    if rows == 0:
        return ["pass"]
    return [f"df = df.iloc[:-{rows}].reset_index(drop=True)"]


def _render_cast_column(params, variables):
    return _render_change_type(
        {**params, "columns": [params.get("column")]}, variables
    )


def _render_calculated_column(params, variables):
    return _render_add_formula(
        {
            **params,
            "name": params.get("target") or params.get("name"),
            "expression": params.get("expression") or params.get("expr"),
        },
        variables,
    )


_RENDERERS = {
    "drop_empty_rows": _render_drop_empty_rows,
    "drop_rows": _render_drop_rows,
    "skip_top_rows": _render_skip_top_rows,
    "skip_bottom_rows": _render_skip_bottom_rows,
    "keep_latest_period": _render_keep_latest_period,
    "keep_max_value": _render_keep_max_value,
    "filter_rows": _render_filter_rows,
    "sort_rows": _render_sort_rows,
    "drop_duplicates": _render_drop_duplicates,
    "fill_missing": _render_fill_missing,
    "group_by": _render_group_by,
    "promote_header": _render_promote_header,
    "select_columns": _render_select_columns,
    "remove_columns": _render_remove_columns,
    "reorder_columns": _render_reorder_columns,
    "rename_columns": _render_rename_columns,
    "duplicate_column": _render_duplicate_column,
    "split_column": _render_split_column,
    "merge_columns": _render_merge_columns,
    "replace_values": _render_replace_values,
    "change_type": _render_change_type,
    "cast_column": _render_cast_column,
    "format_text": _render_format_text,
    "round_column": _render_round_column,
    "filter_columns": _render_filter_columns,
    "columns_by_pattern": _render_filter_columns,
    "columns_by_position": _render_columns_by_position,
    "pivot_table": _render_pivot_table,
    "unpivot": _render_unpivot,
    "transpose": _render_transpose,
    "append_sheets": _render_append_sheets,
    "merge_table": _render_merge_table,
    "add_constant": _render_add_constant,
    "add_variable": _render_add_variable,
    "add_conditional": _render_add_conditional,
    "add_formula": _render_add_formula,
    "calculated_column": _render_calculated_column,
}


def _variable_literal(spec: dict) -> str:
    value = spec.get("value")
    if spec.get("type") == "date" and value not in (None, ""):
        try:
            return f"pd.Timestamp({pd.Timestamp(value).isoformat()!r})"
        except (TypeError, ValueError):
            return repr(value)
    return _lit(value, {})


def render_python(recipe: dict) -> str:
    """Devuelve la salida Python generada de la receta (solo lectura).

    Es una representacion derivada para inspeccion/exportacion. El motor no
    ejecuta este texto y cualquier ``python_override`` de recetas antiguas se
    ignora.
    """
    recipe = recipe or {}

    labels = {item["id"]: item["label"] for item in list_operations()}
    lines = [
        '"""Script generado por Scrava a partir de la receta v2.',
        "",
        "Salida de solo lectura para inspeccion/exportacion. La receta se",
        "edita en la app con pasos visuales y mapeo; el motor no ejecuta",
        "este archivo.",
        '"""',
        "import io",
        "import re",
        "",
        "import numpy as np",
        "import pandas as pd",
        "",
        "from scrava_core.recipes.transform.formulas import evaluate",
        "from scrava_core.recipes.transform.mapping import _clean_headers",
        "from scrava_core.recipes.transform.operations import (",
        "    apply_step,",
        "    fill_nulls,",
        "    keep_max_rows,",
        "    replace_exact_series,",
        "    select_columns_by_position,",
        ")",
        "from scrava_core.recipes.transform.recipe_v2 import (",
        "    apply_target_mapping,",
        "    cast_series,",
        "    read_input,",
        ")",
        "",
        f"INPUT_PATH = {_lit(recipe.get('input', {}).get('path') or 'archivo.xlsx')}  # ajustar",
        f"INPUT_CONFIG = {_lit(recipe.get('input') or {}, {})}",
        "",
        "VARIABLES = {",
    ]

    for spec in recipe.get("variables") or []:
        name = spec.get("name")
        if not name:
            continue
        comment = (
            f"  # {spec.get('mode') or 'constant'}"
            + (" obligatoria" if spec.get("required") else "")
        )
        lines.append(f"    {_lit(name)}: {_variable_literal(spec)},{comment}")
    lines += [
        "}",
        "",
        f"MAPPING = {_lit(recipe.get('mapping') or [], {})}",
        "",
        "",
        "def transform(df, variables):",
    ]

    body = []
    for index, step in enumerate(recipe.get("steps") or [], start=1):
        if not isinstance(step, dict):
            continue
        operation = step.get("operation") or step.get("op") or step.get("type")
        try:
            operation_id = get_operation(operation).id
        except Exception:  # noqa: BLE001 - el render nunca debe romper la UI
            operation_id = operation
        label = labels.get(operation_id) or operation or "paso"
        body.append(f"    # Paso {index}: {label}")
        renderer = _RENDERERS.get(operation_id)
        if renderer is not None:
            try:
                rendered = renderer(dict(step.get("params") or {}), variables={})
            except Exception:  # noqa: BLE001 - el render nunca debe romper la UI
                rendered = None
        else:
            rendered = None

        if rendered is None:
            body.append(f"    df = apply_step(df, {_lit(step)}, variables)")
        else:
            body.extend(f"    {line}" for line in rendered)
        body.append("")

    body += [
        "    df = apply_target_mapping(df, MAPPING, variables)",
        "    return df",
    ]

    if not body:
        body = ["    return apply_target_mapping(df, MAPPING, variables)"]

    lines += body
    lines += [
        "",
        "",
        'if __name__ == "__main__":',
        '    with open(INPUT_PATH, "rb") as handle:',
        "        _frame = read_input(handle.read(), INPUT_CONFIG)",
        "    print(transform(_frame, VARIABLES).head())",
        "",
    ]
    return "\n".join(lines)
