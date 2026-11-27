"""Operation discovery for the Scrava core.

Operations are modules with a callable ``main`` (or ``run``) that the scheduler
can execute. A module may describe itself with an ``OPERATION_CONFIG``
dictionary; otherwise its filename stem becomes the id and its module name the
display name.

Example::

    OPERATION_CONFIG = {
        "id": "profile.completo",
        "name": "Bench Completo",
        "description": "Extracción completa del bench",
        "timeout_minutes": 180,
        "singleton": True,
    }

    def main():
        ...

Two discovery strategies are available:

* :func:`discover_operation_specs` parses ``.py`` files with :mod:`ast` and
  never imports the operation modules. This is what the scheduler uses, because
  importing an operation can connect to SQL Server, start Selenium or trigger a
  scrape.
* :func:`discover_operations` imports the modules and is kept for tests and
  backward compatibility.

Discovery walks packages with :func:`pkgutil.iter_modules`, so the core does
not need to know the directory layout of a profile.
"""

from __future__ import annotations

import ast
import importlib
import pkgutil
from dataclasses import dataclass, field
from importlib.machinery import PathFinder
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "OperationRegistryError",
    "OperationSpec",
    "discover_operation_specs",
    "discover_operations",
    "discover_operations_from_modules",
    "get_operation",
]


class OperationRegistryError(Exception):
    """Raised when operation declarations are invalid or ambiguous."""


@dataclass(frozen=True)
class OperationSpec:
    """Validated metadata for a single schedulable operation."""

    id: str
    name: str = ""
    description: str = ""
    module: ModuleType | None = None
    timeout_minutes: int | None = None
    singleton: bool = False
    config: dict[str, Any] = field(default_factory=dict)
    module_name: str = ""
    entrypoint: str = "main"
    path: str = ""
    package: str = ""


@dataclass(frozen=True)
class _ConfigMetadata:
    """Normalized values read from an ``OPERATION_CONFIG`` mapping."""

    id: str
    name: str
    description: str
    timeout_minutes: int | None
    singleton: bool
    config: dict[str, Any]


# ---------------------------------------------------------------------------
# AST-based discovery (no module imports)
# ---------------------------------------------------------------------------


def discover_operation_specs(
    package_names: Sequence[str],
) -> dict[str, OperationSpec]:
    """Discover operations by parsing their source, indexed by id.

    Only the package itself is imported (to obtain ``__path__``); operation
    modules are read with :func:`ast.parse` and never imported, so discovery
    has no side effects. Legacy scripts without ``main``/``run`` are still
    included with ``entrypoint == "module"`` so they can be executed with
    ``python -m <module_name>``.
    """
    registry: dict[str, OperationSpec] = {}

    for package_name in package_names:
        try:
            package = importlib.import_module(package_name)
        except ModuleNotFoundError as exc:
            raise OperationRegistryError(
                f"Cannot import operation package '{package_name}': {exc}"
            ) from exc

        package_path = getattr(package, "__path__", None)
        if package_path is None:
            raise OperationRegistryError(
                f"'{package_name}' is not a package and cannot contain "
                "operations"
            )

        prefix = f"{package_name}."
        for info in pkgutil.iter_modules(package_path, prefix=prefix):
            stem = info.name.rsplit(".", 1)[-1]
            if stem.startswith("_"):
                continue

            module_spec = PathFinder.find_spec(stem, package_path)
            if module_spec is None:
                continue

            # Sub-packages are not schedulable by themselves.
            if module_spec.submodule_search_locations is not None:
                continue

            origin = module_spec.origin
            if not origin or not origin.endswith(".py"):
                continue

            spec = _spec_from_file(package_name, stem, Path(origin))

            if spec.id in registry:
                other = registry[spec.id]
                raise OperationRegistryError(
                    f"Duplicate operation id '{spec.id}' declared by "
                    f"'{other.path}' and '{spec.path}'"
                )

            registry[spec.id] = spec

    return registry


def _spec_from_file(
    package_name: str,
    stem: str,
    path: Path,
) -> OperationSpec:
    module_name = f"{package_name}.{stem}"

    try:
        source = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError) as exc:
        raise OperationRegistryError(
            f"Cannot parse operation module '{module_name}': {exc}"
        ) from exc

    config_node = None
    entrypoint: str | None = None

    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "OPERATION_CONFIG":
                    config_node = node.value
        elif isinstance(node, ast.AnnAssign):
            if (
                isinstance(node.target, ast.Name)
                and node.target.id == "OPERATION_CONFIG"
            ):
                config_node = node.value
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "main":
                entrypoint = "main"
            elif node.name == "run" and entrypoint is None:
                entrypoint = "run"

    config = _literal_config(config_node, module_name)

    metadata = _config_metadata(
        config,
        module_name,
        fallback_id=stem,
        fallback_name=stem,
    )

    return OperationSpec(
        id=metadata.id,
        name=metadata.name,
        description=metadata.description,
        module=None,
        timeout_minutes=metadata.timeout_minutes,
        singleton=metadata.singleton,
        config=metadata.config,
        module_name=module_name,
        entrypoint=entrypoint or "module",
        path=str(path),
        package=package_name,
    )


def _literal_config(config_node: ast.AST | None, where: str) -> Any:
    if config_node is None:
        return None

    try:
        return ast.literal_eval(config_node)
    except (ValueError, SyntaxError) as exc:
        raise OperationRegistryError(
            f"Operation module '{where}' declares a non-literal "
            f"OPERATION_CONFIG: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Import-based discovery (tests and backward compatibility)
# ---------------------------------------------------------------------------


def discover_operations(
    package_names: Sequence[str],
) -> dict[str, OperationSpec]:
    """Discover operations declared by ``package_names``, indexed by id."""
    return discover_operations_from_modules(
        _iter_package_modules(package_names)
    )


def _iter_package_modules(package_names: Sequence[str]) -> list[ModuleType]:
    modules: list[ModuleType] = []
    seen: set[str] = set()

    for package_name in package_names:
        try:
            package = importlib.import_module(package_name)
        except ModuleNotFoundError as exc:
            raise OperationRegistryError(
                f"Cannot import operation package '{package_name}': {exc}"
            ) from exc

        package_path = getattr(package, "__path__", None)
        if package_path is None:
            raise OperationRegistryError(
                f"'{package_name}' is not a package and cannot contain "
                "operations"
            )

        prefix = f"{package_name}."
        for info in pkgutil.iter_modules(package_path, prefix=prefix):
            leaf = info.name.rsplit(".", 1)[-1]
            if leaf.startswith("_"):
                continue

            try:
                module = importlib.import_module(info.name)
            except ModuleNotFoundError as exc:
                raise OperationRegistryError(
                    f"Cannot import operation module '{info.name}' from "
                    f"package '{package_name}': {exc}"
                ) from exc

            if module.__name__ in seen:
                continue
            seen.add(module.__name__)
            modules.append(module)

    return modules


# ---------------------------------------------------------------------------
# Spec construction
# ---------------------------------------------------------------------------


def discover_operations_from_modules(
    modules: Iterable[ModuleType],
) -> dict[str, OperationSpec]:
    """Build the operation registry from already imported modules.

    Modules without a callable ``main`` or ``run`` are ignored because the
    scheduler could not execute them.
    """
    registry: dict[str, OperationSpec] = {}

    for module in modules:
        entrypoint = _entrypoint_name(module)
        if entrypoint is None:
            continue

        spec = _build_spec(module, entrypoint)

        if spec.id in registry:
            other = registry[spec.id]
            raise OperationRegistryError(
                f"Duplicate operation id '{spec.id}' declared by "
                f"'{_module_name(other.module)}' and "
                f"'{_module_name(spec.module)}'"
            )

        registry[spec.id] = spec

    return registry


def _entrypoint_name(module: ModuleType) -> str | None:
    for name in ("main", "run"):
        candidate = getattr(module, name, None)
        if callable(candidate):
            return name
    return None


def _build_spec(module: ModuleType, entrypoint: str) -> OperationSpec:
    where = _module_name(module)
    config = getattr(module, "OPERATION_CONFIG", None)

    metadata = _config_metadata(
        config,
        where,
        fallback_id=_legacy_id(module),
        fallback_name=where,
    )

    return OperationSpec(
        id=metadata.id,
        name=metadata.name,
        description=metadata.description,
        module=module,
        timeout_minutes=metadata.timeout_minutes,
        singleton=metadata.singleton,
        config=metadata.config,
        module_name=where,
        entrypoint=entrypoint,
    )


def _config_metadata(
    config: Any,
    where: str,
    *,
    fallback_id: str,
    fallback_name: str,
) -> _ConfigMetadata:
    """Validate an ``OPERATION_CONFIG`` value and normalize its fields."""
    if config is None:
        return _ConfigMetadata(
            id=fallback_id,
            name=fallback_name,
            description="",
            timeout_minutes=None,
            singleton=False,
            config={},
        )

    if not isinstance(config, dict):
        raise OperationRegistryError(
            f"Operation module '{where}' declares an invalid "
            f"OPERATION_CONFIG: {type(config).__name__}"
        )

    operation_id = config.get("id") or fallback_id
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise OperationRegistryError(
            f"Operation module '{where}' declares an invalid "
            f"OPERATION_CONFIG id: {operation_id!r}"
        )

    name = config.get("name") or operation_id
    if not isinstance(name, str) or not name.strip():
        raise OperationRegistryError(
            f"Operation module '{where}' declares an invalid "
            f"OPERATION_CONFIG name: {name!r}"
        )

    description = config.get("description", "")
    if not isinstance(description, str):
        raise OperationRegistryError(
            f"Operation module '{where}' declares an invalid "
            f"OPERATION_CONFIG description: {description!r}"
        )

    timeout = config.get("timeout_minutes")
    if timeout is not None:
        if isinstance(timeout, bool) or not isinstance(timeout, int):
            raise OperationRegistryError(
                f"Operation module '{where}' declares an invalid "
                f"OPERATION_CONFIG timeout_minutes: {timeout!r}"
            )
        if timeout <= 0:
            raise OperationRegistryError(
                f"Operation module '{where}' declares a non-positive "
                f"timeout_minutes: {timeout!r}"
            )

    singleton = config.get("singleton", False)
    if isinstance(singleton, bool):
        pass
    elif isinstance(singleton, int) and singleton in (0, 1):
        singleton = bool(singleton)
    else:
        raise OperationRegistryError(
            f"Operation module '{where}' declares an invalid "
            f"OPERATION_CONFIG singleton: {singleton!r} "
            "(expected a boolean or 0/1)"
        )

    return _ConfigMetadata(
        id=operation_id,
        name=name,
        description=description,
        timeout_minutes=timeout,
        singleton=singleton,
        config=dict(config),
    )


def _legacy_id(module: ModuleType) -> str:
    return module.__name__.rsplit(".", 1)[-1]


def _module_name(module: ModuleType | None) -> str:
    return module.__name__ if module is not None else "<unknown>"


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def get_operation(
    registry: Mapping[str, OperationSpec],
    operation_id: str,
) -> OperationSpec | None:
    """Return the operation registered under ``operation_id``, if any."""
    return registry.get(operation_id)
