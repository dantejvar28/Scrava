"""Synchronous in-process event bus.

Listeners subscribe to a named event (or to every event) and receive a standard
envelope::

    {"event": "<name>", "timestamp": "<iso-8601>", "data": {...}}

A failing listener never stops the emission: :meth:`EventBus._safe_execute`
swallows the exception and prints it. Importing this module has no side effects
beyond creating the global :data:`event_bus` instance.
"""

from typing import Callable, Dict, List, Any
from datetime import datetime

__all__ = ["EventBus", "event_bus"]


class EventBus:
    def __init__(self):
        # {"evento": [func1, func2]}
        self.listeners: Dict[str, List[Callable]] = {}

        # listeners globales (escuchan TODOS los eventos)
        self.global_listeners: List[Callable] = []

    # -------------------------
    # Suscripción
    # -------------------------
    def subscribe(self, event_name: str, callback: Callable):
        self.listeners.setdefault(event_name, []).append(callback)

    def subscribe_all(self, callback: Callable):
        """Escucha todos los eventos"""
        self.global_listeners.append(callback)

    def unsubscribe(self, event_name: str, callback: Callable):
        if event_name in self.listeners:
            self.listeners[event_name].remove(callback)

    def clear_event_listeners(self, event_name: str):
        """Elimina todos los listeners de un evento específico"""
        self.listeners.pop(event_name, None)

    # -------------------------
    # Emisión
    # -------------------------
    def emit(self, event_name: str, payload: dict = None):
        payload = payload or {}

        # metadata estándar
        event_data = {
            "event": event_name,
            "timestamp": datetime.utcnow().isoformat(),
            "data": payload
        }

        # listeners específicos
        listeners = self.listeners.get(event_name, [])

        # ejecutar listeners del evento
        for callback in listeners:
            self._safe_execute(callback, event_data)

        # ejecutar listeners globales
        for callback in self.global_listeners:
            self._safe_execute(callback, event_data)

    # -------------------------
    # Ejecución segura
    # -------------------------
    def _safe_execute(self, callback: Callable, event_data: dict):
        try:
            callback(event_data)
        except Exception as e:
            print(f"[EventBus] Error en listener '{callback.__name__}': {e}")


# instancia global
event_bus = EventBus()
