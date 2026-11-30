"""Guard the one-way core/profile boundary.

Profiles may import the core, but the core must never import a profile. This
test scans the first-party ``scrava_core`` package directly, so it does not
depend on any vendored copy of the core inside a profile repository.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

CORE_PACKAGE = "scrava_core"
PROFILE_PACKAGE = "scrava_profile"


def _python_files(directory: Path) -> list[Path]:
    return sorted(
        path
        for path in directory.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def _imports_profile(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(
                alias.name.split(".")[0] == PROFILE_PACKAGE
                for alias in node.names
            ):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and (node.module or "").split(".")[0] == PROFILE_PACKAGE:
                return True
    return False


def test_core_does_not_import_profile():
    core_dir = REPO_ROOT / CORE_PACKAGE
    assert core_dir.is_dir(), f"missing core package: {core_dir}"

    violations: list[str] = []

    for path in _python_files(core_dir):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        if _imports_profile(tree):
            violations.append(path.relative_to(REPO_ROOT).as_posix())

    assert not violations, (
        "The core must never import a client profile. Offending files: "
        f"{violations}"
    )
