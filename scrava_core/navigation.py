"""Session navigation helpers shared by every Scrava deployment.

Pages used to be addressed by their display title, which made two pages with
the same title collide. Navigation now stores a stable ``current_page_id`` and
keeps the legacy ``current_page`` key as an alias so sessions created by older
versions keep working.

The functions in this module are deliberately Streamlit-agnostic:

* :func:`get_state` returns ``streamlit.session_state`` lazily, so importing
  the module never touches Streamlit and has no side effects.
* Every public helper accepts an optional ``state`` mapping. Tests and tools
  can therefore pass a plain ``dict`` instead of a real Streamlit session.

Only login/session keys survive a page change. Everything else is considered
page-scoped state and is discarded by :func:`set_page` and
:func:`clear_page_state`.
"""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping

__all__ = [
    "LOGIN_SESSION_KEYS",
    "DEFAULT_PAGE_ID",
    "get_state",
    "set_page",
    "get_current_page",
    "get_last_rendered_page",
    "set_last_rendered_page",
    "clear_page_state",
    "mark_login_transition",
    "consume_login_transition",
    "initialize_session",
]

#: Keys that belong to the session itself and must survive a page change.
LOGIN_SESSION_KEYS: set[str] = {
    "logged_in",
    "user_email",
    "user_role",
    "levelAccess",
    "hidden_pages",
    "user_creation",
    "current_page_id",
    "current_page",
    "last_rendered_page",
    "login_transition_pending",
}

#: Landing page used before the profile declares a different starting page.
#: Kept as ``Inicio`` so sessions migrated from the title-based navigation
#: still resolve to the same page.
DEFAULT_PAGE_ID = "Inicio"

_State = MutableMapping[str, Any]


def get_state() -> _State:
    """Return the active Streamlit session state.

    Streamlit is imported inside the function on purpose: importing
    :mod:`scrava_core.navigation` must not create a Streamlit runtime or read
    ``session_state`` at import time.
    """
    import streamlit as st

    return st.session_state


def _resolve_state(state: _State | None) -> _State:
    return get_state() if state is None else state


def _resolve_page_id(
    page: str,
    title_to_id: Mapping[str, str] | None,
) -> str:
    """Map a legacy title to its stable page id when a mapping is provided."""
    page_value = str(page)
    if title_to_id is not None:
        mapped = title_to_id.get(page_value)
        if mapped is not None:
            return str(mapped)
    return page_value


def _current_page_key(state: _State) -> str | None:
    """Return the best available current page value.

    New sessions store ``current_page_id``. Sessions created before the
    migration only have ``current_page``, which is why it is read as a
    fallback.
    """
    current_id = state.get("current_page_id")
    if current_id:
        return str(current_id)
    current = state.get("current_page")
    if current:
        return str(current)
    return None


def set_page(
    page_id: str,
    state: _State | None = None,
    title_to_id: Mapping[str, str] | None = None,
) -> None:
    """Navigate to ``page_id`` and discard page-scoped session state.

    ``page_id`` may also be a legacy display title when ``title_to_id`` maps
    it to a stable id. The legacy ``current_page`` key is kept in sync with
    the resolved id for compatibility with code that still reads it.
    """
    session = _resolve_state(state)
    target = _resolve_page_id(page_id, title_to_id)

    if _current_page_key(session) != target:
        clear_page_state(session)

    session["current_page_id"] = target
    session["current_page"] = target


def get_current_page(state: _State | None = None) -> str:
    """Return the active page id, falling back to :data:`DEFAULT_PAGE_ID`."""
    session = _resolve_state(state)
    return _current_page_key(session) or DEFAULT_PAGE_ID


def get_last_rendered_page(state: _State | None = None) -> str | None:
    """Return the page rendered on the previous run, if any."""
    session = _resolve_state(state)
    value = session.get("last_rendered_page")
    return None if value is None else str(value)


def set_last_rendered_page(page_id: str | None, state: _State | None = None) -> None:
    """Record the page rendered on the previous run."""
    session = _resolve_state(state)
    session["last_rendered_page"] = None if page_id is None else str(page_id)


def clear_page_state(state: _State | None = None) -> None:
    """Delete page-scoped keys while preserving :data:`LOGIN_SESSION_KEYS`."""
    session = _resolve_state(state)
    for key in list(session.keys()):
        if key not in LOGIN_SESSION_KEYS:
            del session[key]


def mark_login_transition(state: _State | None = None) -> None:
    """Flag that the next render follows a successful login."""
    session = _resolve_state(state)
    session["login_transition_pending"] = True


def consume_login_transition(state: _State | None = None) -> bool:
    """Return and clear the pending-login flag."""
    session = _resolve_state(state)
    return bool(session.pop("login_transition_pending", False))


def initialize_session(state: _State | None = None) -> None:
    """Populate missing session defaults without overwriting existing values.

    A session created by the old title-based navigation only has
    ``current_page``. In that case its value seeds ``current_page_id`` so the
    user stays on the same page after the upgrade.
    """
    session = _resolve_state(state)

    session.setdefault("logged_in", False)
    session.setdefault("user_email", None)
    session.setdefault("user_role", None)
    session.setdefault("levelAccess", None)
    session.setdefault("hidden_pages", {})
    session.setdefault("user_creation", False)

    legacy_page = session.get("current_page")
    session.setdefault("current_page_id", legacy_page or DEFAULT_PAGE_ID)
    session.setdefault("current_page", session["current_page_id"])
    session.setdefault("last_rendered_page", None)
