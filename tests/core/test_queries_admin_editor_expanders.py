"""The ScravaLink query editor keeps its expanders open across add/delete reruns.

Regression: adding a column called ``st.rerun()`` and the stateless "Columnas"
expander came back collapsed, so the user had to open it again for every column.
The scripts below reproduce the editor's pattern with the page's own helpers and
run under ``AppTest`` (no NetSuite or SQL Server connection).
"""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from scrava_core.integrations.netsuite.pages import queries_admin as page


def _editor_script():
    import streamlit as st

    from scrava_core.integrations.netsuite.pages import queries_admin as page

    st.session_state.setdefault("columns", [{"column": "SO.ID", "alias": "ID"}])
    with page._editor_expander("Columnas", page.TAB2_COLUMNS_EXPANDER_KEY):
        for i, _ in enumerate(st.session_state.columns):
            st.text_input(f"Nombre de la columna {i+1}", key=f"col_name_{i}")
        add_column = st.button("Agregar columna", key="tab2_add_column")
        delete_last = st.button("Eliminar última", key="tab2_delete_last")
        if add_column:
            st.session_state.columns = st.session_state.columns + [{"column": "", "alias": ""}]
            page._request_editor_expander_open(page.TAB2_COLUMNS_EXPANDER_KEY)
            st.rerun()
        if delete_last and len(st.session_state.columns) > 1:
            st.session_state.columns = st.session_state.columns[:-1]
            page._request_editor_expander_open(page.TAB2_COLUMNS_EXPANDER_KEY)
            st.rerun()
    with page._editor_expander("Joins", page.TAB2_JOINS_EXPANDER_KEY):
        st.caption("joins")


def _run_editor():
    at = AppTest.from_function(_editor_script)
    at.run()
    assert not at.exception
    return at


def _columns_expander(at):
    return next(e for e in at.expander if e.label == "Columnas")


def _open_columns(at):
    at.session_state[page.TAB2_COLUMNS_EXPANDER_KEY] = True
    at.run()
    assert not at.exception


def test_editor_expanders_start_collapsed_and_are_stateful():
    at = _run_editor()

    assert _columns_expander(at).proto.expanded is False
    assert at.session_state[page.TAB2_COLUMNS_EXPANDER_KEY] is False
    assert at.session_state[page.TAB2_JOINS_EXPANDER_KEY] is False


def test_adding_columns_keeps_the_columns_expander_open():
    at = _run_editor()
    _open_columns(at)

    for expected_count in (2, 3, 4):
        at.button(key="tab2_add_column").click().run()
        assert not at.exception
        assert len(at.session_state["columns"]) == expected_count
        assert len(at.text_input) == expected_count
        assert _columns_expander(at).proto.expanded is True
        assert at.session_state[page.TAB2_COLUMNS_EXPANDER_KEY] is True


def test_deleting_a_column_keeps_the_columns_expander_open():
    at = _run_editor()
    _open_columns(at)
    at.button(key="tab2_add_column").click().run()

    at.button(key="tab2_delete_last").click().run()

    assert not at.exception
    assert len(at.session_state["columns"]) == 1
    assert _columns_expander(at).proto.expanded is True


def test_adding_a_column_does_not_open_other_expanders():
    at = _run_editor()
    _open_columns(at)

    at.button(key="tab2_add_column").click().run()

    joins = next(e for e in at.expander if e.label == "Joins")
    assert joins.proto.expanded is False
    assert at.session_state[page.TAB2_JOINS_EXPANDER_KEY] is False


def test_a_collapsed_expander_stays_collapsed_on_unrelated_reruns():
    at = _run_editor()
    _open_columns(at)
    at.session_state[page.TAB2_COLUMNS_EXPANDER_KEY] = False
    at.run()

    at.run()

    assert _columns_expander(at).proto.expanded is False


def test_keep_open_flag_is_consumed_once():
    at = _run_editor()
    _open_columns(at)
    at.button(key="tab2_add_column").click().run()

    assert page._keep_open_flag_key(page.TAB2_COLUMNS_EXPANDER_KEY) not in at.session_state


def test_editor_expander_keys_are_unique():
    keys = {
        page.TAB2_COLUMNS_EXPANDER_KEY,
        page.TAB2_JOINS_EXPANDER_KEY,
        page.TAB2_CLAUSES_EXPANDER_KEY,
    }
    assert len(keys) == 3
