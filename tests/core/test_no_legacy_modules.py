"""Guards against the return of the legacy ``Modules`` and ``scrava_widgets``.

Fase 2.5 removed both compatibility packages: every first-party module must
import the implementation from ``scrava_core``. Documentation and historical
notes may still mention the old paths, so only Python imports are checked.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_PACKAGES = ("Modules", "scrava_widgets")
EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "Data",  # runtime output, including legacy generated recipe scripts
    "Docs",
    "Agent Skills",
    ".agents",
    ".claude",
    ".opencode",
    ".pytest_cache",
}


def _python_files() -> list[Path]:
    files: list[Path] = []
    for path in REPO_ROOT.rglob("*.py"):
        relative = path.relative_to(REPO_ROOT)
        if any(part in EXCLUDED_DIRS for part in relative.parts):
            continue
        files.append(path)
    return sorted(files)


def _is_legacy_module(name: str) -> bool:
    return any(
        name == package or name.startswith(f"{package}.")
        for package in LEGACY_PACKAGES
    )


def _legacy_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    offenders: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_legacy_module(alias.name):
                    offenders.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue
            module = node.module or ""
            if _is_legacy_module(module):
                offenders.append(f"line {node.lineno}: from {module} import ...")

    return offenders


def test_legacy_packages_do_not_exist():
    for package in LEGACY_PACKAGES:
        assert not (REPO_ROOT / package).exists(), (
            f"{package}/ must be removed; import the implementation from scrava_core"
        )


def test_no_first_party_module_imports_the_legacy_packages():
    offenders: dict[str, list[str]] = {}

    for path in _python_files():
        imports = _legacy_imports(path)
        if imports:
            offenders[str(path.relative_to(REPO_ROOT))] = imports

    assert not offenders, (
        "first-party modules still import the removed legacy packages: "
        f"{offenders}"
    )
