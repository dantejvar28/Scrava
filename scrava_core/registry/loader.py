"""Page discovery for the application shell.

The core registry in :mod:`scrava_core.registry.pages` validates page
declarations and returns :class:`~scrava_core.registry.pages.PageSpec` objects.
The Streamlit shell, however, works with plain dictionaries. This module turns
the validated specs into the ``OrderedDict`` shape used by ``main.py`` and
``st.session_state.pages``.

The default package list contains the core pages and the core integrations
enabled for this deployment. Profiles extend it with their own packages, for
example ``("scrava_profile.pages",)``.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Mapping, Sequence

from scrava_core.registry import discover_pages as _discover_page_specs

__all__ = ["DEFAULT_PAGE_PACKAGES", "discover_pages"]

DEFAULT_PAGE_PACKAGES = (
    "scrava_core.pages",
    "scrava_core.integrations.netsuite.pages",
)


def discover_pages(
    package_names: Sequence[str] = DEFAULT_PAGE_PACKAGES,
    roles: Mapping[str, int] | None = None,
) -> "OrderedDict[str, dict]":
    """Return the pages declared by ``package_names`` keyed by page id.

    Each value keeps the historical shell shape: ``id``, ``title``,
    ``module``, ``visible`` (0/1), ``MinRolAccess``, ``priority``, ``group``
    and ``legacy_titles``.
    """
    specs = _discover_page_specs(package_names, roles=roles)

    pages: "OrderedDict[str, dict]" = OrderedDict()
    for page_id, spec in specs.items():
        pages[page_id] = {
            "id": page_id,
            "title": spec.title,
            "module": spec.module,
            "visible": 1 if spec.visible else 0,
            "MinRolAccess": spec.min_level,
            "priority": spec.priority,
            "group": spec.group,
            "legacy_titles": list(spec.legacy_titles),
        }

    return pages
