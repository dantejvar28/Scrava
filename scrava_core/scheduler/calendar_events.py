"""Pure calendar logic for scheduler jobs.

Expands stored cron dicts into calendar events for any date range and applies
drag-and-drop moves to a cron dict. No Streamlit, no database and no network
access happen here, so the module can be imported and tested anywhere.

Cron shapes handled (as stored in ``scheduler.db`` ``jobs.cron``):

- once:     ``{year, month, day, hour, minute}``
- daily:    ``{hour, minute}``
- weekdays: ``{day_of_week: "mon-fri", hour, minute}``
- weekly:   ``{day_of_week: "mon,wed", hour, minute}``
- monthly:  ``{day, hour, minute}``
- interval: ``{minute: "*/N"}`` or ``{minute: 0, hour: "*" | "*/N"}``
- custom:   any other shape. It is not expanded and cannot be moved.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from typing import Any

__all__ = [
    "CUSTOM",
    "DAILY",
    "INTERVAL",
    "MONTHLY",
    "ONCE",
    "WEEKDAYS",
    "WEEKDAYS_KIND",
    "WEEKLY",
    "MoveNotAllowed",
    "apply_move",
    "build_events",
    "classify_kind",
    "describe_move",
    "describe_schedule",
    "is_series",
]

ONCE = "once"
DAILY = "daily"
WEEKDAYS_KIND = "weekdays"
WEEKLY = "weekly"
MONTHLY = "monthly"
INTERVAL = "interval"
CUSTOM = "custom"

MOVABLE_KINDS = frozenset({ONCE, DAILY, WEEKDAYS_KIND, WEEKLY, MONTHLY})

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_BUSINESS_DAYS = frozenset({"mon", "tue", "wed", "thu", "fri"})
_DAY_NAMES_ES = {
    "mon": "lunes",
    "tue": "martes",
    "wed": "miércoles",
    "thu": "jueves",
    "fri": "viernes",
    "sat": "sábados",
    "sun": "domingos",
}
_ONE_DAY = timedelta(days=1)


class MoveNotAllowed(ValueError):
    """Raised when a calendar move cannot be applied to a job."""


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _int_field(cron: Mapping[str, Any], key: str, default: int | None = 0) -> int:
    """Return an integer cron field or raise ``ValueError``."""
    value = cron.get(key, default)
    if isinstance(value, bool):
        raise ValueError(f"campo {key} inválido")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise ValueError(f"campo {key} no numérico: {value!r}")


def _parse_weekdays(value: Any) -> frozenset[str] | None:
    """Parse ``"mon,wed"`` or ``"mon-fri"`` into a set of weekday keys."""
    if not isinstance(value, str):
        return None
    days: set[str] = set()
    for token in value.split(","):
        token = token.strip().lower()
        if not token:
            return None
        if "-" in token:
            first, _, last = token.partition("-")
            if first not in WEEKDAYS or last not in WEEKDAYS:
                return None
            start_idx, end_idx = WEEKDAYS.index(first), WEEKDAYS.index(last)
            if start_idx > end_idx:
                return None
            days.update(WEEKDAYS[start_idx:end_idx + 1])
        elif token in WEEKDAYS:
            days.add(token)
        else:
            return None
    return frozenset(days) if days else None


def _interval_step(cron: Mapping[str, Any]) -> tuple[str, int] | None:
    """Return ``("min" | "h", step)`` for interval shapes, otherwise ``None``."""
    minute = cron.get("minute")
    hour = cron.get("hour")

    if isinstance(minute, str) and minute.startswith("*/"):
        try:
            step = int(minute[2:])
        except ValueError:
            return None
        return ("min", step) if step > 0 else None

    if minute in (0, "0") and isinstance(hour, str) and hour.startswith("*"):
        if hour == "*":
            return ("h", 1)
        try:
            step = int(hour[2:])
        except ValueError:
            return None
        return ("h", step) if step > 0 else None

    return None


def _time_is_valid(cron: Mapping[str, Any]) -> bool:
    try:
        hour = _int_field(cron, "hour", 0)
        minute = _int_field(cron, "minute", 0)
    except ValueError:
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59


def classify_kind(cron: Any) -> str:
    """Return the schedule kind of a stored cron dict."""
    if not isinstance(cron, Mapping):
        return CUSTOM

    if _interval_step(cron) is not None:
        return INTERVAL if set(cron) <= {"minute", "hour"} else CUSTOM

    if not _time_is_valid(cron):
        return CUSTOM

    if {"year", "month", "day"} <= set(cron):
        try:
            date(
                _int_field(cron, "year", None),
                _int_field(cron, "month", None),
                _int_field(cron, "day", None),
            )
        except (ValueError, TypeError):
            return CUSTOM
        return ONCE

    if "day_of_week" in cron:
        day_of_week = cron["day_of_week"]
        if day_of_week == "mon-fri":
            return WEEKDAYS_KIND
        if day_of_week == "*":
            return DAILY
        return WEEKLY if _parse_weekdays(day_of_week) is not None else CUSTOM

    if "day" in cron:
        try:
            day = _int_field(cron, "day", None)
        except ValueError:
            return CUSTOM
        return MONTHLY if 1 <= day <= 31 else CUSTOM

    if "year" in cron or "month" in cron:
        return CUSTOM

    return DAILY


def is_series(kind: str) -> bool:
    """Return True for recurring kinds (everything except ``once``)."""
    return kind != ONCE


# ---------------------------------------------------------------------------
# Expansion
# ---------------------------------------------------------------------------


def _matching_days(kind: str, cron: Mapping[str, Any], first: date, last: date) -> list[date]:
    """Return the dates in ``[first, last]`` on which the job fires."""
    if kind == ONCE:
        once_date = date(
            _int_field(cron, "year", None),
            _int_field(cron, "month", None),
            _int_field(cron, "day", None),
        )
        return [once_date] if first <= once_date <= last else []

    if kind == INTERVAL:
        days = []
        current = first
        while current <= last:
            days.append(current)
            current += _ONE_DAY
        return days

    weekday_set: frozenset[str] | None = None
    day_of_month: int | None = None
    if kind == WEEKLY:
        weekday_set = _parse_weekdays(cron.get("day_of_week"))
    elif kind == WEEKDAYS_KIND:
        weekday_set = _BUSINESS_DAYS
    elif kind == MONTHLY:
        day_of_month = _int_field(cron, "day", None)

    days = []
    current = first
    while current <= last:
        if weekday_set is not None:
            matches = WEEKDAYS[current.weekday()] in weekday_set
        elif day_of_month is not None:
            matches = current.day == day_of_month
        else:  # daily
            matches = True
        if matches:
            days.append(current)
        current += _ONE_DAY
    return days


def _interval_title(step_kind: str, step: int) -> str:
    return f"cada {step} min" if step_kind == "min" else f"cada {step} h"


def build_events(
    jobs: list[tuple[str, str, str]],
    start: datetime,
    end: datetime,
    label_for: Callable[[str], str],
) -> list[dict]:
    """Expand scheduler jobs into calendar events for ``[start, end]``.

    ``start`` and ``end`` are compared by calendar day and both ends are
    inclusive: an ``end`` at 00:00 still includes its whole day.

    ``jobs`` holds ``(job_id, script, cron_json)`` tuples. Jobs whose cron
    cannot be parsed or classified are skipped. Interval jobs produce one
    all-day banner per day. Other jobs produce one timed event per occurrence.
    """
    first, last = start.date(), end.date()
    if last < first:
        return []

    events: list[dict] = []

    for job_id, script, cron_json in jobs:
        try:
            cron = json.loads(cron_json)
        except (TypeError, ValueError):
            continue

        kind = classify_kind(cron)
        if kind == CUSTOM:
            continue

        label = label_for(script)
        every = None
        if kind == INTERVAL:
            step_kind, step = _interval_step(cron)  # type: ignore[misc]
            every = _interval_title(step_kind, step)
        extended = {
            "series_id": job_id,
            "kind": kind,
            "group": label,
            "source": "scheduler",
            "frequency": describe_schedule(kind, cron),
            "every": every,
        }

        if kind == INTERVAL:
            title = f"{label} ({every})"
            for day in _matching_days(kind, cron, first, last):
                events.append({
                    "id": f"{job_id}_{day.isoformat()}",
                    "title": title,
                    "start": f"{day.isoformat()}T00:00:00",
                    "allDay": True,
                    "editable": False,
                    "extendedProps": dict(extended),
                })
            continue

        hour = _int_field(cron, "hour", 0)
        minute = _int_field(cron, "minute", 0)
        for day in _matching_days(kind, cron, first, last):
            occurrence = datetime(day.year, day.month, day.day, hour, minute)
            iso = occurrence.strftime("%Y-%m-%dT%H:%M:%S")
            events.append({
                "id": f"{job_id}_{iso}",
                "title": label,
                "start": iso,
                "allDay": False,
                "editable": True,
                "extendedProps": dict(extended),
            })

    events.sort(key=lambda event: (event["start"], event["id"]))
    return events


# ---------------------------------------------------------------------------
# Moves
# ---------------------------------------------------------------------------


def apply_move(
    cron: Mapping[str, Any],
    kind: str,
    old_start: datetime,
    new_start: datetime,
    *,
    now: datetime | None = None,
) -> dict:
    """Return the cron dict that results from dragging an occurrence.

    - once: the new year, month, day, hour and minute. Rejected if
      ``new_start`` is before ``now`` (default ``datetime.now()``).
    - daily: only hour and minute change; the day is ignored.
    - monthly: the day is clamped to 1..28, then hour and minute change.
    - weekly / weekdays: the old weekday is replaced by the new one in the
      set (merged if already present), then hour and minute change. Weekdays
      expand to an explicit list first.
    - interval, custom and unknown kinds: rejected.

    Raises :class:`MoveNotAllowed` for any rejected move.
    """
    if kind not in MOVABLE_KINDS:
        raise MoveNotAllowed(f"Las programaciones de tipo '{kind}' no se pueden mover.")
    if not isinstance(cron, Mapping):
        raise MoveNotAllowed("La programación no es válida.")

    new_cron: dict[str, Any] = dict(cron)
    hour, minute = new_start.hour, new_start.minute

    if kind == ONCE:
        reference = now if now is not None else datetime.now()
        if new_start < reference:
            raise MoveNotAllowed("La nueva fecha ya pasó.")
        new_cron.update(
            year=new_start.year,
            month=new_start.month,
            day=new_start.day,
            hour=hour,
            minute=minute,
        )
        return new_cron

    if kind == DAILY:
        new_cron.update(hour=hour, minute=minute)
        return new_cron

    if kind == MONTHLY:
        new_cron.update(day=min(max(new_start.day, 1), 28), hour=hour, minute=minute)
        return new_cron

    # WEEKLY or WEEKDAYS
    if kind == WEEKDAYS_KIND:
        current = set(_BUSINESS_DAYS)
    else:
        parsed = _parse_weekdays(cron.get("day_of_week"))
        if parsed is None:
            raise MoveNotAllowed("Los días de la semana de la programación no son válidos.")
        current = set(parsed)

    old_day = WEEKDAYS[old_start.weekday()]
    new_day = WEEKDAYS[new_start.weekday()]
    if old_day not in current:
        raise MoveNotAllowed("El día original no pertenece a la programación.")

    days = (current - {old_day}) | {new_day}
    new_cron["day_of_week"] = ",".join(day for day in WEEKDAYS if day in days)
    new_cron.update(hour=hour, minute=minute)
    return new_cron


def _hhmm(cron: Mapping[str, Any]) -> str:
    return f"{_int_field(cron, 'hour', 0):02d}:{_int_field(cron, 'minute', 0):02d}"


def _days_text(cron: Mapping[str, Any]) -> str:
    """Spanish phrase for the days a cron dict fires on."""
    if "day_of_week" not in cron:
        if "day" in cron:
            return f"el día {_int_field(cron, 'day', None)} de cada mes"
        return "todos los días"

    day_of_week = cron["day_of_week"]
    if day_of_week == "mon-fri":
        return "todos los días laborables"
    if day_of_week == "*":
        return "todos los días"

    parsed = _parse_weekdays(day_of_week) or frozenset()
    if parsed == _BUSINESS_DAYS:
        return "todos los días laborables"
    names = [_DAY_NAMES_ES[day] for day in WEEKDAYS if day in parsed]
    if not names:
        return "todos los días"
    if len(names) == 1:
        joined = names[0]
    else:
        joined = ", ".join(names[:-1]) + " y " + names[-1]
    return f"todos los {joined}"


def _date_text(cron: Mapping[str, Any]) -> str:
    return (
        f"{_int_field(cron, 'day', None):02d}/"
        f"{_int_field(cron, 'month', None):02d}/"
        f"{_int_field(cron, 'year', None)}"
    )


def _once_text(cron: Mapping[str, Any]) -> str:
    return f"{_date_text(cron)} {_hhmm(cron)}"


def describe_schedule(kind: str, cron: Mapping[str, Any]) -> str:
    """Spanish phrase describing when a job runs, for popovers and agenda rows.

    Examples: "todos los lunes y miércoles a las 09:00", "una vez, el
    09/12/2026 a las 14:00", "todos los días, cada 30 min". Returns "" for
    kinds the calendar does not expand (custom).
    """
    if kind == ONCE:
        return f"una vez, el {_date_text(cron)} a las {_hhmm(cron)}"
    if kind == INTERVAL:
        step = _interval_step(cron)
        if step is None:
            return ""
        return f"todos los días, {_interval_title(*step)}"
    if kind in (DAILY, WEEKDAYS_KIND, WEEKLY, MONTHLY):
        return f"{_days_text(cron)} a las {_hhmm(cron)}"
    return ""


def describe_move(
    kind: str,
    cron_before: Mapping[str, Any],
    cron_after: Mapping[str, Any],
    label: str,
) -> str:
    """Return a Spanish sentence describing a move, for confirmation prompts."""
    if kind == ONCE:
        return (
            f"{label}: pasará del {_once_text(cron_before)} "
            f"al {_once_text(cron_after)}."
        )

    verb = "pasará" if kind == MONTHLY else "pasarán"
    days_before = _days_text(cron_before)
    days_after = _days_text(cron_after)

    if days_before == days_after:
        return f"{label}: {days_before} {verb} de {_hhmm(cron_before)} a {_hhmm(cron_after)}."

    return (
        f"{label}: {days_before} a las {_hhmm(cron_before)} {verb} a "
        f"{days_after} a las {_hhmm(cron_after)}."
    )
