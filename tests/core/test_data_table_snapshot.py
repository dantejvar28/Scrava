"""Regression tests for DataTable browser snapshots."""

from __future__ import annotations

import pandas as pd

from scrava_core.ui.widgets.data_table import DataTable


def _table() -> DataTable:
    return DataTable(pd.DataFrame({"A": [1, 2], "B": [10, 20]}))


def test_apply_snapshot_updates_rows():
    table = _table()

    table._apply_snapshot(
        {"updated": [{"idx": 1, "record": {"A": 5, "B": 50}}]}
    )

    assert table.data.to_dict("records") == [
        {"A": 1, "B": 10},
        {"A": 5, "B": 50},
    ]


def test_apply_snapshot_appends_rows():
    table = _table()

    table._apply_snapshot({"added": [{"A": 3, "B": 30}]})

    assert table.data.to_dict("records") == [
        {"A": 1, "B": 10},
        {"A": 2, "B": 20},
        {"A": 3, "B": 30},
    ]


def test_apply_snapshot_deletes_rows():
    table = _table()

    table._apply_snapshot({"deleted": [0]})

    assert table.data.to_dict("records") == [{"A": 2, "B": 20}]
