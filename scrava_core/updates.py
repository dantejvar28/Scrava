"""Optional component updates driven by the supervisor TUI.

Updates are declared by the deployment in ``config/scrava.toml``:

    [updates]
    enabled = true

    [updates.components.core]
    label = "Scrava Core"
    description = "Instala el tag configurado del core."
    command = ["python", "-m", "pip", "install", "--upgrade", "scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.16.0"]
    timeout = 600

    [updates.components.profile]
    label = "Perfil"
    command = ["git", "pull", "--ff-only"]
    requires_clean_git = true

A component may expose several references (``refs``) and the TUI lets the
operator pick one. ``{ref}`` and ``{repo}`` are substituted in every command
argument:

    [updates.components.core]
    label = "Scrava Core"
    command = ["python", "-m", "pip", "install", "--upgrade", "scrava-core @ git+{repo}@{ref}"]
    repo = "https://github.com/dantejvar28/Scrava"
    remote = "origin"
    refs = ["main", "v0.16.0"]
    default_ref = "v0.16.0"

The TUI only executes commands explicitly declared by the deployment. It never
updates anything unless ``[updates].enabled`` is true and the operator selects a
component.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from scrava_core.runtime import resolve_runtime

_REF_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_REF_PLACEHOLDER = "{ref}"
_REPO_PLACEHOLDER = "{repo}"
_PEELED_TAG_SUFFIX = "^{}"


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
    repo: str | None = None
    remote: str = "origin"
    refs: tuple[str, ...] = ()
    default_ref: str | None = None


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
    ref: str | None = None


def validate_ref(ref: str) -> str:
    """Validate a git branch or tag name and return it unchanged.

    Only names usable directly as ``git checkout <ref>`` arguments are
    accepted: no whitespace, no shell metacharacters and none of the revision
    syntax that git itself rejects.
    """
    if not isinstance(ref, str) or not ref.strip():
        raise UpdateError("La referencia (ref) no puede estar vacía.")
    if ref != ref.strip():
        raise UpdateError(f"La referencia '{ref}' no puede tener espacios al inicio o al final.")
    if "\\" in ref:
        raise UpdateError(f"La referencia '{ref}' no puede contener barras invertidas.")
    if ".." in ref:
        raise UpdateError(f"La referencia '{ref}' no puede contener '..'.")
    if "//" in ref:
        raise UpdateError(f"La referencia '{ref}' no puede contener '//'.")
    if ref.endswith("/"):
        raise UpdateError(f"La referencia '{ref}' no puede terminar en '/'.")
    if ref.endswith(".lock"):
        raise UpdateError(f"La referencia '{ref}' no puede terminar en '.lock'.")
    if "@{" in ref:
        raise UpdateError(f"La referencia '{ref}' no puede contener '@{{'.")
    if not _REF_PATTERN.match(ref):
        raise UpdateError(
            f"Referencia inválida: '{ref}'. Usá solo letras, números, '.', '_', '/' y '-', "
            "empezando con una letra o un número."
        )
    return ref


def _as_optional_text(value: object, key: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise UpdateError(f"'{key}' debe ser un texto no vacío.")
    return value.strip()


def _as_refs(value: object, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise UpdateError(f"'{key}' debe ser una lista de referencias.")
    refs: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise UpdateError(f"'{key}' contiene una referencia inválida: {item!r}")
        ref = validate_ref(item.strip())
        if ref not in refs:
            refs.append(ref)
    return tuple(refs)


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

        repo = _as_optional_text(raw.get("repo"), f"{key}.repo")

        remote = _as_optional_text(raw.get("remote", "origin"), f"{key}.remote") or "origin"

        refs = _as_refs(raw.get("refs"), f"{key}.refs")

        default_ref = _as_optional_text(raw.get("default_ref"), f"{key}.default_ref")
        if default_ref is not None:
            default_ref = validate_ref(default_ref)
            if refs and default_ref not in refs:
                raise UpdateError(
                    f"'{key}.default_ref' = '{default_ref}' no está en '{key}.refs'."
                )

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
                    repo=repo,
                    remote=remote,
                    refs=refs,
                    default_ref=default_ref,
                )
            )

    return UpdateConfig(enabled=enabled, components=tuple(components))


def _resolve_command(
    component: UpdateComponent,
    command: Sequence[str] | None = None,
) -> list[str]:
    resolved = list(component.command if command is None else command)
    if resolved and resolved[0] in {"python", "python3"}:
        resolved[0] = sys.executable
    return resolved


def _parse_ls_remote(output: str, include_tags: bool) -> list[str]:
    refs: set[str] = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[1]
        if name.endswith(_PEELED_TAG_SUFFIX):
            name = name[: -len(_PEELED_TAG_SUFFIX)]
        if name.startswith("refs/heads/"):
            ref = name[len("refs/heads/") :]
        elif include_tags and name.startswith("refs/tags/"):
            ref = name[len("refs/tags/") :]
        else:
            continue
        if ref:
            refs.add(ref)
    return sorted(refs)


def _ls_remote(args: Sequence[str], timeout: int) -> list[str]:
    try:
        completed = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return _parse_ls_remote(completed.stdout, include_tags="--tags" in args)


def list_component_refs(component: UpdateComponent, timeout: int = 10) -> list[str]:
    """Return the refs the operator can choose for ``component``.

    Static ``refs`` win. Otherwise the refs are discovered with ``git ls-remote``
    against ``repo`` (branches and tags) or, when only ``cwd`` is known, against
    ``remote`` (branches only). Discovery failures return an empty list so the
    TUI can fall back to ``default_ref``.
    """
    if component.refs:
        return list(component.refs)
    if component.repo:
        return _ls_remote(["ls-remote", "--heads", "--tags", component.repo], timeout)
    if component.cwd and component.remote:
        return _ls_remote(
            ["-C", str(component.cwd), "ls-remote", "--heads", component.remote],
            timeout,
        )
    return []


def _component_ref(component: UpdateComponent, ref: str | None) -> str | None:
    if ref is None:
        return None
    ref = validate_ref(ref)
    if component.refs and ref not in component.refs:
        allowed = ", ".join(component.refs)
        raise UpdateError(
            f"La referencia '{ref}' no está permitida para '{component.label}'. "
            f"Opciones: {allowed}."
        )
    return ref


def _substitute_command(
    component: UpdateComponent,
    ref: str | None,
) -> tuple[str, ...]:
    command: list[str] = []
    for arg in component.command:
        value = arg
        if _REF_PLACEHOLDER in value:
            if ref is None:
                raise UpdateError(
                    f"'{component.label}' requiere una referencia (ref) para el argumento "
                    f"'{arg}'. Elegí un ref o configurá 'default_ref'."
                )
            value = value.replace(_REF_PLACEHOLDER, ref)
        if _REPO_PLACEHOLDER in value:
            if component.repo is None:
                raise UpdateError(
                    f"'{component.label}' usa '{{repo}}' pero no declara 'repo'."
                )
            value = value.replace(_REPO_PLACEHOLDER, component.repo)
        command.append(value)
    return tuple(command)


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


def _run_component(
    component: UpdateComponent,
    command: Sequence[str] | None = None,
    ref: str | None = None,
) -> UpdateResult:
    if component.requires_clean_git:
        clean, message = _git_is_clean(component.cwd or Path.cwd())
        if not clean:
            return UpdateResult(component.id, component.label, False, message, ref=ref)

    resolved = _resolve_command(component, command)
    try:
        completed = subprocess.run(
            resolved,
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
            ref=ref,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return UpdateResult(component.id, component.label, False, str(exc), ref=ref)

    output = "\n".join(
        part for part in (completed.stdout.strip(), completed.stderr.strip()) if part
    )
    return UpdateResult(
        component.id,
        component.label,
        completed.returncode == 0,
        output,
        completed.returncode,
        ref=ref,
    )


def run_updates(
    component_ids: Sequence[str],
    config: UpdateConfig | None = None,
    app_root: str | Path | None = None,
    dry_run: bool = False,
    refs: Mapping[str, str] | None = None,
) -> list[UpdateResult]:
    """Run the selected components in order.

    ``"all"`` expands to every declared component. Results are returned even if
    one component fails; the rest still run.

    ``refs`` maps a component id to the ref chosen by the operator. Components
    without an explicit choice use their ``default_ref``. ``{ref}`` and
    ``{repo}`` are substituted in every command argument.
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

    chosen = refs or {}
    prepared: list[tuple[UpdateComponent, str | None, tuple[str, ...]]] = []
    for component in selected:
        requested = chosen.get(component.id, component.default_ref)
        ref = _component_ref(component, requested)
        prepared.append((component, ref, _substitute_command(component, ref)))

    if dry_run:
        return [
            UpdateResult(
                component.id,
                component.label,
                True,
                " ".join(_resolve_command(component, command)),
                ref=ref,
            )
            for component, ref, command in prepared
        ]

    return [
        _run_component(component, command, ref)
        for component, ref, command in prepared
    ]
