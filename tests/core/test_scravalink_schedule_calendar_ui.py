"""Tests de los helpers puros de la seccion Calendario de ScravaLink (sin Streamlit runtime)."""

from __future__ import annotations

import json
from datetime import datetime

import pandas as pd
import pytest

from scrava_core.integrations.netsuite import schedule_calendar_ui as ui
from scrava_core.ui.widgets.ScravaCalendar import MovedEvent


def _behavior(ftype: str, targs: dict) -> dict:
    return {
        "columna_periodo": "TRANDATE",
        "fecha_base": {"mode": "absolute", "value": "2026-01-01"},
        "fecha_tope": None,
        "frecuencia": {"type": ftype, "args": {ftype: targs}},
        "cleanup_unmatched": {"enabled": False},
    }


def _text(behavior: dict) -> str:
    return json.dumps(behavior, ensure_ascii=False)


def _moved(table: str, kind: str, old: datetime, new: datetime) -> MovedEvent:
    return MovedEvent(
        event_id=f"scravalink:0:{table}:{old.isoformat()}",
        series_id=table,
        kind=kind,
        old_start=old,
        new_start=new,
        extended_props={"series_id": table, "kind": kind},
    )


class FakeSaver:
    """Guarda en memoria como ``nsl.change_update_behavior``; registra cada llamada."""

    def __init__(self, store: dict, result: str | None = None, error: Exception | None = None):
        self.store = store
        self.calls: list[tuple[str, str]] = []
        self.result = result
        self.error = error

    def __call__(self, table: str, text: str):
        self.calls.append((table, text))
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return self.result
        self.store[table] = text
        return f"Update behavior for table '{table}' updated successfully."


def _rows(store: dict) -> list[dict]:
    return [{"TableName": table, "UpdateBehavior": text} for table, text in store.items()]


def _accept(_text: str) -> dict:
    return {"ok": True}


def _reject(_text: str):
    raise ValueError("frecuencia sin argumentos")


DAILY_START = datetime(2026, 12, 1, 2, 30)
ONCE_OLD = datetime(2027, 3, 10, 14, 30)
ONCE_NEW = datetime(2027, 3, 11, 9, 0)


@pytest.fixture
def store() -> dict:
    return {
        "SalesOrder": _text(_behavior("cron", {"hour": 2, "minute": 30})),
        "Invoice": _text(_behavior("datetime", {"run_date": "2027-03-10 14:30:00"})),
        "Stock": _text(_behavior("interval", {"hours": 6})),
    }


# ---------------------------------------------------------------------------
# Filas y filtros
# ---------------------------------------------------------------------------

def test_rows_from_dataframe_skips_blank_tables_and_keeps_nulls_as_none():
    df = pd.DataFrame(
        {
            "TableName": ["SalesOrder", "  ", None, "Invoice"],
            "UpdateBehavior": ['{"a": 1}', None, "x", float("nan")],
        }
    )

    rows = ui.rows_from_dataframe(df)

    assert [row["TableName"] for row in rows] == ["SalesOrder", "Invoice"]
    assert rows[0]["UpdateBehavior"] == '{"a": 1}'
    assert rows[1]["UpdateBehavior"] is None


def test_rows_from_dataframe_returns_empty_for_missing_columns_or_non_frames():
    assert ui.rows_from_dataframe(None) == []
    assert ui.rows_from_dataframe(pd.DataFrame({"Otra": [1]})) == []


def test_next_run_returns_first_occurrence_after_now():
    row = _rows({"SalesOrder": _text(_behavior("cron", {"hour": 2, "minute": 30}))})[0]

    assert ui.next_run(row, datetime(2026, 12, 1, 1, 0)) == datetime(2026, 12, 1, 2, 30)
    assert ui.next_run(row, datetime(2026, 12, 1, 3, 0)) == datetime(2026, 12, 2, 2, 30)


def test_next_run_is_none_for_past_once_execution():
    row = {"TableName": "Invoice", "UpdateBehavior": _text(_behavior("datetime", {"run_date": "2020-01-01 00:00:00"}))}

    assert ui.next_run(row, datetime(2026, 12, 1)) is None


def test_next_run_ignores_occurrences_already_past_for_interval():
    row = _rows({"Stock": _text(_behavior("interval", {"hours": 6}))})[0]

    # El intervalo diario expande desde el inicio del dia; la proxima ejecucion nunca es anterior a "ahora".
    assert ui.next_run(row, datetime(2026, 12, 1, 9, 0)) >= datetime(2026, 12, 1, 9, 0)


def test_attach_next_run_adds_text_only_to_events_of_scheduled_series(store):
    rows = _rows(store)
    events = [
        {"id": "a", "start": "2026-12-02T02:30:00", "extendedProps": {"series_id": "SalesOrder", "kind": "daily"}},
        {"id": "b", "start": "2026-12-01T09:00:00", "extendedProps": {"series_id": "Otra", "kind": "daily"}},
    ]

    attached = ui.attach_next_run(events, rows, datetime(2026, 12, 1, 1, 0))

    assert attached[0]["extendedProps"]["next_run"] == "01/12/2026 02:30"
    assert attached[0]["extendedProps"]["series_id"] == "SalesOrder"
    assert "next_run" not in attached[1]["extendedProps"]
    # Los eventos originales no se modifican.
    assert "next_run" not in events[0]["extendedProps"]


# ---------------------------------------------------------------------------
# Movimientos
# ---------------------------------------------------------------------------

def test_once_move_saves_immediately_with_new_run_date(store):
    previous = store["Invoice"]
    saver = FakeSaver(store)
    moved = _moved("Invoice", "once", ONCE_OLD, ONCE_NEW)

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    assert outcome.status == "saved"
    assert len(saver.calls) == 1
    table, text = saver.calls[0]
    assert table == "Invoice"
    assert json.loads(text)["frecuencia"]["args"]["datetime"]["run_date"] == "2027-03-11 09:00:00"
    assert json.loads(text)["columna_periodo"] == "TRANDATE"
    assert outcome.previous_text == previous


def test_series_move_only_prepares_and_waits_for_confirmation(store):
    saver = FakeSaver(store)
    moved = _moved("SalesOrder", "daily", DAILY_START, datetime(2026, 12, 1, 4, 0))

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    assert outcome.status == "confirm"
    assert saver.calls == []
    assert "SalesOrder" in outcome.description
    assert "todas las ejecuciones" in outcome.description
    assert json.loads(outcome.new_text)["frecuencia"]["args"]["cron"]["hour"] == 4

    confirmed = ui.commit_change(outcome, saver)

    assert confirmed.status == "saved"
    assert len(saver.calls) == 1
    assert json.loads(store["SalesOrder"])["frecuencia"]["args"]["cron"] == {"hour": 4, "minute": 0}


def test_series_move_keeps_other_behavior_keys(store):
    saver = FakeSaver(store)
    moved = _moved("SalesOrder", "daily", DAILY_START, datetime(2026, 12, 1, 4, 0))

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    new_behavior = json.loads(outcome.new_text)
    assert new_behavior["columna_periodo"] == "TRANDATE"
    assert new_behavior["cleanup_unmatched"] == {"enabled": False}


def test_rejected_move_for_interval_saves_nothing(store):
    saver = FakeSaver(store)
    moved = _moved("Stock", "interval", DAILY_START, datetime(2026, 12, 1, 4, 0))

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    assert outcome.status == "rejected"
    assert "intervalo" in outcome.message
    assert saver.calls == []


def test_move_for_unknown_table_is_rejected(store):
    saver = FakeSaver(store)
    moved = _moved("NoExiste", "daily", DAILY_START, datetime(2026, 12, 1, 4, 0))

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    assert outcome.status == "rejected"
    assert saver.calls == []


def test_move_to_past_once_execution_is_rejected(store):
    saver = FakeSaver(store)
    moved = _moved("Invoice", "once", ONCE_OLD, datetime(2020, 1, 1, 9, 0))

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    assert outcome.status == "rejected"
    assert saver.calls == []


def test_validation_failure_does_not_save_once_move(store):
    saver = FakeSaver(store)
    moved = _moved("Invoice", "once", ONCE_OLD, ONCE_NEW)

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_reject)

    assert outcome.status == "invalid"
    assert "frecuencia sin argumentos" in outcome.message
    assert saver.calls == []


def test_validation_failure_does_not_prepare_series_move(store):
    saver = FakeSaver(store)
    moved = _moved("SalesOrder", "daily", DAILY_START, datetime(2026, 12, 1, 4, 0))

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_reject)

    assert outcome.status == "invalid"
    assert saver.calls == []


def test_save_error_string_is_reported_as_error_and_not_saved(store):
    before = store["Invoice"]
    saver = FakeSaver(store, result="Error updating behavior: timeout")
    moved = _moved("Invoice", "once", ONCE_OLD, ONCE_NEW)

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    assert outcome.status == "error"
    assert "timeout" in outcome.message
    assert store["Invoice"] == before


def test_save_exception_is_reported_as_error(store):
    saver = FakeSaver(store, error=RuntimeError("sin conexión"))
    moved = _moved("Invoice", "once", ONCE_OLD, ONCE_NEW)

    outcome = ui.handle_move(_rows(store), moved, saver, validate=_accept)

    assert outcome.status == "error"
    assert "sin conexión" in outcome.message


def test_default_validator_accepts_valid_cron_behavior(store):
    moved = _moved("SalesOrder", "daily", DAILY_START, datetime(2026, 12, 1, 4, 0))

    outcome = ui.prepare_move(_rows(store), moved)

    assert outcome.status == "ready"


# ---------------------------------------------------------------------------
# Deshacer
# ---------------------------------------------------------------------------

def test_undo_restores_previous_text_after_once_move(store):
    previous = store["Invoice"]
    saver = FakeSaver(store)
    saved = ui.handle_move(_rows(store), _moved("Invoice", "once", ONCE_OLD, ONCE_NEW), saver, validate=_accept)
    record = ui.undo_record(saved)

    restored = ui.undo_change(record, saver, current_text=store["Invoice"])

    assert restored.status == "undone"
    assert store["Invoice"] == previous
    assert saver.calls[-1] == ("Invoice", previous)


def test_undo_refuses_when_behavior_changed_since_move(store):
    saver = FakeSaver(store)
    saved = ui.handle_move(_rows(store), _moved("Invoice", "once", ONCE_OLD, ONCE_NEW), saver, validate=_accept)
    record = ui.undo_record(saved)
    store["Invoice"] = _text(_behavior("datetime", {"run_date": "2027-05-05 05:05:00"}))
    calls_before = len(saver.calls)

    outcome = ui.undo_change(record, saver, current_text=store["Invoice"])

    assert outcome.status == "error"
    assert len(saver.calls) == calls_before


def test_undo_without_record_does_nothing(store):
    saver = FakeSaver(store)

    outcome = ui.undo_change({}, saver)

    assert outcome.status == "error"
    assert saver.calls == []


def test_undo_reports_save_failure(store):
    saver = FakeSaver(store)
    saved = ui.handle_move(_rows(store), _moved("Invoice", "once", ONCE_OLD, ONCE_NEW), saver, validate=_accept)
    record = ui.undo_record(saved)
    failing = FakeSaver(store, result="Error updating behavior: boom")

    outcome = ui.undo_change(record, failing, current_text=store["Invoice"])

    assert outcome.status == "error"
    assert "boom" in outcome.message
