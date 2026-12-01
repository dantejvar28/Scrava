"""Logica pura del calendario de programaciones de ScravaLink.

Convierte ``QueryCorrespondence.UpdateBehavior`` (JSON) en eventos de
calendario y calcula cambios de frecuencia al mover eventos.

Este modulo no importa Streamlit, pyodbc ni la capa de base de datos, y no
ejecuta nada al importarse. La validacion de forma sigue la misma logica que
``updater.py`` (``_extract_trigger``): ``type`` por defecto ``cron``, argumentos
bajo ``args[type]`` y los tipos de trigger ``cron``, ``interval`` y
``datetime``.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

MAX_OCCURRENCES = 5000
SOURCE = "scravalink"

ONCE = "once"
DAILY = "daily"
WEEKDAYS = "weekdays"
WEEKLY = "weekly"
MONTHLY = "monthly"
INTERVAL = "interval"
CUSTOM = "custom"
KINDS = frozenset({ONCE, DAILY, WEEKDAYS, WEEKLY, MONTHLY, INTERVAL, CUSTOM})
_SERIES_KINDS = KINDS - {ONCE}

_RUN_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_ISO_FORMAT = "%Y-%m-%dT%H:%M:%S"
_DOW_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DOW_INDEX = {name: index for index, name in enumerate(_DOW_NAMES)}
_DOW_ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_WEEKDAY_SET = frozenset(range(5))
_ALL_DAYS = frozenset(range(7))
_NULL_TOKENS = frozenset({"", "null", "none", "nan", "undefined", "{}", "[]"})
_CRON_KEYS = frozenset({"hour", "minute", "day", "day_of_week", "month"})
_INTERVAL_KEYS = frozenset({"minutes", "hours", "days"})


class MoveNotAllowed(ValueError):
    """El cambio solicitado no puede aplicarse a la programacion."""


class _Invalid(Exception):
    """Programacion no interpretable (uso interno; nunca sale del modulo)."""


@dataclass(frozen=True)
class _Analysis:
    kind: str
    ftype: str
    targs: dict
    hours: frozenset = frozenset()
    minutes: frozenset = frozenset()
    days: frozenset | None = None
    months: frozenset | None = None
    dows: frozenset | None = None
    hour: int | None = None
    minute: int | None = None
    day: int | None = None
    run_at: datetime | None = None
    interval: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdigit():
            return int(text)
    return None


def _resolve_token(token: str, lo: int, hi: int, names: dict | None) -> int:
    token = token.strip()
    if names and token in names:
        value = names[token]
    else:
        value = _as_int(token)
        if value is None:
            raise _Invalid(f"valor no reconocido: {token!r}")
    if not lo <= value <= hi:
        raise _Invalid(f"valor fuera de rango: {value}")
    return value


def _parse_field(raw: Any, lo: int, hi: int, names: dict | None = None) -> frozenset[int]:
    """Convierte un campo cron (int, lista, '*', '*/N', 'a-b', 'a,b') en un conjunto."""
    if isinstance(raw, bool):
        raise _Invalid("booleano no es un campo cron")
    if isinstance(raw, int):
        if not lo <= raw <= hi:
            raise _Invalid(f"valor fuera de rango: {raw}")
        return frozenset({raw})
    if isinstance(raw, (list, tuple)):
        if not raw:
            raise _Invalid("lista vacia")
        values: set[int] = set()
        for item in raw:
            values |= _parse_field(item, lo, hi, names)
        return frozenset(values)
    if not isinstance(raw, str) or not raw.strip():
        raise _Invalid("campo cron vacio o no textual")

    text = raw.strip().lower()
    values = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise _Invalid("elemento vacio en lista")
        base, has_step, step_text = part.partition("/")
        step = 1
        if has_step:
            parsed_step = _as_int(step_text)
            if parsed_step is None or parsed_step < 1:
                raise _Invalid(f"paso no valido: {part!r}")
            step = parsed_step
        base = base.strip()
        if base == "*":
            values.update(range(lo, hi + 1, step))
        elif "-" in base:
            if base.count("-") != 1:
                raise _Invalid(f"rango no valido: {base!r}")
            low_text, _, high_text = base.partition("-")
            low = _resolve_token(low_text, lo, hi, names)
            high = _resolve_token(high_text, lo, hi, names)
            if low <= high:
                values.update(range(low, high + 1, step))
            elif names is not None:
                # Rangos de dia de semana que cruzan el domingo (ej. fri-mon).
                sequence = list(range(low, hi + 1)) + list(range(lo, high + 1))
                values.update(sequence[::step])
            else:
                raise _Invalid(f"rango invertido: {base!r}")
        else:
            if has_step:
                raise _Invalid(f"paso sobre un valor unico: {part!r}")
            values.add(_resolve_token(base, lo, hi, names))
    return frozenset(values)


def _analyze_cron(targs: dict) -> _Analysis:
    spec = {key: value for key, value in targs.items() if value is not None and not (isinstance(value, str) and not value.strip())}
    if not spec:
        raise _Invalid("cron sin argumentos")
    if set(spec) - _CRON_KEYS:
        raise _Invalid(f"campos cron no soportados: {sorted(set(spec) - _CRON_KEYS)}")

    has_date_field = any(key in spec for key in ("day", "day_of_week", "month"))
    hour_raw = spec.get("hour")
    minute_raw = spec.get("minute")
    # Igual que APScheduler: los campos menos significativos que el primero
    # indicado toman su valor inicial; si no hay hora, se usa 00:00.
    if hour_raw is None and minute_raw is None:
        if not has_date_field:
            raise _Invalid("cron sin hora ni fecha")
        hour_raw, minute_raw = 0, 0
    elif minute_raw is None:
        minute_raw = 0
    elif hour_raw is None:
        hour_raw = "*"

    hours = _parse_field(hour_raw, 0, 23)
    minutes = _parse_field(minute_raw, 0, 59)
    months = _parse_field(spec["month"], 1, 12) if "month" in spec else None
    days = _parse_field(spec["day"], 1, 31) if "day" in spec else None
    dows = _parse_field(spec["day_of_week"], 0, 6, _DOW_INDEX) if "day_of_week" in spec else None

    hour = _as_int(hour_raw)
    minute = _as_int(minute_raw)
    day = _as_int(spec.get("day"))
    timed = hour is not None and minute is not None

    if months is None and days is None and dows is None and timed:
        kind = DAILY
    elif months is None and days is None and dows is not None and timed and dows != _ALL_DAYS:
        kind = WEEKDAYS if dows == _WEEKDAY_SET else WEEKLY
    elif months is None and dows is None and days is not None and day is not None and timed:
        kind = MONTHLY
    else:
        kind = CUSTOM

    return _Analysis(
        kind=kind,
        ftype="cron",
        targs=targs,
        hours=hours,
        minutes=minutes,
        days=days,
        months=months,
        dows=dows,
        hour=hour,
        minute=minute,
        day=day,
    )


def _analyze_interval(targs: dict) -> _Analysis:
    if not isinstance(targs, dict):
        raise _Invalid("interval sin argumentos")
    spec = {key: value for key, value in targs.items() if value is not None}
    if not spec or set(spec) - _INTERVAL_KEYS:
        raise _Invalid("interval con claves no soportadas o vacio")
    amounts: dict[str, int] = {}
    for key, value in spec.items():
        number = _as_int(value)
        if number is None or number < 1:
            raise _Invalid(f"intervalo no valido en {key}: {value!r}")
        amounts[key] = number
    return _Analysis(kind=INTERVAL, ftype="interval", targs=targs, interval=amounts)


def _analyze_datetime(targs: dict) -> _Analysis:
    if not isinstance(targs, dict):
        raise _Invalid("datetime sin argumentos")
    raw = targs.get("run_date")
    if isinstance(raw, datetime):
        run_at = raw
    elif isinstance(raw, str) and raw.strip():
        text = raw.strip()
        try:
            run_at = datetime.strptime(text, _RUN_DATE_FORMAT)
        except ValueError:
            try:
                run_at = datetime.fromisoformat(text)
            except ValueError as exc:
                raise _Invalid(f"run_date no valido: {raw!r}") from exc
    else:
        raise _Invalid("run_date ausente")
    return _Analysis(kind=ONCE, ftype="datetime", targs=targs, run_at=run_at.replace(tzinfo=None))


def _analyze(behavior: Any) -> _Analysis:
    if not isinstance(behavior, dict):
        raise _Invalid("UpdateBehavior no es un objeto")
    frequency = behavior.get("frecuencia")
    if not isinstance(frequency, dict):
        raise _Invalid("falta frecuencia")
    ftype = frequency.get("type", "cron")
    if not isinstance(ftype, str):
        raise _Invalid("tipo de frecuencia no textual")
    ftype = ftype.strip().lower()
    args = frequency.get("args")
    if not isinstance(args, dict):
        raise _Invalid("frecuencia sin args")
    targs = args.get(ftype)
    if not isinstance(targs, dict):
        raise _Invalid(f"args.{ftype} ausente")
    if ftype == "cron":
        return _analyze_cron(targs)
    if ftype == "interval":
        return _analyze_interval(targs)
    if ftype == "datetime":
        return _analyze_datetime(targs)
    raise _Invalid(f"tipo de trigger no soportado: {ftype}")


def _load_behavior(raw: Any) -> dict | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = bytes(raw).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.lower() in _NULL_TOKENS:
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _table_name(value: Any) -> str | None:
    if value is None or isinstance(value, float):
        return None
    text = str(value).strip()
    return text or None


# ---------------------------------------------------------------------------
# Expansion to calendar events
# ---------------------------------------------------------------------------

def _to_window_bound(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime.combine(value, time())
    raise TypeError("start/end deben ser datetime o date")


def _make_event(index: int, table: str, kind: str, when: datetime, *, title: str | None = None,
                all_day: bool = False, editable: bool = True) -> dict:
    iso = when.strftime(_ISO_FORMAT)
    return {
        "id": f"{SOURCE}:{index}:{table}:{iso}",
        "title": title or table,
        "start": iso,
        "allDay": all_day,
        "editable": editable,
        "extendedProps": {
            "series_id": table,
            "kind": kind,
            "group": table,
            "source": SOURCE,
        },
    }


def _day_matches(analysis: _Analysis, day: date) -> bool:
    if analysis.months is not None and day.month not in analysis.months:
        return False
    if analysis.days is not None and day.day not in analysis.days:
        return False
    if analysis.dows is not None and day.weekday() not in analysis.dows:
        return False
    return True


def _expand_cron(index: int, table: str, analysis: _Analysis, lower: datetime, upper: datetime,
                 limit: int) -> list[dict]:
    events: list[dict] = []
    hours = sorted(analysis.hours)
    minutes = sorted(analysis.minutes)
    day = lower.date()
    last_day = upper.date()
    while day <= last_day and len(events) < limit:
        if _day_matches(analysis, day):
            for hour in hours:
                for minute in minutes:
                    when = datetime.combine(day, time(hour, minute))
                    if lower <= when < upper:
                        events.append(_make_event(index, table, analysis.kind, when))
                        if len(events) >= limit:
                            return events
        day += timedelta(days=1)
    return events


def _interval_label(analysis: _Analysis) -> str:
    amounts = analysis.interval
    if set(amounts) == {"minutes"}:
        return f"{amounts['minutes']} min"
    if set(amounts) == {"hours"}:
        return f"{amounts['hours']} h"
    if set(amounts) == {"days"}:
        return f"{amounts['days']} días"
    total_minutes = amounts.get("days", 0) * 1440 + amounts.get("hours", 0) * 60 + amounts.get("minutes", 0)
    return f"{total_minutes} min"


def _expand_interval(index: int, table: str, analysis: _Analysis, lower: datetime, upper: datetime,
                     limit: int) -> list[dict]:
    events: list[dict] = []
    label = _interval_label(analysis)
    title = f"{table} (cada {label})"
    anchor = lower.date()
    day_mode = set(analysis.interval) == {"days"}
    every_days = analysis.interval.get("days", 1)
    day = anchor
    while len(events) < limit and datetime.combine(day, time()) < upper:
        if not day_mode or (day - anchor).days % every_days == 0:
            events.append(_make_event(index, table, INTERVAL, datetime.combine(day, time()),
                                      title=title, all_day=True, editable=False))
        day += timedelta(days=1)
    return events


def _expand_once(index: int, table: str, analysis: _Analysis, lower: datetime, upper: datetime) -> list[dict]:
    if analysis.run_at is not None and lower <= analysis.run_at < upper:
        return [_make_event(index, table, ONCE, analysis.run_at)]
    return []


def _expand(index: int, table: str, analysis: _Analysis, lower: datetime, upper: datetime,
            limit: int) -> list[dict]:
    if analysis.kind == ONCE:
        return _expand_once(index, table, analysis, lower, upper)
    if analysis.kind == INTERVAL:
        return _expand_interval(index, table, analysis, lower, upper, limit)
    return _expand_cron(index, table, analysis, lower, upper, limit)


def _frequency_text(analysis: _Analysis) -> str:
    """Frecuencia en lenguaje natural para el popover ("todos los lunes a las 09:00")."""
    if analysis.kind == WEEKLY:
        return "todos " + _describe_analysis(analysis)
    return _describe_analysis(analysis)


def _event_meta(analysis: _Analysis, behavior: dict) -> dict:
    """Datos de frecuencia que el componente muestra en el popover y en la leyenda."""
    meta: dict[str, str] = {"frequency": _frequency_text(analysis)}
    if analysis.kind == INTERVAL:
        meta["every"] = f"cada {_interval_label(analysis)}"
    frecuencia = behavior.get("frecuencia")
    if frecuencia is not None:
        meta["frequency_json"] = json.dumps(frecuencia, ensure_ascii=False, indent=2, sort_keys=True)
    return meta


def build_events(rows: list[dict], start: datetime, end: datetime) -> list[dict]:
    """Expande las programaciones de ScravaLink en eventos dentro de [start, end).

    ``rows`` son dicts con ``TableName`` y ``UpdateBehavior`` (str JSON, dict o
    None). Las filas con programacion nula o invalida se omiten sin lanzar
    excepciones. Se emiten como maximo ``MAX_OCCURRENCES`` eventos por llamada.

    Cada evento lleva en ``extendedProps``: ``frequency`` (texto en espanol),
    ``every`` (solo intervalos, p. ej. "cada 30 min") y ``frequency_json`` (el
    bloque ``frecuencia`` guardado, como texto JSON).
    """
    try:
        lower = _to_window_bound(start)
        upper = _to_window_bound(end)
    except TypeError:
        return []
    if upper <= lower or not isinstance(rows, (list, tuple)):
        return []

    events: list[dict] = []
    for index, row in enumerate(rows):
        if len(events) >= MAX_OCCURRENCES:
            break
        if not isinstance(row, dict):
            continue
        table = _table_name(row.get("TableName"))
        if table is None:
            continue
        behavior = _load_behavior(row.get("UpdateBehavior"))
        if behavior is None:
            continue
        try:
            analysis = _analyze(behavior)
        except _Invalid:
            continue
        try:
            produced = _expand(index, table, analysis, lower, upper, MAX_OCCURRENCES - len(events))
            meta = _event_meta(analysis, behavior)
        except (OverflowError, ValueError):
            continue
        for event in produced:
            event["extendedProps"].update(meta)
        events.extend(produced)
    return events


# ---------------------------------------------------------------------------
# Moves
# ---------------------------------------------------------------------------

def is_series(kind: str) -> bool:
    """True si el tipo representa una serie recurrente (no una ejecucion unica)."""
    return kind in _SERIES_KINDS


def _format_dows(days: set[int]) -> str:
    return ",".join(_DOW_NAMES[day] for day in sorted(days))


def apply_move(behavior: dict, kind: str, old_start: datetime, new_start: datetime) -> dict:
    """Devuelve una copia de ``behavior`` con la nueva frecuencia tras mover un evento.

    Solo cambia ``frecuencia``; el resto de claves se conserva tal cual.
    Lanza ``MoveNotAllowed`` si el tipo no admite mover, si la fecha es pasada
    (ejecuciones unicas) o si el evento no coincide con la programacion actual.
    """
    if kind not in KINDS:
        raise MoveNotAllowed(f"Tipo de programación desconocido: {kind}")
    if kind in (INTERVAL, CUSTOM):
        raise MoveNotAllowed("Las programaciones por intervalo o personalizadas no se pueden mover arrastrando.")
    if not isinstance(old_start, datetime) or not isinstance(new_start, datetime):
        raise MoveNotAllowed("Las fechas del movimiento deben ser datetime.")
    if old_start.tzinfo is not None or new_start.tzinfo is not None:
        raise MoveNotAllowed("No se admiten fechas con zona horaria.")
    try:
        analysis = _analyze(behavior)
    except _Invalid as exc:
        raise MoveNotAllowed(f"La programación no es válida: {exc}") from exc
    if analysis.kind != kind:
        raise MoveNotAllowed("El tipo de programación no coincide; recarga el calendario.")

    result = copy.deepcopy(behavior)
    targs = result["frecuencia"]["args"][analysis.ftype]

    if kind == ONCE:
        if old_start != analysis.run_at:
            raise MoveNotAllowed("La ejecución no coincide con la programación actual; recarga el calendario.")
        if new_start < datetime.now():
            raise MoveNotAllowed("No se puede mover una ejecución a una fecha pasada.")
        targs["run_date"] = new_start.strftime(_RUN_DATE_FORMAT)
    else:
        if old_start.hour != analysis.hour or old_start.minute != analysis.minute:
            raise MoveNotAllowed("La hora del evento no coincide con la programación; recarga el calendario.")
        if kind == MONTHLY:
            if old_start.day != analysis.day:
                raise MoveNotAllowed("El día del evento no coincide con la programación; recarga el calendario.")
            targs["day"] = new_start.day
        elif kind in (WEEKLY, WEEKDAYS):
            days = set(analysis.dows or ())
            if old_start.weekday() not in days:
                raise MoveNotAllowed("El día original no pertenece a la programación.")
            days.discard(old_start.weekday())
            days.add(new_start.weekday())
            targs["day_of_week"] = _format_dows(days)
        targs["hour"] = new_start.hour
        targs["minute"] = new_start.minute

    # Verificacion: el resultado debe seguir siendo cron valido. Un cambio de
    # dias de semana puede pasar de lista a "mon-fri" o al revés (weekly/weekdays).
    try:
        check = _analyze(result)
    except _Invalid as exc:
        raise MoveNotAllowed(f"El resultado no es válido: {exc}") from exc
    allowed = {kind, WEEKLY, WEEKDAYS} if kind in (WEEKLY, WEEKDAYS) else {kind}
    if check.kind not in allowed:
        raise MoveNotAllowed("El resultado cambiaría el tipo de programación.")
    return result


def _hm(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


def _join_days(days: frozenset[int]) -> str:
    names = [_DOW_ES[day] for day in sorted(days)]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " y " + names[-1]


def _describe_analysis(analysis: _Analysis) -> str:
    if analysis.kind == ONCE:
        return f"una vez el {analysis.run_at:%d/%m/%Y %H:%M}"
    if analysis.kind == INTERVAL:
        return f"cada {_interval_label(analysis)}"
    if analysis.kind == CUSTOM:
        return "una programación personalizada"
    time_text = _hm(analysis.hour or 0, analysis.minute or 0)
    if analysis.kind == DAILY:
        return f"todos los días a las {time_text}"
    if analysis.kind == WEEKDAYS:
        return f"de lunes a viernes a las {time_text}"
    if analysis.kind == WEEKLY:
        return f"los {_join_days(analysis.dows or frozenset())} a las {time_text}"
    if analysis.kind == MONTHLY:
        return f"el día {analysis.day} de cada mes a las {time_text}"
    return "una programación personalizada"


def _describe_when(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M")
    try:
        return _describe_analysis(_analyze(value))
    except _Invalid:
        return "programación no válida"


def describe_move(kind: str, before: Any, after: Any, table: str) -> str:
    """Texto de confirmacion en espanol para un movimiento.

    ``before`` y ``after`` pueden ser UpdateBehavior (dict) o datetime.
    """
    name = _table_name(table) or "sin nombre"
    before_text = _describe_when(before)
    after_text = _describe_when(after)
    if kind == ONCE:
        return (f"¿Mover la ejecución única de «{name}» de {before_text} a {after_text}? "
                "Se cambiará la fecha programada.")
    if kind in _SERIES_KINDS:
        return (f"¿Cambiar la programación de «{name}» de {before_text} a {after_text}? "
                "Esto afecta a todas las ejecuciones de la serie.")
    return f"¿Confirmar el cambio en «{name}»?"
