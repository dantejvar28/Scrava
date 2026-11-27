"""Registries of pages and operations discovered from packages.

The core never hard-codes the directory layout of a deployment. Pages and
operations advertise themselves through a ``PAGE_CONFIG`` or an
``OPERATION_CONFIG`` dictionary, and the registries in this package turn those
declarations into validated, ordered specifications.

Profiles should reach these helpers through :mod:`scrava_core.api` once they
are re-exported; internal callers can import the modules directly.
"""

from __future__ import annotations

from scrava_core.registry.operations import (
    OperationRegistryError,
    OperationSpec,
    discover_operations,
    discover_operations_from_modules,
    get_operation,
)
from scrava_core.registry.pages import (
    PageRegistryError,
    PageSpec,
    discover_page_modules,
    discover_pages,
    discover_pages_from_modules,
    pages_for_level,
    resolve_page_id,
)

__all__ = [
    "PageRegistryError",
    "PageSpec",
    "discover_page_modules",
    "discover_pages",
    "discover_pages_from_modules",
    "pages_for_level",
    "resolve_page_id",
    "OperationRegistryError",
    "OperationSpec",
    "discover_operations",
    "discover_operations_from_modules",
    "get_operation",
]
