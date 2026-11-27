import ast
import builtins
import datetime as dt
import operator

import numpy as np
import pandas as pd


class FormulaError(ValueError):
    """Expresion derivada invalida."""


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
}

_COMPARE_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}

MAX_EXPRESSION_LENGTH = 500


def _is_series(value) -> bool:
    return isinstance(value, pd.Series)


def _is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _as_text(value):
    if _is_series(value):
        return value.astype("string").fillna("")
    return "" if _is_blank(value) else str(value)


def _broadcast(value, index: pd.Index) -> pd.Series:
    if _is_series(value):
        return value.reindex(index)
    return pd.Series([value] * len(index), index=index)


def _round(value, digits=0):
    digits = int(digits)
    if _is_series(value):
        return value.round(digits)
    return builtins.round(float(value), digits)


def _abs(value):
    if _is_series(value):
        return value.abs()
    return builtins.abs(value)


def _min(*values):
    if len(values) == 1 and _is_series(values[0]):
        return values[0].min()
    if any(_is_series(value) for value in values):
        frame = pd.concat([_broadcast(value, _index_of(values)) for value in values], axis=1)
        return frame.min(axis=1)
    return builtins.min(values)


def _max(*values):
    if len(values) == 1 and _is_series(values[0]):
        return values[0].max()
    if any(_is_series(value) for value in values):
        frame = pd.concat([_broadcast(value, _index_of(values)) for value in values], axis=1)
        return frame.max(axis=1)
    return builtins.max(values)


def _index_of(values):
    for value in values:
        if _is_series(value):
            return value.index
    raise FormulaError("No hay indice para alinear la expresion.")


def _concat(*values):
    if not any(_is_series(value) for value in values):
        return "".join(_as_text(value) for value in values)

    index = _index_of(values)
    result = _broadcast(_as_text(values[0]), index).astype("string")
    for value in values[1:]:
        result = result + _broadcast(_as_text(value), index).astype("string")
    return result.fillna("")


def _upper(value):
    if _is_series(value):
        return value.astype("string").str.upper()
    return _as_text(value).upper()


def _lower(value):
    if _is_series(value):
        return value.astype("string").str.lower()
    return _as_text(value).lower()


def _strip(value):
    if _is_series(value):
        return value.astype("string").str.strip()
    return _as_text(value).strip()


def _replace(value, old, new):
    if _is_series(value):
        return value.astype("string").str.replace(old, new, regex=False)
    return _as_text(value).replace(str(old), str(new))


def _contains(value, text):
    if _is_series(value):
        return value.astype("string").str.contains(str(text), case=False, na=False, regex=False)
    return str(text).lower() in _as_text(value).lower()


def _coalesce(value, fallback):
    if _is_series(value):
        return value.fillna(fallback)
    return fallback if _is_blank(value) else value


def _date_serial(year, month, day=1):
    epoch = pd.Timestamp("1899-12-30")
    if any(_is_series(value) for value in (year, month, day)):
        index = _index_of((year, month, day))
        dates = pd.to_datetime(
            {
                "year": _broadcast(year, index),
                "month": _broadcast(month, index),
                "day": _broadcast(day, index),
            },
            errors="coerce",
        )
        return (dates - epoch).dt.days
    return (dt.date(int(year), int(month), int(day)) - dt.date(1899, 12, 30)).days


def _date_part(value, part):
    if _is_series(value):
        dates = pd.to_datetime(value, errors="coerce")
        return getattr(dates.dt, part)
    return getattr(pd.Timestamp(value), part)


def _if_else(condition, when_true, when_false):
    if _is_series(condition):
        return pd.Series(
            np.where(condition.fillna(False), when_true, when_false),
            index=condition.index,
        )
    return when_true if condition else when_false


def _to_int(value):
    if _is_series(value):
        return pd.to_numeric(value, errors="coerce").astype("Int64")
    return int(value)


def _to_float(value):
    if _is_series(value):
        return pd.to_numeric(value, errors="coerce")
    return float(value)


_FUNCTIONS = {
    "round": _round,
    "abs": _abs,
    "min": _min,
    "max": _max,
    "concat": _concat,
    "upper": _upper,
    "lower": _lower,
    "strip": _strip,
    "replace": _replace,
    "contains": _contains,
    "coalesce": _coalesce,
    "date_serial": _date_serial,
    "year": lambda value: _date_part(value, "year"),
    "month": lambda value: _date_part(value, "month"),
    "day": lambda value: _date_part(value, "day"),
    "if_else": _if_else,
    "int": _to_int,
    "float": _to_float,
}


def _safe_divide(left, right):
    if _is_series(left) or _is_series(right):
        result = left / right
        return result.replace([np.inf, -np.inf], np.nan)
    if right == 0:
        return np.nan
    return left / right


def _eval(node, context):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float, str, bool)) or node.value is None:
            return node.value
        raise FormulaError(f"Constante no permitida: {node.value!r}")

    if isinstance(node, ast.Name):
        if node.id in context:
            return context[node.id]
        raise FormulaError(f"Nombre desconocido: {node.id}")

    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Div):
            return _safe_divide(_eval(node.left, context), _eval(node.right, context))
        operation = _BIN_OPS.get(type(node.op))
        if operation is None:
            raise FormulaError(f"Operador no permitido: {type(node.op).__name__}")
        return operation(_eval(node.left, context), _eval(node.right, context))

    if isinstance(node, ast.UnaryOp):
        operand = _eval(node.operand, context)
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return operand
        if isinstance(node.op, ast.Not):
            return ~operand
        raise FormulaError(f"Operador unario no permitido: {type(node.op).__name__}")

    if isinstance(node, ast.Compare):
        left = _eval(node.left, context)
        result = None
        for operation_node, comparator_node in zip(node.ops, node.comparators):
            operation = _COMPARE_OPS.get(type(operation_node))
            if operation is None:
                raise FormulaError(f"Comparador no permitido: {type(operation_node).__name__}")
            right = _eval(comparator_node, context)
            partial = operation(left, right)
            result = partial if result is None else result & partial
            left = right
        return result

    if isinstance(node, ast.BoolOp):
        values = [_eval(value, context) for value in node.values]
        result = values[0]
        for value in values[1:]:
            result = result & value if isinstance(node.op, ast.And) else result | value
        return result

    if isinstance(node, ast.Subscript):
        target = _eval(node.value, context)
        index = _eval(node.slice, context)
        if isinstance(target, pd.DataFrame):
            if index in target.columns:
                return target[index]
            raise FormulaError(f"La columna '{index}' no existe en df.")
        raise FormulaError(
            "Solo se permite acceder a columnas con df['columna']."
        )

    if isinstance(node, ast.Attribute):
        target = _eval(node.value, context)
        if isinstance(target, pd.DataFrame) and node.attr in target.columns:
            return target[node.attr]
        raise FormulaError(f"Atributo no permitido: {node.attr}")

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise FormulaError("Solo se permiten llamadas a funciones conocidas.")
        function = _FUNCTIONS.get(node.func.id)
        if function is None:
            raise FormulaError(f"Funcion no permitida: {node.func.id}")
        if node.keywords:
            raise FormulaError("Las funciones no aceptan argumentos con nombre.")
        return function(*[_eval(arg, context) for arg in node.args])

    raise FormulaError(f"Expresion no permitida: {type(node).__name__}")


def evaluate(expression: str, context: dict) -> object:
    """Evalua una expresion segura sobre columnas y parametros.

    Devuelve un escalar o una Serie alineada al indice de las columnas.
    """
    expression = (expression or "").strip()
    if not expression:
        raise FormulaError("La expresion esta vacia.")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise FormulaError("La expresion es demasiado larga.")

    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"Expresion invalida: {exc.msg}") from exc

    return _eval(tree.body, context)
