"""Unit tests for :mod:`scrava_core.navigation`.

The tests pass a plain ``dict`` as session state, so no Streamlit runtime is
needed and no page module is imported.
"""

from __future__ import annotations

from scrava_core.navigation import (
    DEFAULT_PAGE_ID,
    LOGIN_SESSION_KEYS,
    clear_page_state,
    consume_login_transition,
    get_current_page,
    get_last_rendered_page,
    initialize_session,
    mark_login_transition,
    set_last_rendered_page,
    set_page,
)


def test_initialize_session_sets_defaults():
    state: dict = {}

    initialize_session(state)

    assert state["logged_in"] is False
    assert state["user_email"] is None
    assert state["user_role"] is None
    assert state["levelAccess"] is None
    assert state["hidden_pages"] == {}
    assert state["user_creation"] is False
    assert state["current_page_id"] == DEFAULT_PAGE_ID
    assert state["current_page"] == DEFAULT_PAGE_ID
    assert state["last_rendered_page"] is None


def test_initialize_session_preserves_existing_values():
    state = {
        "logged_in": True,
        "user_email": "user@example.com",
        "current_page": "legacy-page",
        "page_scoped": {"keep": False},
    }

    initialize_session(state)

    assert state["logged_in"] is True
    assert state["user_email"] == "user@example.com"
    assert state["current_page_id"] == "legacy-page"
    assert state["current_page"] == "legacy-page"
    assert state["page_scoped"] == {"keep": False}


def test_set_page_clears_page_scoped_state_and_keeps_login_keys():
    state = {
        "logged_in": True,
        "user_email": "user@example.com",
        "user_role": "Admin",
        "levelAccess": 100,
        "hidden_pages": {"secret": {}},
        "user_creation": False,
        "current_page_id": "old.page",
        "current_page": "old.page",
        "last_rendered_page": "old.page",
        "login_transition_pending": False,
        "table_data": [1, 2, 3],
        "edit_row": {"id": 7},
        "pk_index": 4,
    }

    set_page("new.page", state=state)

    assert state["current_page_id"] == "new.page"
    assert state["current_page"] == "new.page"
    assert state["last_rendered_page"] == "old.page"

    preserved = {
        "logged_in",
        "user_email",
        "user_role",
        "levelAccess",
        "hidden_pages",
        "user_creation",
        "last_rendered_page",
        "login_transition_pending",
    }
    for key in preserved:
        assert key in state
    assert LOGIN_SESSION_KEYS >= preserved

    assert "table_data" not in state
    assert "edit_row" not in state
    assert "pk_index" not in state


def test_set_page_keeps_page_state_when_page_does_not_change():
    state = {
        "current_page_id": "same.page",
        "table_data": [1, 2, 3],
        "edit_row": {"id": 7},
    }

    set_page("same.page", state=state)

    assert state["table_data"] == [1, 2, 3]
    assert state["edit_row"] == {"id": 7}
    assert state["current_page_id"] == "same.page"


def test_set_page_maps_legacy_titles_to_ids():
    state = {"current_page": "Old title", "table_data": "discard me"}

    set_page(
        "Presupuesto",
        state=state,
        title_to_id={"Presupuesto": "profile.presupuesto"},
    )

    assert state["current_page_id"] == "profile.presupuesto"
    assert state["current_page"] == "profile.presupuesto"
    assert "table_data" not in state


def test_set_page_uses_legacy_key_to_detect_changes():
    state = {"current_page": "Inicio", "table_data": "discard me"}

    set_page("Inicio", state=state)

    assert state["current_page_id"] == "Inicio"
    assert state["current_page"] == "Inicio"
    assert state["table_data"] == "discard me"


def test_clear_page_state_preserves_login_keys():
    state = {
        "logged_in": True,
        "current_page_id": "page.one",
        "current_page": "page.one",
        "temp": 1,
        "widget_value": "x",
    }

    clear_page_state(state)

    assert state == {
        "logged_in": True,
        "current_page_id": "page.one",
        "current_page": "page.one",
    }


def test_login_transition_is_marked_and_consumed_once():
    state: dict = {}

    assert consume_login_transition(state) is False

    mark_login_transition(state)
    assert state["login_transition_pending"] is True
    assert consume_login_transition(state) is True
    assert "login_transition_pending" not in state
    assert consume_login_transition(state) is False


def test_current_and_last_rendered_page_helpers():
    state: dict = {}

    assert get_current_page(state) == DEFAULT_PAGE_ID
    assert get_last_rendered_page(state) is None

    set_last_rendered_page("page.one", state=state)
    assert get_last_rendered_page(state) == "page.one"

    set_last_rendered_page(None, state=state)
    assert get_last_rendered_page(state) is None

    state["current_page_id"] = "page.two"
    assert get_current_page(state) == "page.two"

    del state["current_page_id"]
    state["current_page"] = "page.three"
    assert get_current_page(state) == "page.three"
