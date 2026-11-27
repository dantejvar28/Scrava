"""Ingestion recipes: SQLite recipe store and the v2 transform engine.

The store keeps recipe versions in ``<data_dir>/source_recipes.db`` and the
reference files in ``<data_dir>/references``. The transform package is pure
pandas and knows nothing about Streamlit or the database.
"""

from __future__ import annotations

from scrava_core.recipes import store, transform
from scrava_core.recipes.store import (
    SaveResult,
    delete_recipe,
    delete_reference,
    get_recipe,
    get_recipe_including_deleted,
    get_reference,
    get_version,
    list_history,
    list_references,
    restore_version,
    save_recipe,
    save_reference,
)

__all__ = [
    "store",
    "transform",
    "SaveResult",
    "delete_recipe",
    "delete_reference",
    "get_recipe",
    "get_recipe_including_deleted",
    "get_reference",
    "get_version",
    "list_history",
    "list_references",
    "restore_version",
    "save_recipe",
    "save_reference",
]
