"""Tests for :mod:`scrava_core.registry.pages`."""

from __future__ import annotations

from collections import OrderedDict
from types import ModuleType

import pytest

from scrava_core.registry import (
    PageRegistryError,
    PageSpec,
    discover_page_modules,
    discover_pages,
    discover_pages_from_modules,
    pages_for_level,
    resolve_page_id,
)

PAGE_PACKAGE = "tests.core.fixtures.pages"

ROLES = {
    "Admin": 100,
    "SectorHead": 75,
    "Analist": 70,
    "User": 1,
}


def page_module(
    name: str,
    config: dict | None = None,
    show: bool = True,
) -> ModuleType:
    module = ModuleType(name)
    if config is not None:
        module.PAGE_CONFIG = config
    if show:
        module.Show = lambda: None
    return module


@pytest.fixture(scope="module")
def registry() -> OrderedDict[str, PageSpec]:
    return discover_pages([PAGE_PACKAGE], roles=ROLES)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_discover_page_modules_filters_config_show_and_private_names():
    modules = discover_page_modules([PAGE_PACKAGE])
    names = {module.__name__ for module in modules}

    assert names == {
        f"{PAGE_PACKAGE}.board",
        f"{PAGE_PACKAGE}.budget",
        f"{PAGE_PACKAGE}.legacy_page",
    }


def test_discover_pages_indexes_modules_by_id(registry):
    assert isinstance(registry, OrderedDict)
    assert list(registry) == [
        "profile.board",
        "profile.presupuesto",
        "tests:core:fixtures:pages:legacy_page",
    ]


# ---------------------------------------------------------------------------
# Configuration flavours
# ---------------------------------------------------------------------------


def test_v2_config_is_mapped(registry):
    spec = registry["profile.presupuesto"]

    assert spec.title == "Presupuesto"
    assert spec.visible is True
    assert spec.min_role == "SectorHead"
    assert spec.min_level == 75
    assert spec.priority == 50
    assert spec.group == "Finanzas"
    assert spec.override is False
    assert spec.legacy_titles == ("Presupuestos",)
    assert spec.config["id"] == "profile.presupuesto"
    assert spec.module.__name__ == f"{PAGE_PACKAGE}.budget"


def test_legacy_config_synthesizes_id_and_level(registry):
    spec = registry["tests:core:fixtures:pages:legacy_page"]

    assert spec.title == "Legado"
    assert spec.visible is False
    assert spec.min_role is None
    assert spec.min_level == 90
    assert spec.priority == 100
    assert spec.group == ""


def test_visible_accepts_bool_and_integers(registry):
    assert registry["profile.board"].visible is True
    assert registry["profile.presupuesto"].visible is True
    assert registry["tests:core:fixtures:pages:legacy_page"].visible is False


def test_min_role_is_resolved_from_custom_roles():
    module = page_module(
        "fixture.custom",
        {"id": "fixture.custom", "title": "Custom", "min_role": "Reviewer"},
    )

    registry = discover_pages_from_modules([module], roles={"Reviewer": 42})

    assert registry["fixture.custom"].min_level == 42


def test_min_role_falls_back_to_core_roles():
    module = page_module(
        "fixture.default",
        {
            "id": "fixture.default",
            "title": "Default",
            "min_role": "SectorHead",
        },
    )

    registry = discover_pages_from_modules([module])

    assert registry["fixture.default"].min_level == 75


def test_unknown_role_raises():
    module = page_module(
        "fixture.ghost",
        {"id": "fixture.ghost", "title": "Ghost", "min_role": "Ghost"},
    )

    with pytest.raises(PageRegistryError, match="unknown role"):
        discover_pages_from_modules([module], roles=ROLES)


# ---------------------------------------------------------------------------
# Conflicts
# ---------------------------------------------------------------------------


def test_duplicate_id_raises():
    modules = [
        page_module("fixture.one", {"id": "shared", "title": "One"}),
        page_module("fixture.two", {"id": "shared", "title": "Two"}),
    ]

    with pytest.raises(PageRegistryError, match="Duplicate page id"):
        discover_pages_from_modules(modules)


def test_duplicate_title_raises_without_override():
    modules = [
        page_module("fixture.one", {"id": "fixture.one", "title": "Misma"}),
        page_module("fixture.two", {"id": "fixture.two", "title": "Misma"}),
    ]

    with pytest.raises(PageRegistryError, match="Duplicate page title"):
        discover_pages_from_modules(modules)


def test_override_page_wins_over_duplicate_title():
    modules = [
        page_module("core.home", {"id": "core.home", "title": "Inicio"}),
        page_module(
            "profile.home",
            {"id": "profile.home", "title": "Inicio", "override": True},
        ),
    ]

    registry = discover_pages_from_modules(modules)

    assert list(registry) == ["profile.home"]
    assert registry["profile.home"].override is True


def test_existing_override_keeps_its_page():
    modules = [
        page_module(
            "profile.home",
            {"id": "profile.home", "title": "Inicio", "override": True},
        ),
        page_module("legacy.home", {"id": "legacy.home", "title": "Inicio"}),
    ]

    registry = discover_pages_from_modules(modules)

    assert list(registry) == ["profile.home"]


def test_override_matches_legacy_titles():
    modules = [
        page_module("core.home", {"id": "core.home", "title": "Inicio"}),
        page_module(
            "profile.home",
            {
                "id": "profile.home",
                "title": "Inicio nuevo",
                "legacy_titles": ["Inicio"],
                "override": True,
            },
        ),
    ]

    registry = discover_pages_from_modules(modules)

    assert list(registry) == ["profile.home"]


# ---------------------------------------------------------------------------
# Ordering and queries
# ---------------------------------------------------------------------------


def test_registry_is_sorted_by_priority_then_title():
    modules = [
        page_module("fixture.zulu", {"id": "z", "title": "Zulu", "priority": 5}),
        page_module("fixture.alfa", {"id": "a", "title": "Alfa", "priority": 5}),
        page_module("fixture.first", {"id": "f", "title": "Primera", "priority": 1}),
    ]

    registry = discover_pages_from_modules(modules)

    assert list(registry) == ["f", "a", "z"]


def test_resolve_page_id_accepts_id_title_and_legacy_title(registry):
    assert resolve_page_id(registry, "profile.board") == "profile.board"
    assert resolve_page_id(registry, "Presupuesto") == "profile.presupuesto"
    assert resolve_page_id(registry, "Presupuestos") == "profile.presupuesto"
    assert resolve_page_id(registry, "Does not exist") is None


def test_resolve_page_id_accepts_loader_dict_registry():
    registry = {
        "profile.board": {
            "id": "profile.board",
            "title": "Inicio",
            "visible": 1,
            "MinRolAccess": 0,
        },
        "profile.presupuesto": {
            "id": "profile.presupuesto",
            "title": "Presupuesto",
            "visible": 1,
            "MinRolAccess": 75,
            "legacy_titles": ("Presupuestos",),
        },
    }

    assert resolve_page_id(registry, "profile.board") == "profile.board"
    assert resolve_page_id(registry, "Inicio") == "profile.board"
    assert resolve_page_id(registry, "Presupuesto") == "profile.presupuesto"
    assert resolve_page_id(registry, "Presupuestos") == "profile.presupuesto"
    assert resolve_page_id(registry, "No existe") is None
    assert [entry["id"] for entry in pages_for_level(registry, 75)] == [
        "profile.board",
        "profile.presupuesto",
    ]


def test_resolve_page_id_prefers_ids_over_titles():
    modules = [
        page_module("fixture.a", {"id": "fixture.a", "title": "Alpha"}),
        page_module("fixture.b", {"id": "fixture.b", "title": "fixture.a"}),
    ]

    registry = discover_pages_from_modules(modules)

    assert resolve_page_id(registry, "fixture.a") == "fixture.a"


def test_pages_for_level_filters_visibility_and_level(registry):
    assert [spec.id for spec in pages_for_level(registry, 70)] == ["profile.board"]
    assert [spec.id for spec in pages_for_level(registry, 75)] == [
        "profile.board",
        "profile.presupuesto",
    ]
    assert [spec.id for spec in pages_for_level(registry, 100)] == [
        "profile.board",
        "profile.presupuesto",
    ]


def test_pages_for_level_includes_default_level_pages():
    module = page_module("fixture.open", {"id": "fixture.open", "title": "Open"})
    registry = discover_pages_from_modules([module])

    assert [spec.id for spec in pages_for_level(registry, 0)] == ["fixture.open"]
