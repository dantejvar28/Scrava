"""Pure helpers of the scheduler page (calendar events, moves, undo). No Streamlit server.

The page module imports without side effects: DB setup runs in ``ensure_storage``
inside ``Show``. Every helper here takes an explicit ``db_path`` (a tmp file).
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from scrava_core.pages import scheduler as page
from scrava_core.scheduler.calendar_events import MoveNotAllowed
from scrava_core.ui.widgets.ScravaCalendar import MovedEvent

NOW = datetime(2026, 12, 1, 8, 0)
WEEK_START = datetime(2026, 12, 7)
WEEK_END = datetime(2026, 12, 13)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "scheduler.db"
    page.ensure_db(path)
    return path


def _stored(db, job_id):
    return json.loads(page.get_job(job_id, db)[2])


def _moved(series_id, kind, old, new, group="Operación X"):
    return MovedEvent(
        event_id=f"{series_id}_{old.isoformat()}",
        series_id=series_id,
        kind=kind,
        old_start=old,
        new_start=new,
        extended_props={"series_id": series_id, "kind": kind, "group": group},
    )


def test_page_config_and_show_exposed():
    assert page.PAGE_CONFIG["id"] == "core.scheduler"
    assert page.PAGE_CONFIG["visible"] == 1
    assert callable(page.Show)
    assert not hasattr(page, "get_events_for_range")


def test_build_page_events_for_range_uses_labels(db):
    once_id = page.add_job("op_a", {"year": 2026, "month": 12, "day": 10, "hour": 9, "minute": 0}, db_path=db)
    daily_id = page.add_job("op_b", {"hour": 7, "minute": 30}, db_path=db)
    jobs = page.list_jobs(db)

    events = page.build_page_events(jobs, WEEK_START, WEEK_END, specs={})

    once_events = [e for e in events if e["extendedProps"]["series_id"] == once_id]
    daily_events = [e for e in events if e["extendedProps"]["series_id"] == daily_id]
    assert [e["start"] for e in once_events] == ["2026-12-10T09:00:00"]
    assert once_events[0]["title"] == "op_a"
    assert len(daily_events) == 7
    assert all(e["start"].endswith("T07:30:00") for e in daily_events)


def test_build_page_events_outside_range_is_empty(db):
    page.add_job("op_a", {"year": 2027, "month": 1, "day": 5, "hour": 9, "minute": 0}, db_path=db)
    assert page.build_page_events(page.list_jobs(db), WEEK_START, WEEK_END) == []


def test_handle_move_once_saves_immediately(db):
    job_id = page.add_job("op_a", {"year": 2027, "month": 3, "day": 5, "hour": 9, "minute": 0}, db_path=db)
    moved = _moved(job_id, "once", datetime(2027, 3, 5, 9), datetime(2027, 3, 6, 10, 15))

    plan = page.handle_move(moved, db, now=NOW)

    assert plan.needs_confirm is False
    assert _stored(db, job_id) == {"year": 2027, "month": 3, "day": 6, "hour": 10, "minute": 15}


def test_handle_move_series_only_plans_until_confirmed(db):
    job_id = page.add_job("op_b", {"hour": 9, "minute": 0}, db_path=db)
    before = _stored(db, job_id)
    moved = _moved(job_id, "daily", datetime(2026, 12, 10, 9), datetime(2026, 12, 10, 11, 30))

    plan = page.handle_move(moved, db, now=NOW)

    assert plan.needs_confirm is True
    assert "Operación X" in plan.description
    assert _stored(db, job_id) == before  # nothing saved yet

    page.apply_plan(plan, db)
    assert _stored(db, job_id) == {"hour": 11, "minute": 30}


def test_handle_move_weekly_adds_new_weekday(db):
    job_id = page.add_job("op_c", {"day_of_week": "mon,wed", "hour": 9, "minute": 0}, db_path=db)
    # Monday 7 Dec 2026 dragged to Friday 11 Dec 2026.
    moved = _moved(job_id, "weekly", datetime(2026, 12, 7, 9), datetime(2026, 12, 11, 9))

    plan = page.handle_move(moved, db, now=NOW)
    page.apply_plan(plan, db)

    assert _stored(db, job_id)["day_of_week"] == "wed,fri"


def test_handle_move_rejected_past_once_changes_nothing(db):
    job_id = page.add_job("op_a", {"year": 2027, "month": 3, "day": 5, "hour": 9, "minute": 0}, db_path=db)
    before = _stored(db, job_id)
    moved = _moved(job_id, "once", datetime(2027, 3, 5, 9), datetime(2026, 11, 30, 9))

    with pytest.raises(MoveNotAllowed):
        page.handle_move(moved, db, now=NOW)
    assert _stored(db, job_id) == before


def test_handle_move_rejected_interval_kind(db):
    job_id = page.add_job("op_d", {"minute": "*/5"}, db_path=db)
    moved = _moved(job_id, "interval", datetime(2026, 12, 10), datetime(2026, 12, 11))

    with pytest.raises(MoveNotAllowed):
        page.handle_move(moved, db, now=NOW)
    assert _stored(db, job_id) == {"minute": "*/5"}


def test_handle_move_rejected_when_schedule_changed(db):
    job_id = page.add_job("op_b", {"hour": 9, "minute": 0}, db_path=db)
    # The calendar still shows a "once" event, but the stored job is daily now.
    moved = _moved(job_id, "once", datetime(2026, 12, 10, 9), datetime(2026, 12, 10, 11))

    with pytest.raises(MoveNotAllowed):
        page.handle_move(moved, db, now=NOW)


def test_handle_move_rejected_for_missing_job(db):
    moved = _moved("missing-id", "daily", datetime(2026, 12, 10, 9), datetime(2026, 12, 10, 11))

    with pytest.raises(MoveNotAllowed):
        page.handle_move(moved, db, now=NOW)


def test_undo_restores_previous_cron(db):
    job_id = page.add_job("op_b", {"hour": 9, "minute": 0}, db_path=db)
    moved = _moved(job_id, "daily", datetime(2026, 12, 10, 9), datetime(2026, 12, 10, 11, 30))

    plan = page.handle_move(moved, db, now=NOW)
    page.apply_plan(plan, db)
    assert _stored(db, job_id) == {"hour": 11, "minute": 30}

    page.restore_cron(job_id, plan.before_json, db)
    assert _stored(db, job_id) == {"hour": 9, "minute": 0}


def test_undo_for_deleted_job_raises(db):
    job_id = page.add_job("op_b", {"hour": 9, "minute": 0}, db_path=db)
    page.remove_job(job_id, db)

    with pytest.raises(MoveNotAllowed):
        page.restore_cron(job_id, json.dumps({"hour": 9, "minute": 0}), db)


def test_remove_job_and_cron_from_row(db):
    job_id = page.add_job("op_b", {"hour": 9, "minute": 0}, db_path=db)
    row = page.get_job(job_id, db)

    assert page.cron_from_row(row) == {"hour": 9, "minute": 0}

    page.remove_job(job_id, db)
    assert page.get_job(job_id, db) is None
    assert page.list_jobs(db) == []


def test_form_prefill_maps_clicked_slot_to_once_form():
    from datetime import time

    values = page.form_prefill(datetime(2026, 12, 10, 14, 45, 30))

    assert values == {
        page.FORM_FREQ_KEY: "Una vez",
        page.FORM_DATE_KEY: datetime(2026, 12, 10).date(),
        page.FORM_TIME_KEY: time(14, 45),
    }


def test_page_has_no_legacy_refresh_dialog_or_detail_panel():
    for legacy in ("_refresh_calendar", "_render_details", "_render_pending_move",
                   "_move_dialog", "REFRESH_KEY", "SELECTED_KEY", "ConfirmDialog"):
        assert not hasattr(page, legacy), legacy


def test_page_events_carry_frequency_for_popover(db):
    job_id = page.add_job("op_c", {"day_of_week": "mon,wed", "hour": 9, "minute": 0}, db_path=db)

    events = page.build_page_events(page.list_jobs(db), WEEK_START, WEEK_END, specs={})

    props = events[0]["extendedProps"]
    assert props["series_id"] == job_id
    assert props["frequency"] == "todos los lunes y miércoles a las 09:00"
    assert props["every"] is None


def test_series_proposal_text_is_the_confirmation_bar_text(db):
    job_id = page.add_job("op_c", {"day_of_week": "mon", "hour": 9, "minute": 0}, db_path=db)
    moved = _moved(job_id, "weekly", datetime(2026, 12, 7, 9), datetime(2026, 12, 7, 10, 30),
                   group="Backup")

    plan = page.handle_move(moved, db, now=NOW)

    assert plan.needs_confirm is True
    assert plan.description == "Backup: todos los lunes pasarán de 09:00 a 10:30."
    assert _stored(db, job_id) == {"day_of_week": "mon", "hour": 9, "minute": 0}


def test_range_changed_compares_against_the_built_window():
    """El componente ya guardo el rango nuevo en session_state; la pagina debe
    comparar contra el rango con el que armo los eventos, no contra el estado."""
    built = (datetime(2026, 12, 1), datetime(2026, 12, 8))
    same = type("R", (), {"range_start": built[0], "range_end": built[1]})()
    moved_back = type("R", (), {"range_start": datetime(2026, 11, 30), "range_end": datetime(2026, 12, 7)})()

    assert page._range_changed(same, built) is False
    assert page._range_changed(moved_back, built) is True
