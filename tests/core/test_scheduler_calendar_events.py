"""Tests for scheduler calendar expansion, moves and job reloads (no Streamlit)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from scrava_core.scheduler import calendar_events as ce
from scrava_core.scheduler.calendar_events import (
    MoveNotAllowed,
    apply_move,
    build_events,
    classify_kind,
    describe_move,
    is_series,
)
from scrava_core.scheduler.service import (
    clear_job_signature_cache,
    init_db,
    load_jobs_from_db,
    update_job,
)

# Monday 7 Dec 2026 .. Sunday 13 Dec 2026
WEEK_START = datetime(2026, 12, 7)
WEEK_END = datetime(2026, 12, 13)  # inclusive end-of-day
DEC_START = datetime(2026, 12, 1)
DEC_END = datetime(2026, 12, 31)
NOV_START = datetime(2026, 11, 1)
NOV_END = datetime(2026, 11, 30)


def label(script: str) -> str:
    return f"LBL {script}"


def _job(job_id: str, cron: dict | str, script: str = "op_a") -> tuple[str, str, str]:
    cron_json = cron if isinstance(cron, str) else json.dumps(cron)
    return (job_id, script, cron_json)


def _count_weekdays(first: date, last: date, days: set[int]) -> int:
    total = 0
    current = first
    while current <= last:
        if current.weekday() in days:
            total += 1
        current += timedelta(days=1)
    return total


@pytest.fixture(autouse=True)
def _reset_signature_cache():
    clear_job_signature_cache()
    yield
    clear_job_signature_cache()


# ---------------------------------------------------------------------------
# classify_kind
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cron", "kind"),
    [
        ({"year": 2026, "month": 12, "day": 9, "hour": 14, "minute": 0}, "once"),
        ({"hour": 9, "minute": 30}, "daily"),
        ({"day_of_week": "mon-fri", "hour": 8, "minute": 0}, "weekdays"),
        ({"day_of_week": "mon,wed", "hour": 8, "minute": 0}, "weekly"),
        ({"day": 10, "hour": 6, "minute": 0}, "monthly"),
        ({"minute": "*/5"}, "interval"),
        ({"minute": 0, "hour": "*"}, "interval"),
        ({"minute": 0, "hour": "*/3"}, "interval"),
        ({"hour": "bad", "minute": 0}, "custom"),
        ({"day_of_week": "funday", "hour": 1, "minute": 0}, "custom"),
        ({"hour": 25, "minute": 0}, "custom"),
        ("not a dict", "custom"),
    ],
)
def test_classify_kind_covers_every_shape(cron, kind):
    assert classify_kind(cron) == kind


def test_is_series_is_false_only_for_once():
    assert is_series("once") is False
    for kind in ("daily", "weekdays", "weekly", "monthly", "interval", "custom"):
        assert is_series(kind) is True


# ---------------------------------------------------------------------------
# build_events: expansion
# ---------------------------------------------------------------------------


def test_daily_week_has_seven_timed_events():
    events = build_events([_job("j1", {"hour": 9, "minute": 30})], WEEK_START, WEEK_END, label)
    assert len(events) == 7
    assert events[0]["start"] == "2026-12-07T09:30:00"
    assert events[-1]["start"] == "2026-12-13T09:30:00"
    assert all(e["allDay"] is False and e["editable"] is True for e in events)


def test_weekdays_week_has_five_events_mon_to_fri():
    events = build_events(
        [_job("j1", {"day_of_week": "mon-fri", "hour": 8, "minute": 0})],
        WEEK_START, WEEK_END, label,
    )
    assert [e["start"][:10] for e in events] == [
        "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11",
    ]


def test_weekly_week_matches_only_listed_days():
    events = build_events(
        [_job("j1", {"day_of_week": "mon,wed", "hour": 8, "minute": 0})],
        WEEK_START, WEEK_END, label,
    )
    assert [e["start"][:10] for e in events] == ["2026-12-07", "2026-12-09"]


def test_weekly_accepts_ranges():
    events = build_events(
        [_job("j1", {"day_of_week": "sat-sun", "hour": 8, "minute": 0})],
        WEEK_START, WEEK_END, label,
    )
    assert [e["start"][:10] for e in events] == ["2026-12-12", "2026-12-13"]


def test_monthly_matches_day_in_range_only():
    week = build_events([_job("j1", {"day": 10, "hour": 6, "minute": 0})], WEEK_START, WEEK_END, label)
    assert [e["start"] for e in week] == ["2026-12-10T06:00:00"]

    month = build_events([_job("j1", {"day": 10, "hour": 6, "minute": 0})], DEC_START, DEC_END, label)
    assert len(month) == 1


def test_monthly_day_31_skips_months_without_it():
    november = build_events([_job("j1", {"day": 31, "hour": 6, "minute": 0})], NOV_START, NOV_END, label)
    assert november == []

    december = build_events([_job("j1", {"day": 31, "hour": 6, "minute": 0})], DEC_START, DEC_END, label)
    assert [e["start"] for e in december] == ["2026-12-31T06:00:00"]


def test_once_only_appears_in_its_range():
    cron = {"year": 2026, "month": 12, "day": 9, "hour": 14, "minute": 5}
    in_week = build_events([_job("j1", cron)], WEEK_START, WEEK_END, label)
    assert [e["start"] for e in in_week] == ["2026-12-09T14:05:00"]

    out_of_range = build_events([_job("j1", cron)], DEC_START - timedelta(days=60), NOV_END, label)
    assert out_of_range == []


def test_end_is_inclusive_for_the_whole_day():
    # end at 00:00 of the last day must still include events of that day
    events = build_events(
        [_job("j1", {"hour": 23, "minute": 59})],
        WEEK_START, datetime(2026, 12, 7), label,
    )
    assert [e["start"] for e in events] == ["2026-12-07T23:59:00"]


def test_reversed_range_returns_nothing():
    assert build_events([_job("j1", {"hour": 9, "minute": 0})], WEEK_END, WEEK_START, label) == []


def test_daily_month_has_31_events():
    events = build_events([_job("j1", {"hour": 9, "minute": 0})], DEC_START, DEC_END, label)
    assert len(events) == 31


def test_weekdays_month_count_matches_calendar():
    events = build_events(
        [_job("j1", {"day_of_week": "mon-fri", "hour": 8, "minute": 0})],
        DEC_START, DEC_END, label,
    )
    expected = _count_weekdays(DEC_START.date(), DEC_END.date(), {0, 1, 2, 3, 4})
    assert len(events) == expected


def test_interval_minutes_gives_one_allday_banner_per_day():
    events = build_events([_job("j1", {"minute": "*/5"})], WEEK_START, WEEK_END, label)
    assert len(events) == 7
    for event in events:
        assert event["allDay"] is True
        assert event["editable"] is False
        assert event["title"] == "LBL op_a (cada 5 min)"
        assert event["start"].endswith("T00:00:00")
        assert event["extendedProps"]["kind"] == "interval"


def test_interval_hours_titles():
    every_2h = build_events([_job("j1", {"minute": 0, "hour": "*/2"})], WEEK_START, WEEK_START, label)
    every_1h = build_events([_job("j2", {"minute": 0, "hour": "*"})], WEEK_START, WEEK_START, label)
    assert every_2h[0]["title"] == "LBL op_a (cada 2 h)"
    assert every_1h[0]["title"] == "LBL op_a (cada 1 h)"


def test_interval_with_day_restriction_is_custom_and_skipped():
    events = build_events(
        [_job("j1", {"minute": "*/5", "day_of_week": "mon"})], WEEK_START, WEEK_END, label,
    )
    assert events == []


def test_custom_and_broken_jobs_are_skipped_without_crashing():
    jobs = [
        _job("ok", {"hour": 9, "minute": 0}),
        _job("bad_hour", {"hour": "x", "minute": 0}),
        _job("bad_json", "{not json"),
        _job("bad_dow", {"day_of_week": "zzz", "hour": 1, "minute": 0}),
    ]
    events = build_events(jobs, WEEK_START, WEEK_END, label)
    assert {e["extendedProps"]["series_id"] for e in events} == {"ok"}


def test_event_contract_shape_and_unique_ids():
    jobs = [
        _job("d", {"hour": 9, "minute": 0}, script="op_daily"),
        _job("i", {"minute": "*/15"}, script="op_int"),
        _job("o", {"year": 2026, "month": 12, "day": 8, "hour": 1, "minute": 0}, script="op_once"),
    ]
    events = build_events(jobs, WEEK_START, WEEK_END, label)

    scripts = {"d": "op_daily", "i": "op_int", "o": "op_once"}
    assert len({e["id"] for e in events}) == len(events)
    for event in events:
        assert set(event) == {"id", "title", "start", "allDay", "editable", "extendedProps"}
        assert set(event["extendedProps"]) == {
            "series_id", "kind", "group", "source", "frequency", "every",
        }
        assert event["extendedProps"]["source"] == "scheduler"
        series = event["extendedProps"]["series_id"]
        assert event["extendedProps"]["group"] == label(scripts[series])
        datetime.strptime(event["start"], "%Y-%m-%dT%H:%M:%S")


def test_extended_props_frequency_text_per_kind():
    jobs = [
        _job("d", {"hour": 9, "minute": 0}),
        _job("w", {"day_of_week": "mon,wed", "hour": 9, "minute": 0}),
        _job("wd", {"day_of_week": "mon-fri", "hour": 8, "minute": 30}),
        _job("m", {"day": 10, "hour": 6, "minute": 0}),
        _job("o", {"year": 2026, "month": 12, "day": 9, "hour": 14, "minute": 0}),
    ]
    events = build_events(jobs, WEEK_START, WEEK_END, label)
    frequency = {
        e["extendedProps"]["series_id"]: e["extendedProps"]["frequency"] for e in events
    }

    assert frequency["d"] == "todos los días a las 09:00"
    assert frequency["w"] == "todos los lunes y miércoles a las 09:00"
    assert frequency["wd"] == "todos los días laborables a las 08:30"
    assert frequency["m"] == "el día 10 de cada mes a las 06:00"
    assert frequency["o"] == "una vez, el 09/12/2026 a las 14:00"


def test_extended_props_every_only_for_intervals():
    events = build_events(
        [_job("i", {"minute": "*/30"}), _job("h", {"minute": 0, "hour": "*/2"}),
         _job("d", {"hour": 9, "minute": 0})],
        WEEK_START, WEEK_START, label,
    )
    by_series = {e["extendedProps"]["series_id"]: e["extendedProps"] for e in events}

    assert by_series["i"]["every"] == "cada 30 min"
    assert by_series["i"]["frequency"] == "todos los días, cada 30 min"
    assert by_series["h"]["every"] == "cada 2 h"
    assert by_series["d"]["every"] is None


def test_describe_schedule_custom_is_empty_and_once_is_not_series():
    assert ce.describe_schedule("custom", {"hour": "x"}) == ""
    assert ce.describe_schedule("interval", {"minute": "bad"}) == ""
    assert ce.describe_schedule("once", {"year": 2027, "month": 1, "day": 2, "hour": 3, "minute": 4}) == (
        "una vez, el 02/01/2027 a las 03:04"
    )


def test_events_are_sorted_by_start():
    jobs = [_job("a", {"hour": 12, "minute": 0}), _job("b", {"hour": 8, "minute": 0})]
    starts = [e["start"] for e in build_events(jobs, WEEK_START, WEEK_START, label)]
    assert starts == sorted(starts)


# ---------------------------------------------------------------------------
# apply_move
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 1, 10, 0)


def test_move_once_sets_new_date_and_time():
    cron = {"year": 2026, "month": 12, "day": 9, "hour": 14, "minute": 0}
    new = apply_move(cron, "once", datetime(2026, 12, 9, 14), datetime(2026, 12, 15, 16, 30), now=NOW)
    assert new == {"year": 2026, "month": 12, "day": 15, "hour": 16, "minute": 30}


def test_move_once_into_the_past_is_rejected():
    cron = {"year": 2026, "month": 12, "day": 9, "hour": 14, "minute": 0}
    with pytest.raises(MoveNotAllowed):
        apply_move(cron, "once", datetime(2026, 12, 9, 14), datetime(2026, 11, 30, 9), now=NOW)


def test_move_daily_ignores_day_change():
    new = apply_move(
        {"hour": 2, "minute": 0}, "daily", datetime(2026, 12, 7, 2), datetime(2026, 12, 11, 4, 15),
    )
    assert new == {"hour": 4, "minute": 15}


def test_move_monthly_clamps_day_to_28():
    cron = {"day": 5, "hour": 6, "minute": 0}
    new = apply_move(cron, "monthly", datetime(2026, 12, 5, 6), datetime(2026, 12, 30, 7, 0))
    assert new == {"day": 28, "hour": 7, "minute": 0}


def test_move_monthly_keeps_day_when_valid():
    cron = {"day": 5, "hour": 6, "minute": 0}
    new = apply_move(cron, "monthly", datetime(2026, 12, 5, 6), datetime(2026, 12, 12, 8, 0))
    assert new == {"day": 12, "hour": 8, "minute": 0}


def test_move_weekly_replaces_old_weekday():
    cron = {"day_of_week": "mon,wed", "hour": 2, "minute": 0}
    # Monday 7 Dec -> Tuesday 8 Dec
    new = apply_move(cron, "weekly", datetime(2026, 12, 7, 2), datetime(2026, 12, 8, 4))
    assert new == {"day_of_week": "tue,wed", "hour": 4, "minute": 0}


def test_move_weekly_merges_when_new_weekday_already_present():
    cron = {"day_of_week": "mon,wed", "hour": 2, "minute": 0}
    # Monday -> Wednesday: no duplicates
    new = apply_move(cron, "weekly", datetime(2026, 12, 7, 2), datetime(2026, 12, 9, 2))
    assert new["day_of_week"] == "wed"


def test_move_weekly_time_only_keeps_days():
    cron = {"day_of_week": "mon,wed", "hour": 2, "minute": 0}
    new = apply_move(cron, "weekly", datetime(2026, 12, 7, 2), datetime(2026, 12, 7, 4, 0))
    assert new == {"day_of_week": "mon,wed", "hour": 4, "minute": 0}


def test_move_weekly_rejects_old_weekday_not_in_series():
    cron = {"day_of_week": "mon,wed", "hour": 2, "minute": 0}
    with pytest.raises(MoveNotAllowed):
        apply_move(cron, "weekly", datetime(2026, 12, 8, 2), datetime(2026, 12, 10, 2))


def test_move_weekdays_expands_to_explicit_list():
    cron = {"day_of_week": "mon-fri", "hour": 2, "minute": 0}
    # Monday -> Monday, new time only
    new = apply_move(cron, "weekdays", datetime(2026, 12, 7, 2), datetime(2026, 12, 7, 4))
    assert new == {"day_of_week": "mon,tue,wed,thu,fri", "hour": 4, "minute": 0}


def test_move_weekdays_to_weekend_day_merges_into_list():
    cron = {"day_of_week": "mon-fri", "hour": 2, "minute": 0}
    # Monday -> Saturday
    new = apply_move(cron, "weekdays", datetime(2026, 12, 7, 2), datetime(2026, 12, 12, 2))
    assert new["day_of_week"] == "tue,wed,thu,fri,sat"


@pytest.mark.parametrize("kind", ["interval", "custom", "bogus"])
def test_move_rejects_interval_custom_and_unknown(kind):
    with pytest.raises(MoveNotAllowed):
        apply_move({"minute": "*/5"}, kind, datetime(2026, 12, 7, 1), datetime(2026, 12, 8, 1))


def test_apply_move_does_not_mutate_input():
    cron = {"hour": 2, "minute": 0}
    apply_move(cron, "daily", datetime(2026, 12, 7, 2), datetime(2026, 12, 7, 5))
    assert cron == {"hour": 2, "minute": 0}


# ---------------------------------------------------------------------------
# describe_move
# ---------------------------------------------------------------------------


def test_describe_move_time_change_on_same_weekday():
    text = describe_move(
        "weekly",
        {"day_of_week": "mon", "hour": 2, "minute": 0},
        {"day_of_week": "mon", "hour": 4, "minute": 0},
        "Backup",
    )
    assert text == "Backup: todos los lunes pasarán de 02:00 a 04:00."


def test_describe_move_weekday_change():
    text = describe_move(
        "weekly",
        {"day_of_week": "mon,wed", "hour": 2, "minute": 0},
        {"day_of_week": "tue,wed", "hour": 4, "minute": 0},
        "Backup",
    )
    assert "todos los lunes y miércoles a las 02:00" in text
    assert "todos los martes y miércoles a las 04:00" in text


def test_describe_move_once_and_monthly_and_daily():
    once = describe_move(
        "once",
        {"year": 2026, "month": 12, "day": 9, "hour": 14, "minute": 0},
        {"year": 2026, "month": 12, "day": 15, "hour": 16, "minute": 0},
        "Carga",
    )
    assert once == "Carga: pasará del 09/12/2026 14:00 al 15/12/2026 16:00."

    monthly = describe_move("monthly", {"day": 5, "hour": 6, "minute": 0},
                            {"day": 5, "hour": 7, "minute": 0}, "Cierre")
    assert monthly == "Cierre: el día 5 de cada mes pasará de 06:00 a 07:00."

    daily = describe_move("daily", {"hour": 9, "minute": 0}, {"hour": 10, "minute": 0}, "Sync")
    assert daily == "Sync: todos los días pasarán de 09:00 a 10:00."


def test_describe_move_weekdays_text():
    text = describe_move(
        "weekdays",
        {"day_of_week": "mon-fri", "hour": 8, "minute": 0},
        {"day_of_week": "mon,tue,wed,thu,fri", "hour": 9, "minute": 0},
        "Reporte",
    )
    assert text == "Reporte: todos los días laborables pasarán de 08:00 a 09:00."


# ---------------------------------------------------------------------------
# update_job and reload (sqlite in tmp_path)
# ---------------------------------------------------------------------------


@pytest.fixture
def db_path(tmp_path):
    return init_db(tmp_path / "scheduler.db")


def _insert_job(db_path, job_id, script, cron):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO jobs (id, script, cron) VALUES (?, ?, ?)",
                 (job_id, script, json.dumps(cron)))
    conn.commit()
    conn.close()


def _read_job(db_path, job_id):
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT script, cron FROM jobs WHERE id = ?", (job_id,)).fetchone()
    conn.close()
    return row


def test_update_job_writes_cron(db_path):
    _insert_job(db_path, "j1", "op_a", {"hour": 9, "minute": 0})
    assert update_job("j1", {"hour": 11, "minute": 30}, db_path=db_path) is True
    script, cron_json = _read_job(db_path, "j1")
    assert script == "op_a"
    assert json.loads(cron_json) == {"hour": 11, "minute": 30}


def test_update_job_missing_returns_false(db_path):
    assert update_job("nope", {"hour": 1, "minute": 0}, db_path=db_path) is False


class FakeScheduler:
    """Records add_job/remove_job calls and tracks registered ids."""

    def __init__(self):
        self.registered: dict[str, dict] = {}
        self.add_calls: list[dict] = []
        self.remove_calls: list[str] = []

    def get_jobs(self):
        return [SimpleNamespace(id=job_id) for job_id in self.registered]

    def add_job(self, func, trigger, id, args, replace_existing=False, **kwargs):
        self.add_calls.append({
            "id": id, "trigger": trigger, "args": args,
            "replace_existing": replace_existing, "kwargs": kwargs,
        })
        self.registered[id] = {"trigger": trigger, "args": args}

    def remove_job(self, job_id):
        self.remove_calls.append(job_id)
        self.registered.pop(job_id)


def test_reload_registers_new_jobs_with_replace_existing(db_path):
    _insert_job(db_path, "j1", "op_a", {"hour": 9, "minute": 0})
    sched = FakeScheduler()

    load_jobs_from_db(sched, db_path=db_path)

    assert len(sched.add_calls) == 1
    call = sched.add_calls[0]
    assert call["id"] == "j1"
    assert call["trigger"] == "cron"
    assert call["args"] == ["j1", "op_a"]
    assert call["replace_existing"] is True
    assert call["kwargs"]["hour"] == 9


def test_reload_leaves_unchanged_jobs_untouched(db_path):
    _insert_job(db_path, "j1", "op_a", {"hour": 9, "minute": 0})
    sched = FakeScheduler()
    load_jobs_from_db(sched, db_path=db_path)
    sched.add_calls.clear()

    load_jobs_from_db(sched, db_path=db_path)

    assert sched.add_calls == []
    assert sched.remove_calls == []


def test_reload_reregisters_when_cron_changes(db_path):
    _insert_job(db_path, "j1", "op_a", {"hour": 9, "minute": 0})
    sched = FakeScheduler()
    load_jobs_from_db(sched, db_path=db_path)
    sched.add_calls.clear()

    assert update_job("j1", {"hour": 11, "minute": 30}, db_path=db_path)
    load_jobs_from_db(sched, db_path=db_path)

    assert len(sched.add_calls) == 1
    assert sched.add_calls[0]["kwargs"]["hour"] == 11
    assert sched.add_calls[0]["kwargs"]["minute"] == 30
    assert sched.add_calls[0]["replace_existing"] is True


def test_reload_reregisters_when_script_changes(db_path):
    _insert_job(db_path, "j1", "op_a", {"hour": 9, "minute": 0})
    sched = FakeScheduler()
    load_jobs_from_db(sched, db_path=db_path)
    sched.add_calls.clear()

    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE jobs SET script = 'op_b' WHERE id = 'j1'")
    conn.commit()
    conn.close()
    load_jobs_from_db(sched, db_path=db_path)

    assert len(sched.add_calls) == 1
    assert sched.add_calls[0]["args"] == ["j1", "op_b"]


def test_reload_removes_jobs_deleted_from_db(db_path):
    _insert_job(db_path, "j1", "op_a", {"hour": 9, "minute": 0})
    sched = FakeScheduler()
    load_jobs_from_db(sched, db_path=db_path)

    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM jobs WHERE id = 'j1'")
    conn.commit()
    conn.close()
    load_jobs_from_db(sched, db_path=db_path)

    assert sched.remove_calls == ["j1"]
    assert sched.registered == {}

    # Re-creating the same id later registers it again
    _insert_job(db_path, "j1", "op_a", {"hour": 9, "minute": 0})
    load_jobs_from_db(sched, db_path=db_path)
    assert "j1" in sched.registered


def test_reload_invalid_cron_is_not_registered_and_does_not_crash(db_path, capsys):
    _insert_job(db_path, "bad", "op_a", {"hour": 9, "minute": 0})
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE jobs SET cron = '{broken' WHERE id = 'bad'")
    conn.commit()
    conn.close()
    sched = FakeScheduler()

    load_jobs_from_db(sched, db_path=db_path)

    assert sched.add_calls == []
    assert "Error cargando job bad" in capsys.readouterr().out
