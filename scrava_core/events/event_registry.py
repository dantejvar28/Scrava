"""Wiring between the event bus and the notification store.

* :func:`register_notification_listeners` reads the notification rows from the
  SQLite store and subscribes one e-mail listener per event name.
* :func:`reload_notification_listeners` drops those listeners and subscribes
  them again, which is what the notification admin page uses after an edit.
* :func:`get_project_notification_events` statically scans the deployment for
  ``@notificable(...)`` decorators so the admin page can offer the events that
  the project actually emits.

The scan root comes from :func:`scrava_core.runtime.resolve_runtime` (the app
root), never from ``Path(__file__)``: an installed core lives in
``site-packages``, not next to the deployment.
"""

from pathlib import Path
import ast

from scrava_core.events.bus import event_bus
from scrava_core.notifications.email import (
    crear_tabla_notificaciones,
    get_notifications,
    notification_event_listener,
)
from scrava_core.runtime import resolve_runtime

__all__ = [
    "get_project_notification_events",
    "register_notification_listeners",
    "reload_notification_listeners",
]

# Trackea qué event_names fueron registrados vía notificaciones de DB
_registered_notification_events: set = set()


def _get_function_kwargs_candidates(node: ast.AST) -> tuple[list, bool]:
    """Devuelve posibles kwargs según la firma de la función y si acepta **kwargs."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [], False

    args_obj = node.args
    names = []

    for arg in args_obj.posonlyargs:
        names.append(arg.arg)
    for arg in args_obj.args:
        names.append(arg.arg)
    for arg in args_obj.kwonlyargs:
        names.append(arg.arg)

    # Métodos de instancia/clase: no exponer self/cls como kwargs de plantilla.
    if names and names[0] in {"self", "cls"}:
        names = names[1:]

    accepts_any_kwargs = args_obj.kwarg is not None
    return names, accepts_any_kwargs


def _extract_notificable_events_from_file(file_path: Path, root: Path) -> dict:
    events = {}
    try:
        source = file_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(file_path))
    except Exception:
        return events

    module_path = file_path.relative_to(root).as_posix()

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            if not isinstance(decorator.func, ast.Name) or decorator.func.id != "notificable":
                continue
            if not decorator.args:
                continue
            first_arg = decorator.args[0]
            if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
                event_name = first_arg.value
                kwargs_candidates, accepts_any_kwargs = _get_function_kwargs_candidates(node)
                # Si un evento se repite en varios archivos, conserva el primero encontrado.
                events.setdefault(
                    event_name,
                    {
                        "module": module_path,
                        "function": node.name,
                        "kwargs": kwargs_candidates,
                        "accepts_any_kwargs": accepts_any_kwargs,
                    },
                )

    return events


def get_project_notification_events(root: str | Path | None = None) -> list:
    """
    Devuelve una lista de dicts con los eventos usados con @notificable()
    y el módulo (archivo) donde se encontraron:
    [{"event": "...", "module": "..."}, ...]
    """
    root_path = (
        resolve_runtime().app_root
        if root is None
        else Path(root).expanduser().resolve()
    )
    ignored_dirs = {
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "env",
    }

    events = {}
    for py_file in root_path.rglob("*.py"):
        if any(part in ignored_dirs for part in py_file.parts):
            continue
        events.update(_extract_notificable_events_from_file(py_file, root_path))

    return [
        {
            "event": event_name,
            "module": events[event_name]["module"],
            "function": events[event_name]["function"],
            "kwargs": events[event_name]["kwargs"],
            "accepts_any_kwargs": events[event_name]["accepts_any_kwargs"],
        }
        for event_name in sorted(events)
    ]


def register_notification_listeners():
    """
    Verifica que exista la tabla de notificaciones en la DB, la crea si no existe, y luego
    Lee todas las notificaciones registradas en la DB y suscribe
    el listener de correo correspondiente en el event_bus.
    Debe llamarse una sola vez al inicio de la aplicación.
    """
    crear_tabla_notificaciones()
    global _registered_notification_events
    notifications = get_notifications()
    registered_in_this_pass = set()
    for notif in notifications:
        # (id_notif, name, modulo, user_mails, subject, message, conditions)
        event_name = notif[1]
        if event_name in registered_in_this_pass:
            continue
        if event_name in _registered_notification_events:
            # Evita doble suscripción cuando Streamlit crea nuevas sesiones.
            registered_in_this_pass.add(event_name)
            continue
        event_bus.subscribe(event_name, notification_event_listener(event_name))
        _registered_notification_events.add(event_name)
        registered_in_this_pass.add(event_name)


def reload_notification_listeners():
    """
    Limpia los listeners de notificación registrados previamente
    y los vuelve a suscribir desde la DB.
    Útil cuando se agregan, editan o eliminan notificaciones en caliente.
    """
    global _registered_notification_events
    for event_name in _registered_notification_events:
        event_bus.clear_event_listeners(event_name)
    _registered_notification_events = set()
    register_notification_listeners()
