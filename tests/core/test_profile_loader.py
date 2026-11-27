"""Tests for :mod:`scrava_core.profile`."""

from __future__ import annotations

from pathlib import Path

import pytest

import examples.profile_hello as hello_profile
import scrava_core.profile as profile_module
from scrava_core import runtime as runtime_module
from scrava_core.profile import (
    ProfileError,
    ProfileManifest,
    load_profile,
    profile_package_dir,
    resolve_profile_path,
    validate_profile,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

FAKE_MANIFEST_SOURCE = """\
from scrava_core.profile import ProfileManifest

PROFILE = ProfileManifest(
    id="{id}",
    name="Fake",
    core_version=">=0.14",
    page_packages=("fake.pages",),
    operation_packages=("fake.operations",),
    home_page="fake.home",
    enabled_integrations=(),
    module_packages=("fake.modules",),
    query_directory="queries",
    assets_directory="assets",
)
"""


def write_profile_package(tmp_path: Path, monkeypatch, name: str, source: str) -> Path:
    package = tmp_path / name
    package.mkdir()
    (package / "__init__.py").write_text(source, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    return package


def test_loads_the_example_profile():
    profile = load_profile("examples.profile_hello")

    assert profile.id == "hello"
    assert profile is hello_profile.PROFILE
    assert profile_package_dir("examples.profile_hello") == (
        REPO_ROOT / "examples" / "profile_hello"
    )


def test_loads_a_configured_package(tmp_path, monkeypatch):
    package = write_profile_package(
        tmp_path,
        monkeypatch,
        "fake_profile_loader",
        FAKE_MANIFEST_SOURCE.format(id="fake"),
    )

    profile = load_profile("fake_profile_loader")

    assert profile.id == "fake"
    assert profile.page_packages == ("fake.pages",)
    assert profile_package_dir("fake_profile_loader") == package


def test_supports_get_profile_factory(tmp_path, monkeypatch):
    source = (
        "from scrava_core.profile import ProfileManifest\n"
        "def get_profile():\n"
        "    return ProfileManifest(\n"
        "        id='factory',\n"
        "        name='Factory',\n"
        "        core_version='>=0.14',\n"
        "        page_packages=('factory.pages',),\n"
        "        operation_packages=('factory.operations',),\n"
        "        home_page='factory.home',\n"
        "        enabled_integrations=(),\n"
        "        module_packages=('factory.modules',),\n"
        "        query_directory='queries',\n"
        "        assets_directory='assets',\n"
        "    )\n"
    )
    write_profile_package(tmp_path, monkeypatch, "fake_factory_profile", source)

    assert load_profile("fake_factory_profile").id == "factory"


def test_missing_package_raises_profile_error():
    with pytest.raises(ProfileError, match="No se pudo importar"):
        load_profile("this_package_does_not_exist_for_scrava")


def test_package_without_manifest_raises_profile_error(tmp_path, monkeypatch):
    write_profile_package(tmp_path, monkeypatch, "fake_profile_no_manifest", "")

    with pytest.raises(ProfileError, match="PROFILE"):
        load_profile("fake_profile_no_manifest")


def test_invalid_manifest_raises_profile_error(tmp_path, monkeypatch):
    write_profile_package(
        tmp_path,
        monkeypatch,
        "fake_profile_invalid",
        "PROFILE = object()\n",
    )

    with pytest.raises(ProfileError, match="no es válido"):
        load_profile("fake_profile_invalid")


def test_validate_profile_rejects_bad_manifests():
    from dataclasses import replace

    with pytest.raises(ValueError, match="'id'"):
        validate_profile(replace(hello_profile.PROFILE, id=""))


def test_resolve_profile_path_absolute_and_fallback(tmp_path, monkeypatch):
    absolute = tmp_path / "elsewhere" / "logo.png"
    assert (
        resolve_profile_path(hello_profile.PROFILE, "examples.profile_hello", absolute)
        == absolute
    )

    monkeypatch.setenv(runtime_module.ENV_APP_ROOT, str(tmp_path))
    fallback = tmp_path / "custom_assets"
    fallback.mkdir()
    (fallback / "logo.png").write_text("", encoding="utf-8")

    resolved = resolve_profile_path(
        hello_profile.PROFILE, "examples.profile_hello", "custom_assets/logo.png"
    )
    assert resolved == fallback / "logo.png"


def test_manifest_is_the_core_dataclass():
    assert isinstance(hello_profile.PROFILE, ProfileManifest)
    assert profile_module.DEFAULT_PROFILE_PACKAGE
