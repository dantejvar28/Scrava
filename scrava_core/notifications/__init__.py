"""E-mail delivery and the notification store.

The store is a SQLite file (``<app_root>/Data/notifications.db``) and is
separate from the SQL Server business database: notifications are deployment
configuration, not business data. Paths come from
:func:`scrava_core.runtime.resolve_runtime`, so an installed core never writes
next to its own package files.
"""

from __future__ import annotations

from scrava_core.notifications.email import (
    add_notification,
    crear_tabla_notificaciones,
    delete_notification,
    edit_conditions,
    edit_message,
    edit_users_to_notify,
    enviar_correo_sistema,
    evaluate_notification_conditions,
    get_notification_conditions,
    get_notifications,
    notification_event_listener,
    notifications_db,
    send_to_default_recipients,
)

__all__ = [
    "add_notification",
    "crear_tabla_notificaciones",
    "delete_notification",
    "edit_conditions",
    "edit_message",
    "edit_users_to_notify",
    "enviar_correo_sistema",
    "evaluate_notification_conditions",
    "get_notification_conditions",
    "get_notifications",
    "notification_event_listener",
    "notifications_db",
    "send_to_default_recipients",
]
