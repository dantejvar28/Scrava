"""Page discovery and validation for the Scrava core.

Pages are plain modules that declare a ``PAGE_CONFIG`` dictionary and expose a
callable ``Show``. Both the v2 configuration and the legacy one are accepted:

v2::

    PAGE_CONFIG = {
        "id": "profile.presupuesto",
        "title": "Presupuesto",
        "visible": 1,
        "min_role": "SectorHead",
        "priority": 50,
        "group": "Finanzas",
        "legacy_titles": ["Presupuestos"],
    }

legacy::

    PAGE_CONFIG = {
        "title": "Presupuesto",
        "visible": 0,
        "MinRolAccess": 75,
    }

The registry keeps a stable ``id`` per page so navigation state no longer
depends on a display title. Legacy titles remain resolvable through
:func:`resolve_page_id`.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections import OrderedDict
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any, Iterable, Mapping, Sequence

from scrava_core.config import DEFAULT_ROLES

__all__ = [
    "PageRegistryError",
    "PageSpec",
    "discover_page_modules",
    "discover_pages",
    "discover_pages_from_modules",
    "pages_for_level",
    "resolve_page_id",
]


class PageRegistryError(Exception):
    """Raised when page declarations are invalid or ambiguous."""


@dataclass(frozen=True)
class PageSpec:
    """Validated metadata for a single page."""

    id: str
    title: str
    visible: bool = True
    min_role: str | None = None
    min_level: int = 0
    priority: int = 999
    group: str = ""
    module: ModuleType | None = None
    config: dict[str, Any] = field(default_factory=dict)
    override: bool = False
    legacy_titles: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Package discovery
# ---------------------------------------------------------------------------


def discover_page_modules(
    package_names: Sequence[str],
) -> list[ModuleType]:
    """Return page modules found in ``package_names``.

    Packages are imported so their search path is available to
    :func:`pkgutil.iter_modules`. Modules whose filename starts with ``_`` are
    ignored, as are modules that do not declare ``PAGE_CONFIG`` or do not
    expose a callable ``Show``.
    """
    modules: list[ModuleType] = []
    seen: set[str] = set()

    for package_name in package_names:
        package = _import_package(package_name)
        package_path = getattr(package, "__path__", None)
        if package_path is None:
            raise PageRegistryError(
                f"'{package_name}' is not a package and cannot contain pages"
            )

        prefix = f"{package_name}."
        for info in pkgutil.iter_modules(package_path, prefix=prefix):
            leaf = info.name.rsplit(".", 1)[-1]
            if leaf.startswith("_"):
                continue

            module = _import_module(info.name, package_name)
            if module.__name__ in seen:
                continue
            seen.add(module.__name__)

            if not isinstance(getattr(module, "PAGE_CONFIG", None), dict):
                continue
            if not callable(getattr(module, "Show", None)):
                continue

            modules.append(module)

    return modules


def _import_package(package_name: str) -> ModuleType:
    try:
        return importlib.import_module(package_name)
    except ModuleNotFoundError as exc:
        raise PageRegistryError(
            f"Cannot import page package '{package_name}': {exc}"
        ) from exc


def _import_module(module_name: str, package_name: str) -> ModuleType:
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise PageRegistryError(
            f"Cannot import page module '{module_name}' from package "
            f"'{package_name}': {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Spec construction
# ---------------------------------------------------------------------------


def discover_pages(
    package_names: Sequence[str],
    roles: Mapping[str, int] | None = None,
) -> "OrderedDict[str, PageSpec]":
    """Discover pages declared by ``package_names`` and index them by id."""
    return discover_pages_from_modules(
        discover_page_modules(package_names), roles=roles
    )


def discover_pages_from_modules(
    modules: Iterable[ModuleType],
    roles: Mapping[str, int] | None = None,
) -> "OrderedDict[str, PageSpec]":
    """Build the page registry from already imported modules.

    ``roles`` maps role names to access levels, usually loaded from
    ``scrava.toml``. When omitted the core defaults are used. Unknown role
    names raise :class:`PageRegistryError`.
    """
    role_levels = dict(DEFAULT_ROLES if roles is None else roles)
    registry: "OrderedDict[str, PageSpec]" = OrderedDict()

    for module in modules:
        config = getattr(module, "PAGE_CONFIG", None)
        if not isinstance(config, dict):
            continue
        if not callable(getattr(module, "Show", None)):
            continue

        spec = _build_spec(module, config, role_levels)

        if spec.id in registry:
            other = registry[spec.id]
            raise PageRegistryError(
                f"Duplicate page id '{spec.id}' declared by "
                f"'{_module_name(other.module)}' and "
                f"'{_module_name(spec.module)}'"
            )

        conflicts = [
            page for page in registry.values() if _aliases(page) & _aliases(spec)
        ]
        if conflicts:
            registry = _apply_override(registry, spec, conflicts)
            continue

        registry[spec.id] = spec

    return OrderedDict(
        sorted(registry.items(), key=lambda item: (item[1].priority, item[1].title))
    )


def _apply_override(
    registry: "OrderedDict[str, PageSpec]",
    spec: PageSpec,
    conflicts: list[PageSpec],
) -> "OrderedDict[str, PageSpec]":
    if spec.override:
        conflict_ids = {page.id for page in conflicts}
        registry = OrderedDict(
            (key, value)
            for key, value in registry.items()
            if key not in conflict_ids
        )
        registry[spec.id] = spec
        return registry

    if any(page.override for page in conflicts):
        # The existing declaration explicitly replaces this one: keep it.
        return registry

    titles = ", ".join(repr(page.title) for page in conflicts)
    raise PageRegistryError(
        f"Duplicate page title {spec.title!r} declared by "
        f"'{_module_name(spec.module)}' conflicts with {titles}; set "
        "override=True on the replacement page"
    )


def _build_spec(
    module: ModuleType,
    config: dict[str, Any],
    roles: Mapping[str, int],
) -> PageSpec:
    where = _module_name(module)
    page_id = config.get("id")
    if page_id is None:
        page_id = module.__name__.replace(".", ":")
    elif not isinstance(page_id, str) or not page_id.strip():
        raise PageRegistryError(
            f"Page module '{where}' declares an invalid PAGE_CONFIG id: "
            f"{page_id!r}"
        )

    title = config.get("title") or page_id
    if not isinstance(title, str) or not title.strip():
        raise PageRegistryError(
            f"Page module '{where}' declares an invalid PAGE_CONFIG title: "
            f"{title!r}"
        )

    visible = _flag(config.get("visible", True), "visible", where)
    override = _flag(config.get("override", False), "override", where)
    priority = _integer(config.get("priority", 999), "priority", where)
    group = config.get("group", "")
    if group is None:
        group = ""
    if not isinstance(group, str):
        raise PageRegistryError(
            f"Page module '{where}' declares an invalid PAGE_CONFIG group: "
            f"{group!r}"
        )

    min_role = config.get("min_role")
    if min_role is not None:
        if not isinstance(min_role, str) or not min_role.strip():
            raise PageRegistryError(
                f"Page module '{where}' declares an invalid PAGE_CONFIG "
                f"min_role: {min_role!r}"
            )
        if min_role not in roles:
            raise PageRegistryError(
                f"Page module '{where}' uses unknown role {min_role!r}; "
                f"known roles: {sorted(roles)}"
            )
        min_level = roles[min_role]
    else:
        min_level = _integer(
            config.get("MinRolAccess", 0), "MinRolAccess", where
        )

    return PageSpec(
        id=page_id,
        title=title,
        visible=visible,
        min_role=min_role,
        min_level=min_level,
        priority=priority,
        group=group,
        module=module,
        config=dict(config),
        override=override,
        legacy_titles=_titles(config.get("legacy_titles"), where),
    )


def _flag(value: Any, key: str, where: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise PageRegistryError(
        f"Page module '{where}' declares an invalid PAGE_CONFIG {key}: "
        f"{value!r} (expected a boolean or 0/1)"
    )


def _integer(value: Any, key: str, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PageRegistryError(
            f"Page module '{where}' declares an invalid PAGE_CONFIG {key}: "
            f"{value!r} (expected an integer)"
        )
    return value


def _titles(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        values: Sequence[Any] = (value,)
    elif isinstance(value, (list, tuple, set, frozenset)):
        values = tuple(value)
    else:
        raise PageRegistryError(
            f"Page module '{where}' declares invalid legacy_titles: {value!r}"
        )

    titles: list[str] = []
    for title in values:
        if not isinstance(title, str) or not title.strip():
            raise PageRegistryError(
                f"Page module '{where}' declares invalid legacy_titles: "
                f"{value!r}"
            )
        titles.append(title)
    return tuple(titles)


def _aliases(spec: PageSpec) -> set[str]:
    return {spec.title, *spec.legacy_titles}


def _module_name(module: ModuleType | None) -> str:
    return module.__name__ if module is not None else "<unknown>"


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def _entry_title(entry: PageSpec | Mapping[str, Any]) -> str | None:
    if isinstance(entry, Mapping):
        title = entry.get("title")
        return None if title is None else str(title)
    return entry.title


def _entry_legacy_titles(entry: PageSpec | Mapping[str, Any]) -> tuple[str, ...]:
    if isinstance(entry, Mapping):
        values = entry.get("legacy_titles") or ()
    else:
        values = entry.legacy_titles
    if isinstance(values, str):
        return (values,)
    return tuple(str(value) for value in values)


def _entry_visible(entry: PageSpec | Mapping[str, Any]) -> bool:
    if isinstance(entry, Mapping):
        return bool(entry.get("visible", 0))
    return bool(entry.visible)


def _entry_min_level(entry: PageSpec | Mapping[str, Any]) -> int:
    if isinstance(entry, Mapping):
        return int(entry.get("MinRolAccess", entry.get("min_level", 0)) or 0)
    return int(entry.min_level)


def _entry_id(entry: PageSpec | Mapping[str, Any], fallback: str) -> str:
    if isinstance(entry, Mapping):
        value = entry.get("id", fallback)
    else:
        value = entry.id
    return str(value)


def resolve_page_id(
    registry: Mapping[str, PageSpec | Mapping[str, Any]],
    value: str,
) -> str | None:
    """Resolve an id, title or legacy title to the current page id.

    Accepts both the core ``PageSpec`` registry and the dict-based registry
    returned by ``scrava_core.registry.loader`` used by ``main.py``.
    """
    if value in registry:
        return value

    for key, entry in registry.items():
        if _entry_title(entry) == value:
            return _entry_id(entry, str(key))

    for key, entry in registry.items():
        if value in _entry_legacy_titles(entry):
            return _entry_id(entry, str(key))

    return None


def pages_for_level(
    registry: Mapping[str, PageSpec | Mapping[str, Any]],
    level: int,
) -> list[PageSpec | Mapping[str, Any]]:
    """Return visible pages available at ``level``, in registry order.

    Accepts both ``PageSpec`` values and the dict-based registry returned by
    ``scrava_core.registry.loader``.
    """
    return [
        entry
        for entry in registry.values()
        if _entry_visible(entry) and _entry_min_level(entry) <= level
    ]
