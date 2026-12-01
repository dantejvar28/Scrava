"""Tests de la logica pura del calendario de programaciones ScravaLink."""

from __future__ import annotations

import ast
import copy
import json
from datetime import datetime
from pathlib import Path

import pytest

from scrava_core.integrations.netsuite import schedule_calendar as sc
from scrava_core.integrations.netsuite.schedule_calendar import MoveNotAllowed

MODULE_PATH = Path(sc.__file__)

# Dic 1 2026 es martes. Ventana de una semana: Dic 1 (incl.) a Dic 8 (excl.).
START = datetime(2026, 12, 1)
END = datetime(2026, 12, 8)


def _behavior(ftype: str, targs: dict, **extra) -> dict:
    base = {
        "columna_periodo": "TRANDATE",
        "fecha_base": {"mode": "absolute", "value": "2026-01-01"},
        "fecha_tope": None,
        "frecuencia": {"type": ftype, "args": {ftype: targs}},
        "cleanup_unmatched": {"enabled": False},
    }
    base.update(extra)
    return base


def _cron(targs: dict) -> dict:
    return _behavior("cron", targs)


def _row(table: str, behavior) -> dict:
    return {"TableName": table, "UpdateBehavior": behavior}


def _events(targs_or_behavior, start=START, end=END, table="Tabla"):
    behavior = targs_or_behavior
    return sc.build_events([_row(table, behavior)], start, end)


def _starts(events: list[dict]) -> list[str]:
    return [event["start"] for event in events]


# ---------------------------------------------------------------------------
# build_events: trigger shapes
# ---------------------------------------------------------------------------

def test_daily_cron_expands_each_day_at_fixed_time():
    events = _events(_cron({"hour": 2, "minute": 30}))

    assert len(events) == 7
    assert _starts(events) == [f"2026-12-{d:02d}T02:30:00" for d in range(1, 8)]
    first = events[0]
    assert first["title"] == "Tabla"
    assert first["allDay"] is False
    assert first["editable"] is True
    assert {k: v for k, v in first["extendedProps"].items() if k not in ("frequency", "frequency_json")} == {
        "series_id": "Tabla",
        "kind": "daily",
        "group": "Tabla",
        "source": "scravalink",
    }
    assert first["extendedProps"]["frequency"] == "todos los días a las 02:30"


def test_weekdays_cron_skips_weekend():
    events = _events(_cron({"day_of_week": "mon-fri", "hour": 8, "minute": 0}))

    # Dic 1-4 (Mar-Vie) y Dic 7 (Lun); sabado 5 y domingo 6 excluidos.
    assert _starts(events) == [
        "2026-12-01T08:00:00",
        "2026-12-02T08:00:00",
        "2026-12-03T08:00:00",
        "2026-12-04T08:00:00",
        "2026-12-07T08:00:00",
    ]
    assert all(e["extendedProps"]["kind"] == "weekdays" for e in events)


def test_weekly_list_of_weekdays_over_two_weeks():
    events = _events(
        _cron({"day_of_week": "mon,wed", "hour": 9, "minute": 15}),
        end=datetime(2026, 12, 15),
    )

    assert _starts(events) == [
        "2026-12-02T09:15:00",
        "2026-12-07T09:15:00",
        "2026-12-09T09:15:00",
        "2026-12-14T09:15:00",
    ]
    assert all(e["extendedProps"]["kind"] == "weekly" for e in events)


def test_single_weekday_name_is_weekly():
    events = _events(_cron({"day_of_week": "sun", "hour": 1, "minute": 0}))

    assert _starts(events) == ["2026-12-06T01:00:00"]
    assert events[0]["extendedProps"]["kind"] == "weekly"


def test_monthly_day_of_month():
    events = _events(
        _cron({"day": 15, "hour": 6, "minute": 0}),
        end=datetime(2027, 2, 1),
    )

    assert _starts(events) == ["2026-12-15T06:00:00", "2027-01-15T06:00:00"]
    assert all(e["extendedProps"]["kind"] == "monthly" for e in events)


def test_custom_month_list_is_custom_kind():
    events = _events(
        _cron({"month": "1,6,12", "day": 1, "hour": 3, "minute": 0}),
        end=datetime(2027, 2, 1),
    )

    assert _starts(events) == ["2026-12-01T03:00:00", "2027-01-01T03:00:00"]
    assert all(e["extendedProps"]["kind"] == "custom" for e in events)


def test_custom_hour_step_expands_every_six_hours():
    events = _events(
        _cron({"hour": "*/6", "minute": 0}),
        end=datetime(2026, 12, 2),
    )

    assert _starts(events) == [
        "2026-12-01T00:00:00",
        "2026-12-01T06:00:00",
        "2026-12-01T12:00:00",
        "2026-12-01T18:00:00",
    ]
    assert all(e["extendedProps"]["kind"] == "custom" for e in events)


def test_cron_day_only_defaults_to_midnight_monthly():
    events = _events(_cron({"day": 15}), end=datetime(2027, 1, 1))

    assert _starts(events) == ["2026-12-15T00:00:00"]
    assert events[0]["extendedProps"]["kind"] == "monthly"


def test_cron_minute_only_runs_every_hour_at_that_minute():
    events = _events(_cron({"minute": 30}), end=datetime(2026, 12, 2))

    assert len(events) == 24
    assert events[0]["start"] == "2026-12-01T00:30:00"
    assert events[-1]["start"] == "2026-12-01T23:30:00"
    assert all(e["extendedProps"]["kind"] == "custom" for e in events)


def test_interval_minutes_becomes_allday_banner_per_day():
    events = _events(_behavior("interval", {"minutes": 30}), end=datetime(2026, 12, 4))

    assert len(events) == 3
    assert _starts(events) == [
        "2026-12-01T00:00:00",
        "2026-12-02T00:00:00",
        "2026-12-03T00:00:00",
    ]
    for event in events:
        assert event["allDay"] is True
        assert event["editable"] is False
        assert event["title"] == "Tabla (cada 30 min)"
        assert event["extendedProps"]["kind"] == "interval"
        assert event["extendedProps"]["series_id"] == "Tabla"


def test_interval_hours_banner_title():
    events = _events(_behavior("interval", {"hours": 6}))

    assert len(events) == 7
    assert all(e["title"] == "Tabla (cada 6 h)" for e in events)
    assert all(e["allDay"] and not e["editable"] for e in events)


def test_interval_days_every_n_days_from_window_start():
    events = _events(_behavior("interval", {"days": 3}), end=datetime(2026, 12, 10))

    # Ancla = inicio de ventana (Dic 1): Dic 1, 4 y 7.
    assert _starts(events) == [
        "2026-12-01T00:00:00",
        "2026-12-04T00:00:00",
        "2026-12-07T00:00:00",
    ]
    assert all(e["title"] == "Tabla (cada 3 días)" for e in events)
    assert all(e["allDay"] and not e["editable"] for e in events)


def test_datetime_single_run_inside_window():
    events = _events(_behavior("datetime", {"run_date": "2026-12-03 14:30:00"}))

    assert len(events) == 1
    event = events[0]
    assert event["start"] == "2026-12-03T14:30:00"
    assert event["allDay"] is False
    assert event["editable"] is True
    assert event["extendedProps"]["kind"] == "once"


def test_datetime_outside_window_is_omitted():
    assert _events(_behavior("datetime", {"run_date": "2027-01-01 00:00:00"})) == []
    assert _events(_behavior("datetime", {"run_date": "2020-01-01 00:00:00"})) == []


def test_window_end_is_exclusive():
    events = _events(_cron({"hour": 0, "minute": 0}), end=datetime(2026, 12, 3))
    assert _starts(events) == ["2026-12-01T00:00:00", "2026-12-02T00:00:00"]


def test_empty_or_inverted_window_returns_nothing():
    rows = [_row("Tabla", _cron({"hour": 2, "minute": 30}))]
    assert sc.build_events(rows, START, START) == []
    assert sc.build_events(rows, END, START) == []


def test_accepts_json_string_and_dict_behaviors():
    behavior = _cron({"hour": 2, "minute": 30})
    from_dict = sc.build_events([_row("A", behavior)], START, END)
    from_str = sc.build_events([_row("A", json.dumps(behavior))], START, END)

    assert len(from_dict) == 7
    assert [e["start"] for e in from_dict] == [e["start"] for e in from_str]


def test_ids_are_unique_per_occurrence_and_row():
    rows = [
        _row("A", _cron({"hour": 2, "minute": 30})),
        _row("A", _cron({"hour": 2, "minute": 30})),
    ]
    events = sc.build_events(rows, START, END)

    assert len(events) == 14
    assert len({e["id"] for e in events}) == 14


def test_occurrence_cap_is_enforced():
    events = _events(_cron({"hour": "*", "minute": "*"}), end=datetime(2027, 1, 1))

    assert len(events) == sc.MAX_OCCURRENCES
    assert len({e["id"] for e in events}) == sc.MAX_OCCURRENCES


# ---------------------------------------------------------------------------
# build_events: malformed and null-like input never raises
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "null",
        "None",
        "NaN",
        "{}",
        "[]",
        "not json",
        "{broken",
        "[1, 2, 3]",
        "42",
        42,
        12.5,
        float("nan"),
        b"\xff\xfe",
        ["cron"],
        {},
        {"frecuencia": None},
        {"frecuencia": "cron"},
        {"frecuencia": {"type": "cron"}},
        {"frecuencia": {"type": "cron", "args": {}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"hour": 25, "minute": 0}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"hour": 2, "minute": 60}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"day_of_week": "xyz", "hour": 1}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"hour": 1, "second": 0}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"hour": "5-1", "minute": 0}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"hour": "*/0", "minute": 0}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"day": "last", "hour": 1}}}},
        {"frecuencia": {"type": "cron", "args": {"cron": {"hour": True, "minute": 0}}}},
        {"frecuencia": {"type": "weekly", "args": {"weekly": {"hour": 1}}}},
        {"frecuencia": {"type": None, "args": {}}},
        {"frecuencia": {"type": "interval", "args": {"interval": {"minutes": 0}}}},
        {"frecuencia": {"type": "interval", "args": {"interval": {"minutes": -5}}}},
        {"frecuencia": {"type": "interval", "args": {"interval": {"seconds": 10}}}},
        {"frecuencia": {"type": "interval", "args": {"interval": {}}}},
        {"frecuencia": {"type": "datetime", "args": {"datetime": {}}}},
        {"frecuencia": {"type": "datetime", "args": {"datetime": {"run_date": "ayer"}}}},
        {"frecuencia": {"type": "datetime", "args": {"datetime": {"run_date": None}}}},
    ],
)
def test_malformed_behaviors_are_skipped(raw):
    assert sc.build_events([_row("Tabla", raw)], START, END) == []


def test_malformed_rows_are_skipped_and_valid_rows_kept():
    rows = [
        None,
        "not a row",
        {"TableName": None, "UpdateBehavior": _cron({"hour": 2, "minute": 30})},
        {"TableName": "   ", "UpdateBehavior": _cron({"hour": 2, "minute": 30})},
        {"UpdateBehavior": _cron({"hour": 2, "minute": 30})},
        _row("Rota", "{broken"),
        _row("Nula", None),
        _row("Valida", _cron({"hour": 2, "minute": 30})),
    ]
    events = sc.build_events(rows, START, END)

    assert len(events) == 7
    assert {e["title"] for e in events} == {"Valida"}


def test_non_list_rows_return_empty():
    assert sc.build_events(None, START, END) == []
    assert sc.build_events("abc", START, END) == []


def test_bad_window_types_return_empty():
    rows = [_row("Tabla", _cron({"hour": 2, "minute": 30}))]
    assert sc.build_events(rows, "2026-12-01", "2026-12-08") == []


def test_date_objects_are_accepted_as_window():
    from datetime import date

    rows = [_row("Tabla", _cron({"hour": 2, "minute": 30}))]
    events = sc.build_events(rows, date(2026, 12, 1), date(2026, 12, 8))
    assert len(events) == 7


# ---------------------------------------------------------------------------
# apply_move
# ---------------------------------------------------------------------------

FULL_KEYS_BEHAVIOR = {
    "columna_periodo": "TR.TRANDATE",
    "fecha_base": {"mode": "relative", "amount": 1, "unit": "months", "direction": "ago"},
    "fecha_tope": {"mode": "absolute", "value": "2026-04-30"},
    "cleanup_unmatched": {"enabled": True, "date_column": "TRANDATE", "days_back": 30},
}


def _with_frequency(ftype: str, targs: dict) -> dict:
    behavior = copy.deepcopy(FULL_KEYS_BEHAVIOR)
    behavior["frecuencia"] = {"type": ftype, "args": {ftype: targs}}
    return behavior


def _assert_non_frequency_preserved(before: dict, after: dict) -> None:
    for key in before:
        if key == "frecuencia":
            continue
        assert after[key] == before[key], key
    assert set(after) == set(before)


def test_once_move_changes_run_date_and_preserves_other_keys():
    behavior = _with_frequency("datetime", {"run_date": "2030-01-10 09:00:00"})
    original = copy.deepcopy(behavior)

    result = sc.apply_move(behavior, "once", datetime(2030, 1, 10, 9, 0), datetime(2030, 1, 11, 10, 30))

    assert result["frecuencia"] == {"type": "datetime", "args": {"datetime": {"run_date": "2030-01-11 10:30:00"}}}
    _assert_non_frequency_preserved(original, result)
    assert behavior == original  # la entrada no se muta


def test_once_move_rejects_past_date():
    behavior = _with_frequency("datetime", {"run_date": "2020-01-10 09:00:00"})
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, "once", datetime(2020, 1, 10, 9, 0), datetime(2020, 1, 9, 9, 0))


def test_once_move_rejects_stale_original_time():
    behavior = _with_frequency("datetime", {"run_date": "2030-01-10 09:00:00"})
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, "once", datetime(2030, 1, 10, 8, 0), datetime(2030, 1, 11, 10, 0))


def test_daily_move_changes_only_hour_and_minute():
    behavior = _with_frequency("cron", {"hour": 2, "minute": 30})
    original = copy.deepcopy(behavior)

    result = sc.apply_move(behavior, "daily", datetime(2026, 12, 3, 2, 30), datetime(2026, 12, 5, 4, 15))

    assert result["frecuencia"]["args"]["cron"] == {"hour": 4, "minute": 15}
    _assert_non_frequency_preserved(original, result)
    assert behavior == original


def test_daily_move_result_is_valid_for_next_occurrence():
    behavior = _cron({"hour": 2, "minute": 30})
    result = sc.apply_move(behavior, "daily", datetime(2026, 12, 3, 2, 30), datetime(2026, 12, 3, 17, 45))
    events = sc.build_events([_row("Tabla", result)], START, END)
    assert all(e["start"].endswith("17:45:00") for e in events)


def test_monthly_move_changes_day_and_time():
    behavior = _with_frequency("cron", {"day": 15, "hour": 2, "minute": 30})
    original = copy.deepcopy(behavior)

    result = sc.apply_move(behavior, "monthly", datetime(2026, 12, 15, 2, 30), datetime(2026, 12, 20, 3, 0))

    assert result["frecuencia"]["args"]["cron"] == {"day": 20, "hour": 3, "minute": 0}
    _assert_non_frequency_preserved(original, result)


def test_monthly_move_rejects_stale_day():
    behavior = _cron({"day": 15, "hour": 2, "minute": 30})
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, "monthly", datetime(2026, 12, 14, 2, 30), datetime(2026, 12, 20, 3, 0))


def test_weekly_move_replaces_weekday_in_set():
    behavior = _with_frequency("cron", {"day_of_week": "mon,wed", "hour": 9, "minute": 15})
    original = copy.deepcopy(behavior)

    # Lunes Dic 7 -> Viernes Dic 11
    result = sc.apply_move(behavior, "weekly", datetime(2026, 12, 7, 9, 15), datetime(2026, 12, 11, 10, 0))

    assert result["frecuencia"]["args"]["cron"] == {"day_of_week": "wed,fri", "hour": 10, "minute": 0}
    _assert_non_frequency_preserved(original, result)


def test_weekly_single_day_move():
    behavior = _cron({"day_of_week": "sun", "hour": 1, "minute": 0})
    result = sc.apply_move(behavior, "weekly", datetime(2026, 12, 6, 1, 0), datetime(2026, 12, 9, 1, 0))
    assert result["frecuencia"]["args"]["cron"]["day_of_week"] == "wed"


def test_weekly_move_rejects_weekday_not_in_series():
    behavior = _cron({"day_of_week": "mon,wed", "hour": 9, "minute": 15})
    # Martes Dic 8 no pertenece a la serie.
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, "weekly", datetime(2026, 12, 8, 9, 15), datetime(2026, 12, 9, 9, 15))


def test_weekdays_move_expands_list_then_replaces_weekday():
    behavior = _with_frequency("cron", {"day_of_week": "mon-fri", "hour": 8, "minute": 0})
    original = copy.deepcopy(behavior)

    # Lunes Dic 7 -> Miercoles Dic 9: mon-fri - mon + wed = tue,wed,thu,fri
    result = sc.apply_move(behavior, "weekdays", datetime(2026, 12, 7, 8, 0), datetime(2026, 12, 9, 8, 0))

    assert result["frecuencia"]["args"]["cron"]["day_of_week"] == "tue,wed,thu,fri"
    _assert_non_frequency_preserved(original, result)


def test_weekdays_move_to_weekend_is_allowed():
    behavior = _cron({"day_of_week": "mon-fri", "hour": 8, "minute": 0})
    # Lunes Dic 7 -> Sabado Dic 12
    result = sc.apply_move(behavior, "weekdays", datetime(2026, 12, 7, 8, 0), datetime(2026, 12, 12, 8, 0))
    assert result["frecuencia"]["args"]["cron"]["day_of_week"] == "tue,wed,thu,fri,sat"


@pytest.mark.parametrize(
    "ftype, targs",
    [
        ("interval", {"minutes": 30}),
        ("interval", {"days": 2}),
        ("cron", {"month": "1,6,12", "day": 1, "hour": 3, "minute": 0}),
        ("cron", {"hour": "*/6", "minute": 0}),
    ],
)
def test_interval_and_custom_moves_are_rejected(ftype, targs):
    behavior = _behavior(ftype, targs)
    kind = "interval" if ftype == "interval" else "custom"
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, kind, datetime(2026, 12, 2, 3, 0), datetime(2026, 12, 3, 3, 0))


def test_kind_mismatch_is_rejected():
    behavior = _cron({"hour": 2, "minute": 30})
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, "weekdays", datetime(2026, 12, 3, 2, 30), datetime(2026, 12, 4, 3, 0))


@pytest.mark.parametrize("kind", ["foo", "", None])
def test_unknown_kind_is_rejected(kind):
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(_cron({"hour": 2, "minute": 30}), kind, datetime(2026, 12, 3, 2, 30), datetime(2026, 12, 4, 3, 0))


@pytest.mark.parametrize("behavior", [None, "{}", "not json", {"frecuencia": None}, []])
def test_invalid_behavior_is_rejected(behavior):
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, "daily", datetime(2026, 12, 3, 2, 30), datetime(2026, 12, 4, 3, 0))


def test_timezone_aware_dates_are_rejected():
    from datetime import timezone

    behavior = _cron({"hour": 2, "minute": 30})
    aware = datetime(2026, 12, 5, 4, 15, tzinfo=timezone.utc)
    with pytest.raises(MoveNotAllowed):
        sc.apply_move(behavior, "daily", datetime(2026, 12, 3, 2, 30), aware)


def test_moved_behaviors_pass_updater_validation():
    updater = pytest.importorskip("scrava_core.integrations.netsuite.updater")

    cases = [
        (_with_frequency("datetime", {"run_date": "2030-01-10 09:00:00"}), "once",
         datetime(2030, 1, 10, 9, 0), datetime(2030, 1, 11, 10, 30)),
        (_with_frequency("cron", {"hour": 2, "minute": 30}), "daily",
         datetime(2026, 12, 3, 2, 30), datetime(2026, 12, 5, 4, 15)),
        (_with_frequency("cron", {"day": 15, "hour": 2, "minute": 30}), "monthly",
         datetime(2026, 12, 15, 2, 30), datetime(2026, 12, 20, 3, 0)),
        (_with_frequency("cron", {"day_of_week": "mon,wed", "hour": 9, "minute": 15}), "weekly",
         datetime(2026, 12, 7, 9, 15), datetime(2026, 12, 11, 10, 0)),
        (_with_frequency("cron", {"day_of_week": "mon-fri", "hour": 8, "minute": 0}), "weekdays",
         datetime(2026, 12, 7, 8, 0), datetime(2026, 12, 9, 8, 0)),
    ]
    for behavior, kind, old_start, new_start in cases:
        result = sc.apply_move(behavior, kind, old_start, new_start)
        validated = updater.validate_job_config(result)
        assert validated["frecuencia"] == result["frecuencia"]


def test_builder_outputs_pass_updater_validation():
    updater = pytest.importorskip("scrava_core.integrations.netsuite.updater")

    samples = [
        _with_frequency("cron", {"hour": 2, "minute": 30}),
        _with_frequency("cron", {"month": "1,6,12", "day": 1, "hour": 3, "minute": 0}),
        _with_frequency("cron", {"hour": "*/6", "minute": 0}),
        _with_frequency("interval", {"minutes": 30}),
        _with_frequency("interval", {"days": 2}),
        _with_frequency("datetime", {"run_date": "2030-01-10 09:00:00"}),
    ]
    for behavior in samples:
        updater.validate_job_config(behavior)
        assert sc.build_events([_row("Tabla", behavior)], START, END) is not None


# ---------------------------------------------------------------------------
# describe_move / is_series
# ---------------------------------------------------------------------------

def test_describe_move_once_mentions_table_and_dates():
    text = sc.describe_move(
        "once",
        datetime(2026, 12, 3, 14, 30),
        datetime(2026, 12, 5, 9, 0),
        "Ventas",
    )
    assert "«Ventas»" in text
    assert "03/12/2026 14:30" in text
    assert "05/12/2026 09:00" in text
    assert "todas las ejecuciones" not in text


def test_describe_move_series_warns_about_all_occurrences():
    before = _cron({"hour": 2, "minute": 30})
    after = _cron({"hour": 4, "minute": 15})
    text = sc.describe_move("daily", before, after, "Ventas")

    assert "«Ventas»" in text
    assert "todos los días a las 02:30" in text
    assert "todos los días a las 04:15" in text
    assert "todas las ejecuciones de la serie" in text


def test_describe_move_weekly_uses_spanish_weekday_names():
    before = _cron({"day_of_week": "mon,wed", "hour": 9, "minute": 15})
    after = _cron({"day_of_week": "wed,fri", "hour": 10, "minute": 0})
    text = sc.describe_move("weekly", before, after, "Ventas")

    assert "lunes y miércoles" in text
    assert "miércoles y viernes" in text


def test_describe_move_handles_invalid_input_without_raising():
    text = sc.describe_move("daily", None, {"frecuencia": None}, "Ventas")
    assert "programación no válida" in text


def test_is_series():
    assert sc.is_series("daily")
    assert sc.is_series("weekdays")
    assert sc.is_series("weekly")
    assert sc.is_series("monthly")
    assert sc.is_series("interval")
    assert sc.is_series("custom")
    assert not sc.is_series("once")


def test_module_has_no_ui_or_database_imports():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    forbidden = ("streamlit", "pyodbc", "mirror", "updater", "pandas")
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    for name in imported:
        assert not any(bad in name for bad in forbidden), name


# ---------------------------------------------------------------------------
# build_events: metadata para el popover (frequency, every, frequency_json)
# ---------------------------------------------------------------------------

def test_weekly_event_carries_natural_frequency_text():
    events = _events(_cron({"day_of_week": "mon,wed", "hour": 9, "minute": 0}), end=datetime(2026, 12, 8))

    assert events
    assert all(e["extendedProps"]["frequency"] == "todos los lunes y miércoles a las 09:00" for e in events)
    assert all("every" not in e["extendedProps"] for e in events)


def test_daily_and_monthly_frequency_text():
    daily = _events(_cron({"hour": 2, "minute": 30}), end=datetime(2026, 12, 3))
    monthly = _events(_cron({"day": 5, "hour": 8, "minute": 0}), end=datetime(2027, 1, 10))

    assert daily[0]["extendedProps"]["frequency"] == "todos los días a las 02:30"
    assert monthly[0]["extendedProps"]["frequency"] == "el día 5 de cada mes a las 08:00"


def test_interval_event_carries_every_chip_text():
    events = _events(_behavior("interval", {"minutes": 30}), end=datetime(2026, 12, 3))

    assert events
    assert all(e["extendedProps"]["every"] == "cada 30 min" for e in events)
    assert all(e["extendedProps"]["frequency"] == "cada 30 min" for e in events)


def test_frequency_json_is_the_stored_frecuencia_block():
    behavior = _cron({"day_of_week": "mon", "hour": 9, "minute": 0})
    events = _events(behavior, end=datetime(2026, 12, 8))

    raw = events[0]["extendedProps"]["frequency_json"]
    assert json.loads(raw) == behavior["frecuencia"]


def test_once_event_frequency_is_one_time_run_text():
    events = _events(_behavior("datetime", {"run_date": "2026-12-03 14:30:00"}))

    assert len(events) == 1
    assert events[0]["extendedProps"]["frequency"] == "una vez el 03/12/2026 14:30"
    assert "every" not in events[0]["extendedProps"]
