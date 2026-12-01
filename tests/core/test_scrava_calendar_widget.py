"""Unit tests for the ScravaCalendar widget (CCv2 component).

The pure helpers (payload parsing, view ranges, palette, contrast and theme
tokens) are tested directly. The widget entry point is tested with a fake
``st`` module and a fake component, so no Streamlit runtime is required.

Note: ``scrava_core.ui.widgets`` exports the ``ScravaCalendar`` function under
the same name as its submodule, so the module is loaded with ``importlib``.
"""

from __future__ import annotations

import hashlib
import importlib
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

cal = importlib.import_module("scrava_core.ui.widgets.ScravaCalendar")

GROUPS = ["Ventas", "Compras", "Logística", "", "Inventario", "Precios", "Promociones", "Otros"]
ASSET_DIR = cal._ASSET_DIR


def _iso(days: int = 30) -> str:
    return (datetime.now() + timedelta(days=days)).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------------
# Assets
# ---------------------------------------------------------------------------


def test_component_assets_exist_and_are_inline_multiline_strings():
    for name in ("calendar.html", "calendar.css", "calendar.js"):
        text = (ASSET_DIR / name).read_text(encoding="utf-8")
        assert "\n" in text, name
    js = (ASSET_DIR / "calendar.js").read_text(encoding="utf-8")
    assert "export default function" in js
    assert "setTriggerValue" in js
    # Sin iframe ni API v1 de componentes.
    assert "iframe" not in (ASSET_DIR / "calendar.html").read_text(encoding="utf-8")
    assert "Streamlit.setComponentValue" not in js


# ---------------------------------------------------------------------------
# Dates and ranges
# ---------------------------------------------------------------------------


def test_parse_fc_datetime_keeps_naive_values_and_converts_utc():
    assert cal.parse_fc_datetime("2026-12-01T10:30:00") == datetime(2026, 12, 1, 10, 30)
    expected = datetime.fromisoformat("2026-12-01T13:00:00+00:00").astimezone().replace(tzinfo=None)
    assert cal.parse_fc_datetime("2026-12-01T13:00:00.000Z") == expected


def test_normalize_view_accepts_new_and_legacy_names():
    assert cal.normalize_view("week") == "week"
    assert cal.normalize_view("agenda") == "agenda"
    assert cal.normalize_view("timeGridWeek") == "week"
    assert cal.normalize_view("dayGridMonth") == "month"
    assert cal.normalize_view("listWeek") == "agenda"
    assert cal.normalize_view("bogus") == "month"


def test_default_range_covers_the_current_month_or_week():
    assert cal.default_range("month", date(2026, 12, 15)) == (datetime(2026, 12, 1), datetime(2027, 1, 1))
    # 2026-12-01 is a Tuesday: the week starts on Monday 2026-11-30.
    assert cal.default_range("week", date(2026, 12, 1)) == (datetime(2026, 11, 30), datetime(2026, 12, 7))
    assert cal.default_range("agenda", date(2026, 12, 1)) == cal.default_range("week", date(2026, 12, 1))


# ---------------------------------------------------------------------------
# Palette, contrast and theme
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dark", [False, True])
def test_group_accent_is_stable_and_palette_varies(dark):
    palette = cal.build_palette("#ff4b4b", dark)
    assert len(palette) == cal.PALETTE_SIZE

    first = [cal.group_accent(group, palette) for group in GROUPS]
    second = [cal.group_accent(group, palette) for group in GROUPS]
    assert first == second
    assert len(set(first)) >= 3


def test_group_accent_does_not_depend_on_python_hash_randomization():
    palette = cal.build_palette("#1f77b4", False)
    # md5-based index: the same value must come out in any process.
    expected_index = int(hashlib.md5("Ventas".encode("utf-8")).hexdigest(), 16) % cal.PALETTE_SIZE
    assert cal.group_accent("Ventas", palette) == palette[expected_index]


THEMES = [
    cal.make_theme(primary="#ff4b4b", background="#ffffff", secondary_background="#f0f2f6", text="#31333f", dark=False),
    cal.make_theme(primary="#7dd3fc", background="#0e1117", secondary_background="#262730", text="#fafafa", dark=True),
    cal.make_theme(primary="#fde047", background="#ffffff", secondary_background="#f0f2f6", text="#111111", dark=False),
]


@pytest.mark.parametrize("theme", THEMES, ids=["light", "dark", "light-yellow-primary"])
def test_every_chip_meets_wcag_aa_contrast(theme):
    palette = cal.build_palette(theme.primary, theme.dark)
    for group in GROUPS:
        colors = cal.chip_colors(cal.group_accent(group, palette), theme)
        assert cal.contrast_ratio(colors["text"], colors["background"]) >= 4.5, (group, colors)
    assert cal.contrast_ratio(theme.on_primary, theme.primary) >= 4.5


@pytest.mark.parametrize("theme", THEMES, ids=["light", "dark", "light-yellow-primary"])
def test_control_borders_meet_3_to_1_contrast(theme):
    border = cal.control_border(theme)
    assert cal.contrast_ratio(border, theme.background) >= 3.0


def test_make_theme_detects_dark_mode_from_background():
    assert cal.make_theme(background="#0e1117").dark is True
    assert cal.make_theme(background="#ffffff").dark is False
    assert cal.make_theme(background="#ffffff", dark=True).dark is True


def test_readable_text_prefers_theme_text_when_it_passes_contrast():
    assert cal.readable_text("#ffffff", preferred="#31333f") == "#31333f"
    # Dark text on a dark background fails, so the helper falls back to white.
    assert cal.readable_text("#101010", preferred="#222222") == "#ffffff"


def test_theme_tokens_carry_colors_and_dark_flag():
    theme = cal.make_theme(primary="#123456", background="#f0f0f0", secondary_background="#ccddee", text="#222222", dark=False)
    tokens = cal.theme_tokens(theme)

    assert tokens["bg"] == "#f0f0f0"
    assert tokens["fg"] == "#222222"
    assert tokens["raised"] == "#ccddee"
    assert tokens["accent"] == "#123456"
    assert tokens["dark"] is False
    assert tokens["danger"] == cal.LIGHT_DANGER
    assert cal.theme_tokens(cal.make_theme(background="#0e1117", dark=True))["danger"] == cal.DARK_DANGER


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


def test_prepare_events_colors_without_mutating_input():
    theme = cal.make_theme(dark=False)
    source = [
        {"id": "a", "title": "A", "start": "2026-12-01T09:00:00", "allDay": False, "editable": True,
         "extendedProps": {"series_id": "s", "kind": "once", "group": "Ventas", "source": "scheduler"}},
        {"id": "b", "title": "B", "start": "2026-12-02", "allDay": True, "editable": False,
         "extendedProps": {"series_id": "t", "kind": "interval", "group": "", "source": "scravalink"}},
    ]
    snapshot = repr(source)

    prepared = cal.prepare_events(source, theme, editable=True)

    assert repr(source) == snapshot
    assert prepared[0]["backgroundColor"] and prepared[0]["borderColor"] and prepared[0]["textColor"]
    assert prepared[0]["editable"] is True
    assert prepared[1]["editable"] is False
    assert prepared[1]["start"] == "2026-12-02T00:00:00"


def test_prepare_events_disables_editing_when_widget_is_read_only():
    theme = cal.make_theme(dark=False)
    prepared = cal.prepare_events([{"id": "a", "title": "A", "start": _iso(), "extendedProps": {}}], theme, editable=False)
    assert prepared[0]["editable"] is False


def test_group_list_is_sorted_and_colored_per_group():
    theme = cal.make_theme(dark=False)
    events = [
        {"id": "1", "start": _iso(), "extendedProps": {"group": "Ventas"}},
        {"id": "2", "start": _iso(), "extendedProps": {"group": ""}},
        {"id": "3", "start": _iso(), "extendedProps": {"group": "Compras"}},
    ]
    groups = cal._group_list(events, theme)
    assert [g["name"] for g in groups] == ["", "Compras", "Ventas"]
    assert all(g["color"].startswith("#") for g in groups)


# ---------------------------------------------------------------------------
# Action payloads
# ---------------------------------------------------------------------------


def _move_payload(new_start: str, old_start: str = "2026-12-01T09:00:00", kind: str = "weekly") -> dict:
    return {
        "event_id": "ev-1",
        "series_id": "s-9",
        "kind": kind,
        "source": "scheduler",
        "title": "Compra",
        "group": "Compras",
        "old_start": old_start,
        "new_start": new_start,
        "extended_props": {"series_id": "s-9", "kind": kind, "group": "Compras", "source": "scheduler"},
        "mode": "series",
    }


def test_parse_move_payload_returns_moved_event():
    new_start = _iso(10)
    moved = cal.parse_move_payload(_move_payload(new_start))

    assert isinstance(moved, cal.MovedEvent)
    assert moved.event_id == "ev-1"
    assert moved.series_id == "s-9"
    assert moved.kind == "weekly"
    assert moved.old_start == datetime(2026, 12, 1, 9, 0)
    assert moved.new_start == datetime.fromisoformat(new_start)
    assert moved.extended_props["group"] == "Compras"


def test_parse_move_payload_ignores_moves_into_the_past():
    past = (datetime.now() - timedelta(days=1)).replace(microsecond=0).isoformat()
    assert cal.parse_move_payload(_move_payload(past)) is None


def test_parse_move_payload_rejects_incomplete_payloads():
    assert cal.parse_move_payload(None) is None
    assert cal.parse_move_payload({"new_start": _iso()}) is None
    assert cal.parse_move_payload({"event_id": "x", "new_start": _iso()}) is None


def test_parse_clicked_payload_returns_summary_dict():
    payload = {"id": "ev-2", "series_id": "s-2", "title": "Pago", "start": "2026-12-03T08:00:00", "kind": "once"}

    assert cal.parse_clicked_payload(payload) == {
        "id": "ev-2",
        "series_id": "s-2",
        "title": "Pago",
        "start": datetime(2026, 12, 3, 8, 0),
    }
    assert cal.parse_clicked_payload({"title": "sin id"}) is None


def test_parse_create_and_delete_and_range_payloads():
    assert cal.parse_create_payload({"start": "2026-12-03T09:15:00"}) == datetime(2026, 12, 3, 9, 15)
    assert cal.parse_create_payload({}) is None

    assert cal.parse_delete_payload({"series_id": "s-9", "event_id": "ev-1"}) == "s-9"
    assert cal.parse_delete_payload(None) is None

    assert cal.parse_range_payload({"view": "month", "start": "2026-12-01T00:00:00", "end": "2027-01-01T00:00:00"}) == (
        "month",
        datetime(2026, 12, 1),
        datetime(2027, 1, 1),
    )
    assert cal.parse_range_payload({"view": "month", "start": "x"}) is None


# ---------------------------------------------------------------------------
# Widget entry point
# ---------------------------------------------------------------------------


class _FakeComponent:
    """Stands in for the CCv2 mount callable: records kwargs and returns a canned result."""

    def __init__(self, result=None):
        self.result = result
        self.calls: list[dict] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


@pytest.fixture
def widget(monkeypatch):
    session: dict = {}
    fake_st = SimpleNamespace(
        session_state=session,
        get_option=lambda name: None,
        context=SimpleNamespace(theme=None),
    )
    monkeypatch.setattr(cal, "st", fake_st)
    component = _FakeComponent()
    monkeypatch.setattr(cal, "_CALENDAR_COMPONENT", component)
    return SimpleNamespace(session=session, component=component)


def _call(events=None, **kwargs):
    kwargs.setdefault("key", "cal")
    return cal.ScravaCalendar(events or [], **kwargs)


def test_widget_requires_key(widget):
    with pytest.raises(ValueError):
        cal.ScravaCalendar([], key="")


def test_widget_returns_defaults_without_gestures(widget):
    result = _call()

    assert isinstance(result, cal.CalendarResult)
    assert result.view == "month"
    assert result.range_start == datetime.combine(date.today().replace(day=1), datetime.min.time())
    assert result.moved is None and result.clicked is None
    assert result.confirmed is None and result.cancelled is False
    assert result.create is None and result.delete is None and result.undo is False


def test_widget_sends_events_theme_and_groups_as_data(widget):
    events = [{"id": "a", "title": "A", "start": "2026-12-01T09:00:00", "extendedProps": {"group": "Ventas", "kind": "once"}}]
    _call(events, view="week", pending_confirmation="Confirmar", revert_token=4, empty_message="Vacío")

    call = widget.component.calls[-1]
    data = call["data"]
    assert call["key"] == "cal"
    assert call["height"] == "content"
    assert data["view"] == "week"
    assert data["events"][0]["start"] == "2026-12-01T09:00:00"
    assert data["events"][0]["backgroundColor"]
    assert data["groups"][0]["name"] == "Ventas"
    assert data["pending_confirmation"] == "Confirmar"
    assert data["revert_token"] == 4
    assert data["emptyMessage"] == "Vacío"
    assert set(data["theme"]) >= {"bg", "fg", "raised", "accent", "on_accent", "danger", "control", "dark"}
    assert data["known_range"]["view"] == "week"


def test_widget_registers_callbacks_for_every_trigger(widget):
    _call()
    kwargs = widget.component.calls[-1]
    for name in cal._TRIGGERS:
        assert f"on_{name}_change" in kwargs


def test_widget_reports_a_move_and_remembers_nothing_else(widget):
    widget.component.result = {"move": cal_move_value()}
    result = _call()

    assert isinstance(result.moved, cal.MovedEvent)
    assert result.confirmed is None


def cal_move_value():
    return _move_payload(_iso(5))


def test_widget_reports_series_confirmation_and_cancel(widget):
    widget.component.result = {"confirm": _move_payload(_iso(5)), "cancel": {"event_id": "ev-1", "series_id": "s-9"}}
    result = _call()

    assert isinstance(result.confirmed, cal.MovedEvent)
    assert result.cancelled is True


def test_widget_reports_create_delete_click_and_undo(widget):
    widget.component.result = {
        "create": {"start": _iso(3)},
        "delete": {"series_id": "s-9", "event_id": "ev-1"},
        "click": {"id": "ev-1", "series_id": "s-9", "title": "Compra", "start": "2026-12-01T09:00:00"},
        "undo": True,
    }
    result = _call()

    assert result.create == datetime.fromisoformat(_iso(3))
    assert result.delete == "s-9"
    assert result.clicked["id"] == "ev-1"
    assert result.undo is True


def test_widget_remembers_view_and_range_from_range_trigger(widget):
    widget.component.result = {"range": {"view": "week", "start": "2026-11-30T00:00:00", "end": "2026-12-07T00:00:00"}}
    result = _call(view="month")

    assert result.view == "week"
    assert result.range_start == datetime(2026, 11, 30)
    assert result.range_end == datetime(2026, 12, 7)
    assert widget.session["cal_view"] == "week"

    # Sin disparador en el siguiente run, se usa lo recordado.
    widget.component.result = None
    again = _call(view="month")
    assert again.view == "week"
    assert again.range_start == datetime(2026, 11, 30)
    # El componente recibe la vista y el rango recordados (known_range); `view` es el argumento de la pagina.
    assert widget.component.calls[-1]["data"]["view"] == "month"
    assert widget.component.calls[-1]["data"]["known_range"]["view"] == "week"
    assert widget.component.calls[-1]["data"]["known_range"]["start"] == "2026-11-30T00:00:00"


def test_widget_ignores_deprecated_refresh_argument(widget):
    first = _call(refresh=0)
    second = _call(refresh=7)
    assert first.view == second.view
    assert widget.component.calls[-1]["key"] == "cal"


def test_widget_tolerates_attribute_style_results(widget):
    class Result:
        move = None
        click = None

    widget.component.result = Result()
    result = _call()
    assert result.moved is None and result.clicked is None
