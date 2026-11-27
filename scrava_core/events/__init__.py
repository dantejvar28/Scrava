"""Event bus, notification decorator and listener wiring.

The bus is process-local and synchronous: :class:`EventBus` keeps a registry of
callbacks per event name and invokes them in subscription order. A failing
listener is logged to stdout and never interrupts the emitter.

Profiles use two entry points:

* :func:`notificable` — decorator that emits an event with the call arguments
  and the return value;
* :func:`register_notification_listeners` — call once at start-up to subscribe
  the e-mail listener of every notification stored in the deployment database.

Importing this package has no side effects beyond creating the global
:data:`event_bus` instance and reading ``[notifications]`` from configuration
when a notification listener is first built.
"""

from __future__ import annotations

from scrava_core.events.bus import EventBus, event_bus
from scrava_core.events.event_registry import (
    get_project_notification_events,
    register_notification_listeners,
    reload_notification_listeners,
)
from scrava_core.events.registry import notificable

__all__ = [
    "EventBus",
    "event_bus",
    "get_project_notification_events",
    "notificable",
    "register_notification_listeners",
    "reload_notification_listeners",
]
