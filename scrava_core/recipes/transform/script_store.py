import re
from datetime import datetime
from pathlib import Path

from scrava_core.runtime import resolve_runtime


RUNTIME = resolve_runtime()
SCRIPTS_DIR = RUNTIME.data_dir / "SourceTransformScripts"

_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_name(table_name: str) -> str:
    name = _UNSAFE_NAME.sub("_", str(table_name or "")).strip("._")
    return name or "fuente"


def script_path(table_name: str) -> Path:
    """Ruta del espejo .py de una fuente (dentro de Data, ignorado por git)."""
    return SCRIPTS_DIR / f"{_safe_name(table_name)}.py"


def write_recipe_script(
    table_name: str,
    code: str,
    version: int | None = None,
    user: str | None = None,
) -> Path:
    """Escribe una copia legible del script generado para una fuente.

    El archivo es un espejo derivado: la receta se edita en la app y vive en
    ``Data/source_recipes.db``. No se versiona porque ``Data/`` está ignorado.
    """
    SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    target = script_path(table_name)

    header = [
        f"# Script generado por Scrava para la fuente: {table_name}",
        f"# Receta v{version}" if version is not None else "# Receta",
    ]
    if user:
        header[-1] += f" · {user}"
    header.append(f"# Generado: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    header.append(
        "# Archivo derivado: la receta se edita en la app. No se commitea."
    )
    content = "\n".join(header) + "\n\n" + (code or "").rstrip() + "\n"

    temporal = target.with_name(f".{target.name}.tmp")
    temporal.write_text(content, encoding="utf-8")
    temporal.replace(target)
    return target


def delete_recipe_script(table_name: str) -> bool:
    """Elimina el espejo .py de una fuente. Devuelve True si existía."""
    target = script_path(table_name)
    if target.exists():
        target.unlink()
        return True
    return False


def list_scripts() -> list:
    if not SCRIPTS_DIR.exists():
        return []
    return sorted(SCRIPTS_DIR.glob("*.py"), key=lambda path: path.name.lower())
