"""Unit tests for the core UI widgets.

The widgets live in :mod:`scrava_core.ui.widgets`; pages and modules import them
from that package or from the individual submodules.
"""

from __future__ import annotations

from pathlib import Path

import scrava_core.ui.widgets as widgets
from scrava_core.ui.widgets.ConfirmDialog import ConfirmDialog as SubmoduleConfirmDialog
from scrava_core.ui.widgets.Kpicard import Kpicard as SubmoduleKpicard
from scrava_core.ui.widgets.LoadingSpinner import LoadingSpinner as SubmoduleLoadingSpinner
from scrava_core.ui.widgets.data_table import DataTable as SubmoduleDataTable

WIDGETS_DIR = Path(widgets.__file__).resolve().parent

COLUMN_CLASSES = (
    "GenericColumn",
    "TextColumn",
    "NumberColumn",
    "CheckboxColumn",
    "SelectBoxColumn",
    "MultiselectColumn",
    "DateTimeColumn",
    "DateColumn",
    "TimeColumn",
    "LinkColumn",
    "ButtonColumn",
    "ProgressColumn",
)


def test_core_widgets_package_exports_widget_classes():
    assert widgets.Kpicard is not None
    assert widgets.LoadingSpinner is not None
    assert widgets.ConfirmDialog is not None
    assert widgets.DataTable is not None


def test_core_widgets_package_exports_column_classes():
    for name in COLUMN_CLASSES:
        assert hasattr(widgets, name), f"missing column class: {name}"
        assert name in widgets.__all__


def test_widget_classes_are_declared_in_the_package_all():
    for name in ("Kpicard", "LoadingSpinner", "DataTable", "ConfirmDialog"):
        assert name in widgets.__all__, name


def test_scrava_calendar_is_exported_from_the_package():
    for name in ("ScravaCalendar", "CalendarResult", "MovedEvent"):
        assert hasattr(widgets, name), f"missing export: {name}"
        assert name in widgets.__all__, name
    assert callable(widgets.ScravaCalendar)


def test_submodules_expose_the_same_objects_as_the_package():
    assert SubmoduleKpicard is widgets.Kpicard
    assert SubmoduleLoadingSpinner is widgets.LoadingSpinner
    assert SubmoduleDataTable is widgets.DataTable
    assert SubmoduleConfirmDialog is widgets.ConfirmDialog


def test_data_table_files_live_next_to_core_module():
    files_dir = WIDGETS_DIR / "data_table_files"
    assert files_dir.is_dir()
    for asset in ("table.html", "table.css", "table.js"):
        assert (files_dir / asset).is_file(), f"missing asset: {asset}"
