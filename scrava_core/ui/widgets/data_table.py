import hashlib
import json
import math
import ast as _ast
import re
import tomllib
from datetime import date as _date, datetime as _datetime, time as _time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import streamlit as st
import streamlit.components.v2 as _components

"""
    DataTable: a custom data_editor table for Streamlit.

    It renders as its own HTML/CSS/JS component (`st.components.v2`), so that:

      * Cell editing, adding/removing rows, filters and sorting are FULLY LOCAL
        in the browser: no interaction triggers a Streamlit rerun. Changes are
        persisted automatically (debounced / on blur, "save" trigger) and are
        applied to `self.data`; optionally delivered to `on_save`.
      * Filters and column order persist internally between reruns (component
        state), and `show()` returns a DataFrame with the edited data.
      * A column defined as a *formula* is recalculated on the fly in the
        browser while editing, Excel-style. The formula is defined in Python
        (AST) and compiled to JavaScript with the SAME semantics
        (verified parity).

    ELEGANT USE CASES:
      dt = DataTable(df)                                   # all "text", renders itself
      dt = DataTable(df, column_config={"Edad": "number"})
      dt = DataTable(df, column_config={"Total": {"type": "number",
                                                   "config": {"format": "%.2f"},
                                                   "editable": False}})
      df_editado = dt.edited_df                            # or dt.show() / dt()

    ------------------------------------------------------------------------
    column_config (dict {column: instance | string | dict}):
      Instances:  GenericColumn | TextColumn | NumberColumn | CheckboxColumn |
                  SelectBoxColumn | MultiselectColumn | DateTimeColumn |
                  DateColumn | TimeColumn | LinkColumn | ButtonColumn | ProgressColumn
      Shorthand string ("text", "number", "selectbox", "multiselect",
                   "checkbox", "date", "time", "datetime", "link", "button",
                   "progress"); also accepts *Column ("NumberColumn").
      Shorthand dict {"type", "width", "editable", "config", "formula", "not_null"}.

    NOT_NULL (param `not_null` in any column, default False):
      If the user clears the content of an editable cell, instead of leaving it
      empty/null it is automatically reset to "-" (text columns) or 0 (numeric
      columns).

    INSTANCES / CONFIG per type:
      TextColumn          config: max_chars:int
      NumberColumn        config: min_value, max_value, step, format ("%.2f")
      SelectBoxColumn     config: options:List[Any]
      MultiselectColumn   config: options:List[Any]
      LinkColumn          config: target ("_blank")
      ButtonColumn        config: label, action:Callable[[], None]
      ProgressColumn      config: min_value, max_value
      Date/Time/DateTime  (no special config)

    FORMULAS (param `formula` in any column):
      String with an arithmetic/logic expression referencing other columns,
      e.g. "Precio * Cantidad * (1 - Descuento)". The column becomes read-only
      and is recalculated automatically. Supported functions:
      abs, round, floor, ceil, sqrt, min, max. Operators: + - * / // % **,
      == != < <= > >= . Column names with special characters: use [My column].

    REACTIONS (param `on_edit` in any column, dict {target_column: "expression"}):
      For groups of columns that recalculate each other (e.g. USD / Cantidad /
      TicketPromedio) where NONE can be read-only (`formula`), because which one
      gets recalculated depends on which one the user edited. `on_edit` fires
      ONLY when the user types in that specific column and writes the result
      into other editable column(s), without touching the edited column nor
      triggering itself again in a chain. If the result is None/NaN (e.g.
      division by zero) the target column is not modified.
        column_config={
            "USD": {"type": "number", "on_edit": {"TicketPromedio": "USD / Cantidad"}},
            "Cantidad": {"type": "number", "on_edit": {"USD": "Cantidad * TicketPromedio"}},
            "TicketPromedio": {"type": "number", "on_edit": {"USD": "TicketPromedio * Cantidad"}},
        }

    See also: DataTable.__init__ docstring for all parameters.
"""


# ---------------------------------------------------------------------------
# Fórmulas: una sola definición (AST) evaluada en Python y compilada a JS
# ---------------------------------------------------------------------------

_FUNCS = {"abs", "round", "floor", "ceil", "sqrt", "min", "max"}
_FUNC_JS = {
    "abs": "Math.abs",
    "floor": "Math.floor",
    "ceil": "Math.ceil",
    "sqrt": "Math.sqrt",
    "min": "Math.min",
    "max": "Math.max",
}


def _is_number(v: Any) -> bool:
    if isinstance(v, bool):
        return True
    try:
        import numbers

        return isinstance(v, numbers.Number) and not isinstance(v, complex)
    except Exception:
        return False


def _coerce_num(v: Any) -> float | None:
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if _is_number(v):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.replace(",", "."))
        except (TypeError, ValueError):
            return None
    return None


def _to_str(v: Any) -> str:
    if v is None:
        return ""
    return v if isinstance(v, str) else str(v)


def _apply_func(name: str, args: list) -> Any:
    nums = [_coerce_num(a) for a in args]
    if name == "round":
        base = nums[0] if nums else None
        if base is None:
            return None
        if len(nums) >= 2 and nums[1] is not None:
            return round(base, int(nums[1]))
        return round(base)
    if name == "min":
        return min(nums) if all(n is not None for n in nums) else None
    if name == "max":
        return max(nums) if all(n is not None for n in nums) else None
    if name == "abs":
        return abs(nums[0]) if nums and nums[0] is not None else None
    if name == "ceil":
        return math.ceil(nums[0]) if nums and nums[0] is not None else None
    if name == "floor":
        return math.floor(nums[0]) if nums and nums[0] is not None else None
    if name == "sqrt":
        n = nums[0] if nums else None
        return math.sqrt(n) if n is not None and n >= 0 else None
    return None


_COMPARE_OPS = {
    _ast.Eq: "dtEq",
    _ast.NotEq: "dtNe",
    _ast.Lt: "dtLt",
    _ast.LtE: "dtLte",
    _ast.Gt: "dtGt",
    _ast.GtE: "dtGte",
}


def _compare(op: type, a: Any, b: Any) -> bool:
    na, nb = _coerce_num(a), _coerce_num(b)
    if isinstance(a, str) or isinstance(b, str) or na is None or nb is None:
        left, right = _to_str(a), _to_str(b)
    else:
        left, right = na, nb
    if op is _ast.Eq:
        return left == right
    if op is _ast.NotEq:
        return left != right
    if op is _ast.Lt:
        return left < right
    if op is _ast.LtE:
        return left <= right
    if op is _ast.Gt:
        return left > right
    if op is _ast.GtE:
        return left >= right
    return False


def _eval_node(node: _ast.AST, row: dict) -> Any:
    if isinstance(node, _ast.Constant):
        return node.value
    if isinstance(node, _ast.Name):
        return row.get(node.id)
    if isinstance(node, _ast.BinOp):
        op = type(node.op)
        a = _eval_node(node.left, row)
        b = _eval_node(node.right, row)
        if op is _ast.Add:
            if _is_number(a) and _is_number(b):
                return a + b
            if isinstance(a, str) or isinstance(b, str):
                return _to_str(a) + _to_str(b)
            return None
        na, nb = _coerce_num(a), _coerce_num(b)
        if na is None or nb is None:
            return None
        if op is _ast.Sub:
            return na - nb
        if op is _ast.Mult:
            return na * nb
        if op is _ast.Div:
            return None if nb == 0 else na / nb
        if op is _ast.FloorDiv:
            return None if nb == 0 else math.floor(na / nb)
        if op is _ast.Mod:
            return None if nb == 0 else na % nb
        if op is _ast.Pow:
            try:
                return na ** nb
            except (ValueError, OverflowError, ZeroDivisionError):
                return None
        return None
    if isinstance(node, _ast.UnaryOp):
        v = _eval_node(node.operand, row)
        if isinstance(node.op, _ast.USub):
            n = _coerce_num(v)
            return None if n is None else -n
        if isinstance(node.op, _ast.UAdd):
            return _coerce_num(v)
        if isinstance(node.op, _ast.Not):
            return not bool(v)
        return None
    if isinstance(node, _ast.Call):
        if isinstance(node.func, _ast.Name) and node.func.id in _FUNCS:
            return _apply_func(
                node.func.id, [_eval_node(a, row) for a in node.args]
            )
        return None
    if isinstance(node, _ast.Compare):
        op = type(node.ops[0])
        return _compare(
            op,
            _eval_node(node.left, row),
            _eval_node(node.comparators[0], row),
        )
    if isinstance(node, _ast.BoolOp):
        values = [_eval_node(v, row) for v in node.values]
        if isinstance(node.op, _ast.And):
            return all(bool(v) for v in values)
        if isinstance(node.op, _ast.Or):
            return any(bool(v) for v in values)
        return None
    return None


def _collect_deps(node: _ast.AST, deps: set) -> None:
    if isinstance(node, _ast.Call):
        if not (isinstance(node.func, _ast.Name) and node.func.id in _FUNCS):
            if isinstance(node.func, _ast.Name):
                deps.add(node.func.id)
            else:
                _collect_deps(node.func, deps)
        for a in node.args:
            _collect_deps(a, deps)
        return
    if isinstance(node, _ast.Name):
        deps.add(node.id)
        return
    for child in _ast.iter_child_nodes(node):
        _collect_deps(child, deps)


def _node_to_js(node: _ast.AST, aliases: dict[str, str] | None = None) -> str:
    if isinstance(node, _ast.Constant):
        if isinstance(node.value, bool):
            return "true" if node.value else "false"
        return json.dumps(node.value)
    if isinstance(node, _ast.Name):
        return "row[" + json.dumps((aliases or {}).get(node.id, node.id)) + "]"
    if isinstance(node, _ast.BinOp):
        op = type(node.op)
        left = _node_to_js(node.left, aliases)
        right = _node_to_js(node.right, aliases)
        if op is _ast.Add:
            return f"dtAdd({left},{right})"
        if op is _ast.Div:
            return f"dtDiv(dtNum({left}),dtNum({right}))"
        if op is _ast.FloorDiv:
            return f"dtFloorDiv(dtNum({left}),dtNum({right}))"
        if op is _ast.Mod:
            return f"dtMod(dtNum({left}),dtNum({right}))"
        if op is _ast.Pow:
            return f"Math.pow(dtNum({left}),dtNum({right}))"
        if op is _ast.Sub:
            return f"(dtNum({left})-dtNum({right}))"
        if op is _ast.Mult:
            return f"(dtNum({left})*dtNum({right}))"
        return "NaN"
    if isinstance(node, _ast.UnaryOp):
        operand = _node_to_js(node.operand, aliases)
        if isinstance(node.op, _ast.USub):
            return f"(-dtNum({operand}))"
        if isinstance(node.op, _ast.UAdd):
            return f"(dtNum({operand}))"
        if isinstance(node.op, _ast.Not):
            return f"(!{operand})"
        return "NaN"
    if isinstance(node, _ast.Call):
        if isinstance(node.func, _ast.Name) and node.func.id in _FUNCS:
            args = [_node_to_js(a, aliases) for a in node.args]
            name = node.func.id
            if name == "round":
                if len(args) >= 2:
                    return f"dtRound(dtNum({args[0]}),{args[1]})"
                return f"dtRound(dtNum({args[0] if args else 0}))"
            if name in ("min", "max"):
                return f"{_FUNC_JS[name]}({','.join('dtNum(' + a + ')' for a in args)})"
            return f"{_FUNC_JS[name]}(dtNum({args[0] if args else 0}))"
        return "NaN"
    if isinstance(node, _ast.Compare):
        js_op = _COMPARE_OPS.get(type(node.ops[0]))
        if js_op:
            return (
                f"{js_op}("
                + ",".join(
                    _node_to_js(x, aliases)
                    for x in [node.left] + list(node.comparators)
                )
                + ")"
            )
        return "NaN"
    if isinstance(node, _ast.BoolOp):
        joiner = "&&" if isinstance(node.op, _ast.And) else "||"
        return "(" + joiner.join(_node_to_js(v, aliases) for v in node.values) + ")"
    return "NaN"


class Formula:
    """Expresión de fórmula sobre columnas. Evaluada con pandas/Numpy y
    compilada a JavaScript para el recálculo instantáneo en el frontend."""

    def __init__(self, expression: str):
        self.expression = expression
        self._aliases = {}

        def replace_bracketed_column(match):
            alias = f"__column_{len(self._aliases)}"
            self._aliases[alias] = match.group(1)
            return alias

        parsed_expression = re.sub(r"\[([^\]]+)\]", replace_bracketed_column, expression)
        self._tree = _ast.parse(parsed_expression, mode="eval").body
        _deps: set = set()
        _collect_deps(self._tree, _deps)
        self.dependencies = sorted(self._aliases.get(dep, dep) for dep in _deps)

    def eval_row(self, row: dict) -> Any:
        eval_row = dict(row)
        for alias, column_name in self._aliases.items():
            eval_row[alias] = row.get(column_name)
        return _eval_node(self._tree, eval_row)

    def to_js(self) -> str:
        return _node_to_js(self._tree, self._aliases)


# ---------------------------------------------------------------------------
# Columnas
# ---------------------------------------------------------------------------

_TYPE_ALIASES = {
    "generic": "Generic",
    "text": "Text",
    "textcolumn": "Text",
    "number": "Number",
    "numbercolumn": "Number",
    "checkbox": "Checkbox",
    "checkboxcolumn": "Checkbox",
    "selectbox": "SelectBox",
    "selectboxcolumn": "SelectBox",
    "select": "SelectBox",
    "multiselect": "Multiselect",
    "multiselectcolumn": "Multiselect",
    "date": "Date",
    "datecolumn": "Date",
    "time": "Time",
    "timecolumn": "Time",
    "datetime": "DateTime",
    "datetimecolumn": "DateTime",
    "link": "Link",
    "linkcolumn": "Link",
    "button": "Button",
    "buttoncolumn": "Button",
    "progress": "Progress",
    "progresscolumn": "Progress",
}


def _canonical_type(value: Any) -> str:
    return _TYPE_ALIASES.get(str(value).strip().lower(), "Generic")


def _column_from(name: str, spec: Any) -> "GenericColumn":
    """Construye una columna desde el shorthand del `column_config`:
    instancia de columna, string con el tipo ("number"/"NumberColumn") o dict
    {"type", "width", "editable", "config", "formula", "on_edit"}."""
    if isinstance(spec, GenericColumn):
        return spec
    if isinstance(spec, dict):
        return GenericColumn(
            name,
            type=_canonical_type(spec.get("type", "Generic")),
            width=int(spec.get("width") or 100),
            config=dict(spec.get("config") or {}),
            editable=bool(spec.get("editable", True)),
            formula=spec.get("formula"),
            on_edit=spec.get("on_edit"),
            not_null=bool(spec.get("not_null", False)),
            label=spec.get("label"),
        )
    return GenericColumn(name, type=_canonical_type(spec))


class GenericColumn:
    def __init__(
        self,
        name: str,
        type: str = "Generic",
        width: int = 100,
        config: dict | None = None,
        editable: bool = True,
        formula: str | None = None,
        on_edit: dict[str, str] | None = None,
        not_null: bool = False,
        label: str | None = None,
    ):
        self.name = name
        self.type = type
        self.width = width
        self.config = config or {}
        self.editable = editable
        self.formula = formula
        # {columna_destino: "expresión"}: se dispara solo cuando el usuario
        # edita ESTA columna; no vuelve a dispararse en cadena.
        self.on_edit = dict(on_edit or {})
        # si el usuario borra el contenido de la celda, se repone "-" (texto)
        # o 0 (numérico) en vez de dejar la celda vacía/null.
        self.not_null = not_null
        # Etiqueta visible del encabezado. La clave de datos sigue siendo `name`.
        self.label = label or name


class TextColumn(GenericColumn):
    def __init__(self, name, width=140, config=None, editable=True, formula=None, on_edit=None, not_null=False):
        super().__init__(name, "Text", width, config, editable, formula, on_edit, not_null)


class NumberColumn(GenericColumn):
    def __init__(self, name, width=100, config=None, editable=True, formula=None, on_edit=None, not_null=False):
        super().__init__(name, "Number", width, config, editable, formula, on_edit, not_null)


class CheckboxColumn(GenericColumn):
    def __init__(self, name, width=70, config=None, editable=True, formula=None, on_edit=None):
        super().__init__(name, "Checkbox", width, config, editable, formula, on_edit)


class SelectBoxColumn(GenericColumn):
    def __init__(self, name, width=140, config=None, editable=True, formula=None, on_edit=None):
        super().__init__(name, "SelectBox", width, config, editable, formula, on_edit)


class MultiselectColumn(GenericColumn):
    def __init__(self, name, width=180, config=None, editable=True, formula=None, on_edit=None):
        super().__init__(name, "Multiselect", width, config, editable, formula, on_edit)


class DateTimeColumn(GenericColumn):
    def __init__(self, name, width=170, config=None, editable=True, formula=None, on_edit=None):
        super().__init__(name, "DateTime", width, config, editable, formula, on_edit)


class DateColumn(GenericColumn):
    def __init__(self, name, width=120, config=None, editable=True, formula=None, on_edit=None):
        super().__init__(name, "Date", width, config, editable, formula, on_edit)


class TimeColumn(GenericColumn):
    def __init__(self, name, width=120, config=None, editable=True, formula=None, on_edit=None):
        super().__init__(name, "Time", width, config, editable, formula, on_edit)


class LinkColumn(GenericColumn):
    def __init__(self, name, width=180, config=None, editable=True, formula=None, on_edit=None):
        super().__init__(name, "Link", width, config, editable, formula, on_edit)


class ButtonColumn(GenericColumn):
    def __init__(self, name, width=110, config=None, editable=False, formula=None, on_edit=None):
        super().__init__(name, "Button", width, config, editable, formula, on_edit)


class ProgressColumn(GenericColumn):
    def __init__(self, name, width=140, config=None, editable=False, formula=None, on_edit=None):
        super().__init__(name, "Progress", width, config, editable, formula, on_edit)


# ---------------------------------------------------------------------------
# Serialización
# ---------------------------------------------------------------------------


def _json_safe(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, bool):
        return bool(v)
    t = type(v)
    if t in (int, float, str):
        if t is float and (math.isnan(v) or math.isinf(v)):
            return None
        return v
    if isinstance(v, (np.integer, np.floating, np.bool_)):
        vv = v.item()
        if isinstance(vv, float) and (math.isnan(vv) or math.isinf(vv)):
            return None
        return vv
    if isinstance(v, (np.datetime64,)):
        return str(v)
    if isinstance(v, (_datetime, _date, _time, pd.Timestamp)):
        return v.isoformat()
    if isinstance(v, pd.Timedelta):
        return str(v)
    if isinstance(v, np.ndarray):
        return [_json_safe(x) for x in v.tolist()]
    if isinstance(v, (list, tuple)):
        return [_json_safe(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _json_safe(x) for k, x in v.items()}
    try:
        return str(v)
    except Exception:
        return None


def _series_json(s: pd.Series) -> list:
    """Serie pandas -> lista de valores JSON-safe, vectorizado cuando el
    dtype lo permite; fallback a `_json_safe` celda a celda."""
    if len(s) == 0:
        return []
    dtype = s.dtype
    if dtype.kind == "b":
        return [bool(v) for v in s.tolist()]
    if dtype.kind == "i":
        if not s.isna().any():
            return list(s.tolist())
    if dtype.kind in "iuf":
        arr = s.to_numpy(dtype="float64")
        out = arr.tolist()
        for i, v in enumerate(out):
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                out[i] = None
        return out
    if dtype.kind == "M":
        out = []
        for v in s.tolist():
            out.append(
                None if pd.isna(v)
                else (v.isoformat() if hasattr(v, "isoformat") else str(v))
            )
        return out
    if dtype.kind == "m":
        return [None if pd.isna(v) else str(v) for v in s.tolist()]
    return [_json_safe(v) for v in s.tolist()]


# ---------------------------------------------------------------------------
# Componente
# ---------------------------------------------------------------------------

_DIR = Path(__file__).parent
_FILES_DIR = _DIR / "data_table_files"

_MOUNT: Callable | None = None


def _get_mount() -> Callable:
    global _MOUNT
    if _MOUNT is None:
        _MOUNT = _components.component(
            "scrava_data_table_v2",
            html=(_FILES_DIR / "table.html").read_text(encoding="utf-8"),
            css=(_FILES_DIR / "table.css").read_text(encoding="utf-8"),
            js=(_FILES_DIR / "table.js").read_text(encoding="utf-8"),
            isolate_styles=True,
        )
    return _MOUNT


def _noop() -> None:
    return None


_theme_cache: dict | None = None


def _load_theme() -> dict:
    """Lee la sección [theme] del .streamlit/config.toml del proyecto y la
    devuelve en el formato que la tabla espera (colores + pila de fuente).

    El frontend de la tabla corre dentro de un Shadow DOM y Streamlit no
    publica sus colores como custom-properties CSS heredables, así que las
    variables se envian por el payload para que la tabla siga SIEMPRE el tema
    del config.toml (fuente de verdad). Si no hay config, se usan los valores
    por defecto de Streamlit (tema claro)."""
    global _theme_cache
    if _theme_cache is not None:
        return _theme_cache

    cfg: dict = {}
    cfg_path = Path.cwd() / ".streamlit" / "config.toml"
    if cfg_path.is_file():
        try:
            with cfg_path.open("rb") as fh:
                cfg = tomllib.load(fh)
        except Exception:  # noqa: BLE001
            cfg = {}

    theme = cfg.get("theme", {}) or {}
    font_map = {
        "sans serif": '"Source Sans Pro", "Helvetica Neue", sans-serif',
        "serif": '"Source Serif 4", Georgia, serif',
        "monospace": '"Source Code Pro", ui-monospace, monospace',
    }
    font_key = str(theme.get("font", "sans serif")).strip().lower()
    primary = str(theme.get("primaryColor", "#ff4b4b"))
    _theme_cache = {
        "primaryColor": primary,
        "backgroundColor": str(theme.get("backgroundColor", "#ffffff")),
        "secondaryBackgroundColor": str(theme.get("secondaryBackgroundColor", "#f0f2f6")),
        "textColor": str(theme.get("textColor", "#262730")),
        "dangerColor": str(theme.get("dangerColor", "#ff2b2b")),
        "linkColor": str(theme.get("linkColor", primary)),
        "font": font_map.get(font_key, '"Source Sans Pro", "Helvetica Neue", sans-serif'),
    }
    return _theme_cache


def _rev(records: list, counter: int) -> str:
    """Firma del payload: cambia si cambian los datos o si se procesó un
    Guardar (counter), para que el frontend adopte estado autoritativo."""
    seed = json.dumps([records, counter], default=str, sort_keys=True)
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


class DataTable:
    def __init__(
        self,
        data: pd.DataFrame,
        column_config: dict | None = None,
        column_order: list | None = None,
        num_rows: str = "fixed",
        edition_enabled: bool = True,
        width="stretch",
        height="content",
        key: str | None = None,
        on_save: Callable[[dict], None] | None = None,
        save_label: str = "Guardar",
        column_groups: list | None = None,
        max_height: int | None = None,
        frozen_columns: int = 0,
        resizable_columns: bool = False,
        totals_row: dict | None = None,
    ):
        """Tabla editable estilo data_editor.

        Al instanciar, el widget se renderiza solo (llama a `show()`). El
        DataFrame editado queda en `dt.edited_df` / como retorno de `show()`.

        Parámetros:
            data: DataFrame de origen. Se copia; los edits (auto-persistidos)
                NO se vuelcan de vuelta a él a menos que uses `on_save`.
            column_config: dict {nombre_de_columna: especificación}. La
                especificación puede ser:
                  * una instancia de columna (ver módulo), p. ej.
                    NumberColumn("Precio", config={"format": "%.2f"}, formula="Bs / 7.25");
                  * un string con el tipo ("text", "number", "selectbox",
                    "multiselect", "checkbox", "date", "time", "datetime",
                    "link", "button", "progress");
                  * un dict {"type", "width", "editable", "config", "formula"}.
                Solo los nombres listados se tocan; el resto queda "text".
            column_order: permutación de las columnas a mostrar (el resto
                aparece al final en el orden del DataFrame).
            num_rows: "fixed" (sin filas nuevas) o "dynamic" (botón "+ Agregar
                fila"). Borrar filas siempre está disponible si `edition_enabled`.
            edition_enabled: activa/desactiva la edición de celdas y filas.
            width: "stretch" (ancho de la página) o ancho en px.
            height: "content" (auto) o alto en px.
            key: id único del componente en la sesión. Si no se pasa, se deriva
                de la configuración (mismo key = mismo estado persistido).
            on_save: callback `(snapshot: dict) -> None` que se llama tras cada
                auto-commit con {"id", "updated": [{idx, record}], "added",
                "deleted": [índices base]}. Úsalo para escribir en tu DB.
            save_label: histórico (ya no hay botón Guardar); se conserva por
                compatibilidad.
            column_groups: encabezado agrupado opcional. Lista de
                {"label": "Enero", "columns": ["Q Ene", "Tkt Ene", ...]}. Los
                grupos deben cubrir las columnas visibles en orden. Si se omite,
                la tabla mantiene el encabezado de una sola fila.
            max_height: alto máximo en pixeles del area desplazable de la tabla.
                Si se omite se usa el maximo historico (620px o 55vh).
            frozen_columns: cantidad de columnas iniciales que quedan fijas al
                hacer scroll horizontal. 0 (default) no fija ninguna.
            resizable_columns: permite arrastrar el borde de cada encabezado
                para cambiar el ancho de la columna. Los anchos se guardan en el
                navegador por `key`. False (default) mantiene el comportamiento
                historico.
            totals_row: fila de totales opcional. Dict {columna: spec} donde
                spec puede ser {"type": "sum"}, {"type": "ratio", "numerator":
                col, "denominator": col, "multiplier": n}, {"type": "label",
                "value": texto} o {"type": "blank"}. Se calcula sobre las filas
                visibles (despues de los filtros de la tabla).

        Uso:
            from scrava_core.ui.widgets.data_table import DataTable, NumberColumn

            dt = DataTable(
                df,
                column_config={
                    "Producto": "text",
                    "Precio": {"type": "number", "config": {"format": "%.2f"}},
                    "Total": NumberColumn("Total", editable=False, formula="Precio * Cantidad"),
                },
                column_order=["Producto", "Precio", "Cantidad", "Total"],
                num_rows="dynamic",
                on_save=lambda snap: guardar_en_db(snap),
            )
            # dt.edited_df / dt.show()  -> DataFrame inline
        """
        self.data = data.copy() if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
        self.column_config = {
            name: _column_from(name, cfg)
            for name, cfg in (column_config or {}).items()
        }
        self.num_rows = num_rows
        self.edition_enabled = edition_enabled
        self.width = width
        self.height = height
        self.on_save = on_save
        # Histórico: era la etiqueta del botón Guardar. El widget ya no muestra
        # botón (los cambios se auto-persisten), el parámetro se conserva por
        # compatibilidad y solo controla que la edición haga commit al salir.
        self.save_label = save_label
        # Encabezado agrupado opcional: [{"label": "Enero", "columns": [...]}]
        self.column_groups = column_groups or []
        self.max_height = max_height
        self.frozen_columns = max(0, int(frozen_columns or 0))
        self.resizable_columns = bool(resizable_columns)
        self.totals_row = totals_row or {}

        self._columns = self._resolve_columns(column_order)
        self.key = key or self._default_key()

        self.result = None
        self.edited_df: pd.DataFrame | None = None
        self.filters: dict = {}
        self.sort_order: list = []
        self._shown = False

        # Render automático al instanciar
        try:
            self.show()
        except Exception:  # noqa: BLE001
            self._shown = False

    # -- configuración ----------------------------------------------------

    def _resolve_columns(self, column_order: list | None) -> list:
        seen: set = set()
        cols: list = []
        order = [c for c in (column_order or [])]
        for name in order + list(self.column_config.keys()):
            if name in seen:
                continue
            seen.add(name)
            cols.append(self.column_config.get(name) or GenericColumn(name))
        for name in self.data.columns:
            if name not in seen:
                seen.add(name)
                cols.append(GenericColumn(name))
        return cols

    def _default_key(self) -> str:
        identity = {
            "cols": [
                (
                    c.name, c.type, c.width, bool(c.editable), bool(c.formula),
                    sorted(c.on_edit.items()),
                )
                for c in self._columns
            ],
            "num_rows": self.num_rows,
            "edition_enabled": self.edition_enabled,
            "width": self.width,
            "height": self.height,
        }
        digest = hashlib.sha1(
            json.dumps(identity, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16]
        return f"scrava_dt_{digest}"

    def _serialized_config(self) -> list:
        conf = []
        for col in self._columns:
            cfg = col.config or {}
            item: dict = {
                "name": col.name,
                "label": col.label or col.name,
                "type": col.type,
                "editable": bool(col.editable and self.edition_enabled and not col.formula),
                "width": col.width,
                "computed": bool(col.formula),
                "not_null": bool(col.not_null),
            }
            if col.formula:
                f = Formula(col.formula)
                item["formula"] = {
                    "js": f.to_js(),
                    "deps": f.dependencies,
                    "expression": col.formula,
                }
            if col.on_edit:
                item["on_edit"] = [
                    {"target": target, "js": Formula(expr).to_js(), "deps": Formula(expr).dependencies}
                    for target, expr in col.on_edit.items()
                ]
            if col.type == "Number":
                for k in ("min", "max", "step"):
                    if cfg.get(k) is not None:
                        item[k] = cfg[k]
                item["format"] = cfg.get("format") or "%.2f"
            elif col.type in ("SelectBox", "Multiselect"):
                item["options"] = [_json_safe(o) for o in (cfg.get("options") or [])]
            elif col.type == "Link":
                item["target"] = cfg.get("target") or "_blank"
            elif col.type == "Button":
                item["label"] = cfg.get("label") or col.name
            elif col.type == "Progress":
                item["min_value"] = cfg.get("min_value", 0)
                item["max_value"] = cfg.get("max_value", 100)
            conf.append(item)
        return conf

    # -- datos -------------------------------------------------------------

    def _initial_records(self) -> list:
        """Registros base (sin columnas calculadas) listos para el payload."""
        base = [c for c in self._columns if not c.formula]
        names = [c.name for c in base]
        if not names:
            return []
        lists = [_series_json(self.data[name]) for name in names]
        return [dict(zip(names, vals)) for vals in zip(*lists)]

    def _ordered_formulas(self) -> list[tuple[str, Formula]]:
        """Pares (columna, Formula) en orden topológico (deps primero)."""
        formulas = [
            (c.name, Formula(c.formula)) for c in self._columns if c.formula
        ]
        fmap = dict(formulas)
        deps = {
            name: [d for d in f.dependencies if d in fmap]
            for name, f in formulas
        }
        ordered: list[str] = []
        seen: set = set()

        def visit(name: str) -> None:
            if name in seen:
                return
            seen.add(name)
            for d in deps.get(name, []):
                visit(d)
            ordered.append(name)

        for name in deps:
            visit(name)
        return [(name, fmap[name]) for name in ordered]

    def _finalize_records(self, records: list) -> list:
        if not records:
            return []
        base = [c for c in self._columns if not c.formula]
        out = []
        for src in records:
            out.append({c.name: _json_safe(src.get(c.name)) for c in base})
        for name, formula in self._ordered_formulas():
            for rec in out:
                rec[name] = formula.eval_row(rec)
        return out

    def _records_to_df(self, records: list) -> pd.DataFrame:
        cols = [c.name for c in self._columns]
        if not records:
            return pd.DataFrame(columns=cols)
        df = pd.DataFrame(records, columns=cols)
        for col in self._columns:
            name = col.name
            if col.type == "Number":
                df[name] = pd.to_numeric(df[name], errors="coerce")
            elif col.type == "Checkbox":
                df[name] = df[name].map(
                    lambda v: bool(v) if v is not None else False
                )
            else:
                df[name] = df[name].astype(object)
        return df

    # -- renderizado -------------------------------------------------------

    def _apply_snapshot(self, snap: dict) -> None:
        """Aplica el snapshot de un Guardar del navegador sobre `self.data`.
        `updated[].idx` es el índice POSICIONAL de la fila original."""
        df = self.data
        base_names = [c.name for c in self._columns if not c.formula]
        updated = snap.get("updated") or []
        current_records = self._initial_records() if updated else []
        column_positions = {
            name: df.columns.get_loc(name)
            for name in (current_records[0] if current_records else ())
        }

        for item in updated:
            if not isinstance(item, dict):
                continue
            try:
                pos = int(item.get("idx"))
            except (TypeError, ValueError):
                continue
            if not (0 <= pos < len(current_records)):
                continue
            rec = item.get("record") or {}
            if not isinstance(rec, dict):
                continue
            current = current_records[pos]
            for name, value in rec.items():
                if name in column_positions and value != current[name]:
                    df.iat[pos, column_positions[name]] = value
                    current[name] = value

        try:
            deleted = sorted(
                {int(i) for i in (snap.get("deleted") or []) if i is not None},
                reverse=True,
            )
        except (TypeError, ValueError):
            deleted = []
        if deleted:
            index = list(df.index)
            drop = [index[p] for p in deleted if 0 <= p < len(df)]
            if drop:
                df = df.drop(index=drop).reset_index(drop=True)

        added = [r for r in (snap.get("added") or []) if isinstance(r, dict)]
        if added:
            rows = [
                {name: rec.get(name) for name in base_names if name in df.columns}
                for rec in added
            ]
            df = pd.concat(
                [df, pd.DataFrame(rows, columns=list(df.columns))],
                ignore_index=True,
            )

        self.data = df

    def show(self) -> pd.DataFrame:
        """Renderiza (o en modo init, reutiliza) la tabla y devuelve el
        DataFrame con los edits ya aplicados. `__init__` ya la renderiza;
        llamar `show()` de nuevo en el mismo run devuelve el resultado cacheado
        para no montar el componente dos veces (key duplicada)."""
        if self._shown:
            return self.edited_df

        mount = _get_mount()
        key = self.key

        # -- restaurar el estado persistido (auto-commit previos) ------------
        # El snapshot se aplica sobre `self.data`, pero el DataTable se
        # reconstruye en cada rerun desde el DataFrame original; por eso se
        # guarda el estado editado en session_state y se restaura aquí.
        stored = st.session_state.get(f"{key}__dt_data")
        if isinstance(stored, list) and stored:
            try:
                self.data = self._records_to_df(stored)
            except Exception:  # noqa: BLE001
                pass

        # -- procesar un Guardar del navegador (trigger "save") -------------
        counter = int(st.session_state.get(f"{key}__dt_save_n", 0) or 0)
        state = st.session_state.get(key, {}) or {}
        save = state.get("save")
        records = finalized = None
        if isinstance(save, dict) and save.get("id"):
            marker = f"{key}__dt_last_save"
            if save.get("id") != st.session_state.get(marker):
                st.session_state[marker] = save["id"]
                counter += 1
                st.session_state[f"{key}__dt_save_n"] = counter
                try:
                    self._apply_snapshot(save)
                except Exception as exc:  # noqa: BLE001
                    st.error(f"No se pudo aplicar el Guardar: {exc}")
                # persiste el estado editado para los próximos reruns
                records = self._initial_records()
                finalized = self._finalize_records(records)
                st.session_state[f"{key}__dt_data"] = finalized
                if callable(self.on_save):
                    try:
                        self.on_save(save)
                    except Exception as exc:  # noqa: BLE001
                        st.error(f"Error en on_save: {exc}")
        self._save_counter = counter

        if records is None:
            records = self._initial_records()

        payload = {
            "key": key,
            "rev": _rev(records, counter),
            "rows": records,
            "config": self._serialized_config(),
            "columnGroups": self.column_groups,
            "maxHeight": self.max_height,
            "frozenColumns": self.frozen_columns,
            "resizableColumns": self.resizable_columns,
            "totalsRow": self.totals_row,
            "num_rows": self.num_rows,
            "edition_enabled": self.edition_enabled,
            "save_label": self.save_label,
            "theme": _load_theme(),
        }

        result = mount(
            data=payload,
            key=key,
            width=self.width,
            height=self.height,
            on_button_change=_noop,
        )
        self.result = result

        if getattr(result, "button", None):
            col_name = result.button.get("col") if isinstance(result.button, dict) else None
            col_cfg = self.column_config.get(col_name)
            action = (col_cfg.config or {}).get("action") if col_cfg else None
            if callable(action):
                action()

        if finalized is None:
            finalized = self._finalize_records(records)
        self.edited_df = self._records_to_df(finalized)
        self._shown = True
        return self.edited_df

    def __call__(self) -> pd.DataFrame:
        return self.show()
