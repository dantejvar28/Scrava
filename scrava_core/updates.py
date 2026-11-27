"""Optional component updates driven by the supervisor TUI.

Updates are declared by the deployment in ``config/scrava.toml``:

    [updates]
    enabled = true

    [updates.components.core]
    label = "Scrava Core"
    description = "Instala el tag configurado del core."
    command = ["python", "-m", "pip", "install", "--upgrade", "scrava-core @ git+https://github.com/dantejvar28/Scrava-Core@v0.15.0"]
    timeout = 600

    [updates.components.profile]
    label = "Perfil"
    command = ["git", "pull", "--ff-only"]
    requires_clean_git = true

The TUI only executes commands explicitly declared by the deployment. It never
updates anything unless ``[updates].enabled`` is true and the operator selects a
component.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from scrava_core.runtime import resolve_runtime


class UpdateError(RuntimeError):
    """Raised when updates are disabled or a component is invalid."""


@dataclass(frozen=True)
class UpdateComponent:
    """One updatable component declared by the deployment."""

    id: str
    label: str
    description: str = ""
    command: tuple[str, ...] = ()
    cwd: Path | None = None
    timeout: int = 600
    requires_clean_git: bool = False


@dataclass(frozen=True)
class UpdateConfig:
    enabled: bool = False
    components: tuple[UpdateComponent, ...] = ()


@dataclass(frozen=True)
class UpdateResult:
    component_id: str
    label: str
    ok: bool
    output: str
    returncode: int | None = None


def _as_command(value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise UpdateError(f"'{key}' debe ser una lista no vacía de argumentos.")
    command = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise UpdateError(f"'{key}' contiene un argumento inválido: {item!r}")
        command.append(item)
    return tuple(command)


def load_update_config(
    app_root: str | Path | None = None,
    config_path: str | Path | None = None,
) -> UpdateConfig:
    """Read ``[updates]`` from the deployment configuration."""
    runtime = resolve_runtime(app_root=app_root, config_path=config_path)
    path = runtime.config_path
    if not path.is_file():
        return UpdateConfig()

    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UpdateError(f"No se pudo leer '{path}': {exc}") from exc

    section = data.get("updates") or {}
    if not isinstance(section, dict):
        raise UpdateError("'[updates]' debe ser una tabla.")

    enabled = section.get("enabled", False)
    if not isinstance(enabled, bool):
        raise UpdateError("'updates.enabled' debe ser booleano.")
    raw_components = section.get("components") or {}
    if not isinstance(raw_components, dict):
        raise UpdateError("'[updates.components]' debe ser una tabla.")

    components: list[UpdateComponent] = []
    for component_id, raw in raw_components.items():
        key = f"updates.components.{component_id}"
        if not isinstance(raw, dict):
            raise UpdateError(f"'{key}' debe ser una tabla.")
        label = raw.get("label", component_id)
        if not isinstance(label, str) or not label.strip():
            raise UpdateError(f"'{key}.label' debe ser un texto no vacío.")
        description = raw.get("description", "")
        if not isinstance(description, str):
            raise UpdateError(f"'{key}.description' debe ser texto.")
        command = _as_command(raw.get("command"), f"{key}.command")

        cwd_value = raw.get("cwd")
        cwd = runtime.app_root
        if cwd_value is not None:
            if not isinstance(cwd_value, str) or not cwd_value.strip():
                raise UpdateError(f"'{key}.cwd' debe ser una ruta.")
            candidate = Path(cwd_value).expanduser()
            cwd = candidate if candidate.is_absolute() else runtime.app_root / candidate
        cwd = cwd.resolve()

        timeout = raw.get("timeout", 600)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            raise UpdateError(f"'{key}.timeout' debe ser un entero positivo.")

        requires_clean_git = raw.get("requires_clean_git", False)
        if not isinstance(requires_clean_git, bool):
            raise UpdateError(f"'{key}.requires_clean_git' debe ser booleano.")

        component_enabled = raw.get("enabled", True)
        if not isinstance(component_enabled, bool):
            raise UpdateError(f"'{key}.enabled' debe ser booleano.")

        if component_enabled:
            components.append(
                UpdateComponent(
                    id=str(component_id),
                    label=label,
                    description=description,
                    command=command,
                    cwd=cwd,
                    timeout=timeout,
                    requires_clean_git=requires_clean_git,
                )
            )

    return UpdateConfig(enabled=enabled, components=tuple(components))


def _resolve_command(component: UpdateComponent) -> list[str]:
    command = list(component.command)
    if command and command[0] in {"python", "python3"}:
        command[0] = sys.executable
    return command


def _git_is_clean(cwd: Path) -> tuple[bool, str]:
    try:
        completed = subprocess.run(
            ["git", "-C", str(cwd), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"No se pudo verificar git: {exc}"
    if completed.returncode != 0:
        return False, completed.stderr.strip() or "No es un repositorio git."
    if completed.stdout.strip():
        return False, "El repositorio tiene cambios locales; hacé commit o stash antes de actualizar."
    return True, ""


def _run_component(component: UpdateComponent) -> UpdateResult:
    if component.requires_clean_git:
        clean, message = _git_is_clean(component.cwd or Path.cwd())
        if not clean:
            return UpdateResult(component.id, component.label, False, message)

    command = _resolve_command(component)
    try:
        completed = subprocess.run(
            command,
            cwd=str(component.cwd or Path.cwd()),
            capture_output=True,
            text=True,
            timeout=component.timeout,
        )
    except subprocess.TimeoutExpired:
        return UpdateResult(
            component.id,
            component.label,
            False,
            f"Timeout después de {component.timeout} segundos.",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return UpdateResult(component.id, component.label, False, str(exc))

    output = "\n".join(
        part for part in (completed.stdout.strip(), completed.stderr.strip()) if part
    )
    return UpdateResult(
        component.id,
        component.label,
        completed.returncode == 0,
        output,
        completed.returncode,
    )


def run_updates(
    component_ids: Sequence[str],
    config: UpdateConfig | None = None,
    app_root: str | Path | None = None,
    dry_run: bool = False,
) -> list[UpdateResult]:
    """Run the selected components in order.

    ``"all"`` expands to every declared component. Results are returned even if
    one component fails; the rest still run.
    """
    update_config = config or load_update_config(app_root=app_root)
    if not update_config.enabled:
        raise UpdateError("Las actualizaciones están deshabilitadas en [updates].")

    by_id = {component.id: component for component in update_config.components}
    selected: list[UpdateComponent] = []
    for component_id in component_ids:
        if component_id == "all":
            selected = list(update_config.components)
            break
        component = by_id.get(component_id)
        if component is None:
            raise UpdateError(f"Componente de actualización desconocido: {component_id}")
        if component not in selected:
            selected.append(component)

    if not selected:
        raise UpdateError("No hay componentes seleccionados.")

    if dry_run:
        return [
            UpdateResult(
                component.id,
                component.label,
                True,
                " ".join(_resolve_command(component)),
            )
            for component in selected
        ]

    return [_run_component(component) for component in selected]
