"""Profile manifest loading for Scrava deployments.

A deployment profile is a Python package that contributes pages, operations,
business modules, SQL and assets. The core only needs the package name, which
lives in ``[app].profile_package`` (``scrava_profile`` unless configured
otherwise), and the declarative manifest it exposes as :data:`PROFILE` or
through a ``get_profile()`` callable.

The manifest is plain data, so importing it has no Streamlit, database or
business side effects. The profile package is imported lazily by
:func:`load_profile`; this module never imports a concrete profile at import
time, which keeps the core/profile boundary one-way.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from scrava_core.config import AppConfig
from scrava_core.runtime import resolve_runtime

__all__ = [
    "DEFAULT_PROFILE_PACKAGE",
    "ProfileError",
    "ProfileManifest",
    "load_profile",
    "profile_package_dir",
    "resolve_profile_path",
    "validate_profile",
]

DEFAULT_PROFILE_PACKAGE = "scrava_profile"


class ProfileError(Exception):
    """Raised when the configured profile package cannot be loaded or is invalid."""


@dataclass(frozen=True)
class ProfileManifest:
    """Static description of a Scrava deployment profile.

    Attributes:
        id: Stable, unique profile identifier (for example ``"default"``).
        name: Human readable name shown in logs and diagnostics.
        core_version: PEP 440 style range the profile supports.
        page_packages: Packages the page registry scans for ``PAGE_CONFIG``.
        operation_packages: Packages the operation registry scans.
        home_page: Page id used as the landing page.
        enabled_integrations: Integration names the deployment turns on.
        module_packages: Packages holding profile business modules.
        query_directory: Directory name containing profile SQL, relative to
            the deployment root or the profile package.
        assets_directory: Directory name containing profile assets, relative
            to the deployment root or the profile package.
    """

    id: str
    name: str
    core_version: str
    page_packages: tuple[str, ...]
    operation_packages: tuple[str, ...]
    home_page: str
    enabled_integrations: tuple[str, ...]
    module_packages: tuple[str, ...]
    query_directory: str
    assets_directory: str


def _require_non_empty(value: str, field: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"Profile field '{field}' must be a string, got {type(value).__name__}.")
    if not value.strip():
        raise ValueError(f"Profile field '{field}' must not be empty.")


def _require_package_tuple(values: Iterable[str], field: str) -> None:
    if not isinstance(values, tuple):
        raise ValueError(
            f"Profile field '{field}' must be a tuple of package names, "
            f"got {type(values).__name__}."
        )
    for index, package in enumerate(values):
        if not isinstance(package, str):
            raise ValueError(
                f"Profile field '{field}[{index}]' must be a string package name, "
                f"got {type(package).__name__}."
            )
        if not package.strip():
            raise ValueError(f"Profile field '{field}[{index}]' must not be empty.")


def validate_profile(profile: ProfileManifest) -> None:
    """Validate a profile manifest, raising :class:`ValueError` when invalid.

    The checks are intentionally shallow: they catch typos and wrong types at
    startup without importing the packages being declared.
    """
    if not isinstance(profile, ProfileManifest):
        raise ValueError(
            "validate_profile expects a ProfileManifest instance, "
            f"got {type(profile).__name__}."
        )

    _require_non_empty(profile.id, "id")
    _require_non_empty(profile.name, "name")
    _require_non_empty(profile.core_version, "core_version")
    _require_non_empty(profile.home_page, "home_page")

    _require_package_tuple(profile.page_packages, "page_packages")
    _require_package_tuple(profile.operation_packages, "operation_packages")
    _require_package_tuple(profile.module_packages, "module_packages")
    _require_package_tuple(profile.enabled_integrations, "enabled_integrations")

    _require_non_empty(profile.query_directory, "query_directory")
    _require_non_empty(profile.assets_directory, "assets_directory")


def _package_name(config: AppConfig | str | None) -> str:
    """Return the configured profile package name, falling back to the default."""
    if config is None:
        return DEFAULT_PROFILE_PACKAGE
    if isinstance(config, str):
        return config.strip() or DEFAULT_PROFILE_PACKAGE
    return (config.profile_package or "").strip() or DEFAULT_PROFILE_PACKAGE


def _import_profile_package(package_name: str):
    try:
        return importlib.import_module(package_name)
    except ImportError as exc:
        raise ProfileError(
            f"No se pudo importar el paquete de perfil '{package_name}'. "
            "Verificá la clave 'profile_package' en la sección [app] de "
            "config/scrava.toml y que el paquete esté en el PYTHONPATH."
        ) from exc


def load_profile(config: AppConfig | str | None = None) -> ProfileManifest:
    """Load and validate the profile manifest declared by the deployment.

    The package is taken from ``config.profile_package`` (which defaults to
    ``scrava_profile``). It must expose either a module-level ``PROFILE`` or a
    ``get_profile()`` callable returning a :class:`ProfileManifest`.

    Raises:
        ProfileError: When the package is missing, exposes no manifest or
            declares an invalid one.
    """
    package_name = _package_name(config)
    module = _import_profile_package(package_name)

    profile = getattr(module, "PROFILE", None)
    if profile is None:
        factory = getattr(module, "get_profile", None)
        if callable(factory):
            try:
                profile = factory()
            except Exception as exc:  # pragma: no cover - defensive
                raise ProfileError(
                    f"El perfil '{package_name}' falló al ejecutar get_profile(): {exc}"
                ) from exc
        else:
            raise ProfileError(
                f"El paquete de perfil '{package_name}' debe exponer un "
                "objeto PROFILE o una función get_profile()."
            )

    try:
        validate_profile(profile)
    except ValueError as exc:
        raise ProfileError(
            f"El perfil '{package_name}' no es válido: {exc}"
        ) from exc

    return profile


def profile_package_dir(package_name: str = DEFAULT_PROFILE_PACKAGE) -> Path:
    """Return the directory that contains the profile package.

    The path comes from the imported module, so editable checkouts and
    installed distributions resolve consistently. Raises :class:`ProfileError`
    when the package cannot be imported or has no filesystem location.
    """
    module = _import_profile_package(_package_name(package_name))

    module_file = getattr(module, "__file__", None)
    if module_file:
        return Path(module_file).resolve().parent

    module_path = getattr(module, "__path__", None)
    if module_path:
        return Path(next(iter(module_path))).resolve()

    raise ProfileError(
        f"El paquete de perfil '{package_name}' no tiene una ubicación en disco."
    )


def resolve_profile_path(
    profile: ProfileManifest,
    package_name: str,
    relative_path: str | Path,
) -> Path:
    """Resolve a profile asset or query path against the deployment.

    Relative paths are looked up inside the profile package first and then
    under the runtime app root, so deployments that keep assets at the root
    keep working. Absolute paths are returned unchanged.

    Args:
        profile: Manifest declaring the directory layout (used for context).
        package_name: Importable profile package name.
        relative_path: Path such as ``assets/LogoScrava.png`` or ``queries``.
    """
    path = Path(relative_path).expanduser()
    if path.is_absolute():
        return path

    try:
        package_candidate = profile_package_dir(package_name) / path
    except ProfileError:
        package_candidate = None

    if package_candidate is not None and package_candidate.exists():
        return package_candidate

    app_candidate = resolve_runtime().app_root / path
    if app_candidate.exists():
        return app_candidate

    if package_candidate is not None:
        return package_candidate
    return app_candidate
