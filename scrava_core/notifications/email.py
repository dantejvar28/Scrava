"""SMTP delivery and the SQLite notification store.

Two responsibilities live here:

* sending plain-text mail through the profile's ``[notifications]`` settings
  (``smtp_host``, sender, recipients, cc), with credentials read from
  ``<app_root>/LoginDB/MailLogin.env``;
* the ``notificaciones`` SQLite table and the listener that turns a bus event
  into the mails configured for it.

Every path comes from :func:`scrava_core.runtime.resolve_runtime`, so the module
works both from a checkout and from an installed core. Importing this module has
no side effects: ``LoginDB/MailLogin.env`` is read lazily by
:func:`enviar_correo_sistema`, no SMTP connection is opened, no Streamlit or
SQL Server module is imported and the notification database is not touched.
"""

import json
import logging
import os
import re
import smtplib
import sqlite3
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from dotenv import load_dotenv

from scrava_core.config import load_config
from scrava_core.runtime import resolve_runtime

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

logger = logging.getLogger(__name__)

_app_runtime = None
_notification_settings = None
_mail_env_loaded = False


def _runtime():
    global _app_runtime
    if _app_runtime is None:
        _app_runtime = resolve_runtime()
    return _app_runtime


def _notification_config():
    global _notification_settings
    if _notification_settings is None:
        _notification_settings = load_config().notifications
    return _notification_settings


def _ensure_mail_env():
    """Load ``LoginDB/MailLogin.env`` once, on first use.

    The environment file is read lazily because importing the notification
    layer must stay side-effect free (the core import-boundary tests block
    ``dotenv.load_dotenv``). Real process variables win over the file, matching
    the rest of the core (``load_dotenv(..., override=False)``).
    """
    global _mail_env_loaded
    if not _mail_env_loaded:
        load_dotenv(dotenv_path=email_credentials, override=False)
        _mail_env_loaded = True


email_credentials = _runtime().credentials_dir / "MailLogin.env"
notifications_db = _runtime().data_dir / "notifications.db"


def _smtp_server(settings):
    if not settings.smtp_host:
        raise RuntimeError(
            "No hay servidor SMTP configurado "
            "([notifications].smtp_host en scrava.toml)."
        )
    server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
    if settings.smtp_use_tls:
        server.starttls()
    return server


def enviar_correo_sistema(destinatario, asunto, mensaje):
    settings = _notification_config()
    _ensure_mail_env()
    remitente_login = os.getenv("SYSTEM_MAIL")     # tu usuario real
    password = os.getenv("MAIL_PASSWORD")          # tu password
    remitente_shared = (
        settings.sender or os.getenv("SHARED_MAIL")  # shared mailbox
        or remitente_login
    )

    msg = MIMEMultipart()
    msg['From'] = remitente_shared                   # quien aparece como remitente
    msg['To'] = destinatario
    msg['Subject'] = f"{settings.subject_prefix}{asunto}"
    msg.attach(MIMEText(mensaje, 'plain'))

    try:
        server = _smtp_server(settings)

        # Login con tu usuario real
        server.login(remitente_login, password)

        server.sendmail(remitente_shared, destinatario, msg.as_string())
        server.quit()
        print("Correo enviado correctamente")

    except Exception as e:
        print("Error al enviar correo:", e)


def send_to_default_recipients(subject, message):
    """Send a notification to the profile's default recipients."""
    for destinatario in _notification_config().default_recipients:
        enviar_correo_sistema(destinatario, subject, message)
   
def crear_tabla_notificaciones():
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS notificaciones (
            id_notif INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            modulo TEXT NOT NULL,
            user_mails TEXT NULL,
            subject TEXT NOT NULL,
            message TEXT NOT NULL,
            conditions TEXT NULL
        )
    ''')
    conn.commit()
    
    # Migración: agregar columna conditions si no existe
    cursor.execute("PRAGMA table_info(notificaciones)")
    columns = [col[1] for col in cursor.fetchall()]
    if "conditions" not in columns:
        cursor.execute("ALTER TABLE notificaciones ADD COLUMN conditions TEXT NULL")
        conn.commit()
    
    conn.close()
def get_notifications():
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    cursor.execute('SELECT id_notif, name, modulo, user_mails, subject, message, conditions FROM notificaciones')
    notifications = cursor.fetchall()
    conn.close()
    return notifications

def add_notification(name, modulo, user_mails, subject, message, conditions=None):
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    conditions_json = json.dumps(conditions) if conditions else None
    cursor.execute('''
        INSERT INTO notificaciones (name, modulo, user_mails, subject, message, conditions)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (name, modulo, user_mails, subject, message, conditions_json))
    conn.commit()
    conn.close()
    

def edit_users_to_notify(id_notif, user_mails):
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE notificaciones
        SET user_mails = ?
        WHERE id_notif = ?
    ''', (user_mails, id_notif))
    conn.commit()
    conn.close()

def edit_message(id_notif, subject, message):
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE notificaciones
        SET subject = ?, message = ?
        WHERE id_notif = ?
    ''', (subject, message, id_notif))
    conn.commit()
    conn.close()

def delete_notification(id_notif):
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    cursor.execute('DELETE FROM notificaciones WHERE id_notif = ?', (id_notif,))
    conn.commit()
    conn.close()


def edit_conditions(id_notif, conditions):
    """Guarda las condiciones para una notificación (como JSON)"""
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    conditions_json = json.dumps(conditions) if conditions else None
    cursor.execute('''
        UPDATE notificaciones
        SET conditions = ?
        WHERE id_notif = ?
    ''', (conditions_json, id_notif))
    conn.commit()
    conn.close()


def get_notification_conditions(id_notif):
    """Obtiene las condiciones de una notificación"""
    conn = sqlite3.connect(notifications_db)
    cursor = conn.cursor()
    cursor.execute('SELECT conditions FROM notificaciones WHERE id_notif = ?', (id_notif,))
    result = cursor.fetchone()
    conn.close()
    if result and result[0]:
        return json.loads(result[0])
    return None


def _evaluate_condition(field_value, operator, condition_value):
    """Evalúa una condición individual"""
    if operator == "is_empty":
        return field_value is None or str(field_value).strip() == ""
    elif operator == "is_not_empty":
        return field_value is not None and str(field_value).strip() != ""
    if operator == "equals":
        return field_value == condition_value
    elif operator == "not_equals":
        return field_value != condition_value
    elif operator == "greater_than":
        try:
            return float(field_value) > float(condition_value)
        except (ValueError, TypeError):
            return False
    elif operator == "less_than":
        try:
            return float(field_value) < float(condition_value)
        except (ValueError, TypeError):
            return False
    elif operator == "greater_equal":
        try:
            return float(field_value) >= float(condition_value)
        except (ValueError, TypeError):
            return False
    elif operator == "less_equal":
        try:
            return float(field_value) <= float(condition_value)
        except (ValueError, TypeError):
            return False
    elif operator == "contains":
        return str(condition_value) in str(field_value)
    elif operator == "not_contains":
        return str(condition_value) not in str(field_value)
    elif operator == "in_list":
        # condition_value debe ser una lista o string separado por comas
        if isinstance(condition_value, str):
            condition_value = [v.strip() for v in condition_value.split(",")]
        return field_value in condition_value
    elif operator == "not_in_list":
        if isinstance(condition_value, str):
            condition_value = [v.strip() for v in condition_value.split(",")]
        return field_value not in condition_value
    return False


def evaluate_notification_conditions(conditions, event_data):
    """
    Evalúa si un evento cumple con las condiciones de una notificación.
    
    conditions: lista de dicts con estructura:
    [
        {"field": "canal", "operator": "equals", "value": "online", "logic": "AND"},
        {"field": "year", "operator": "greater_than", "value": 2025}
    ]
    
    event_data: dict con datos del evento (kwargs, result, error, etc.)
    
    Retorna True si se cumplen las condiciones (AND de todas), False si no
    """
    if not conditions:
        return True  # Sin condiciones, siempre envía

    if not isinstance(conditions, list):
        return True

    event_data = event_data or {}
    kwargs_data = event_data.get("kwargs", {}) if isinstance(event_data, dict) else {}

    for condition in conditions:
        field = condition.get("field")
        operator = condition.get("operator", "equals")
        value = condition.get("value")

        if not field:
            return False

        field_value = None

        # Nuevo formato explícito (recomendado): kwargs.campo, result, error, result.path, error.path
        if field.startswith("kwargs."):
            field_value = _resolve_template_path({"kwargs": kwargs_data}, field)
        elif field == "kwargs":
            field_value = kwargs_data
        elif field == "result" or field.startswith("result."):
            field_value = _resolve_template_path(event_data, field)
        elif field == "error" or field.startswith("error."):
            field_value = _resolve_template_path(event_data, field)
        else:
            # Retrocompatibilidad: si no tiene prefijo, se interpreta como kwargs.<field>
            if isinstance(kwargs_data, dict) and field in kwargs_data:
                field_value = kwargs_data.get(field)
            else:
                return False  # Campo no existe en el evento

        if not _evaluate_condition(field_value, operator, value):
            return False  # Condición no se cumple

    return True  # Todas las condiciones se cumplen


def _resolve_template_path(context, path):
    """Resuelve rutas tipo data.result.total o kwargs.id en un contexto dict/list/obj."""
    current = context
    for part in path.split("."):
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, (list, tuple)):
            if not part.isdigit():
                return None
            idx = int(part)
            if idx < 0 or idx >= len(current):
                return None
            current = current[idx]
        else:
            if not hasattr(current, part):
                return None
            current = getattr(current, part)
    return current


def _render_notification_template(template_text, payload):
    """
    Renderiza placeholders {ruta} usando datos del payload del evento.
    Ejemplos: {event}, {function}, {result}, {kwargs.cliente}, {args.0}
    """
    if not template_text:
        return template_text

    payload = payload or {}
    data = payload.get("data", {}) if isinstance(payload, dict) else {}

    context = {
        "event": payload.get("event") if isinstance(payload, dict) else None,
        "timestamp": payload.get("timestamp") if isinstance(payload, dict) else None,
        "data": data,
        "function": data.get("function") if isinstance(data, dict) else None,
        "args": data.get("args") if isinstance(data, dict) else None,
        "kwargs": data.get("kwargs") if isinstance(data, dict) else None,
        "result": data.get("result") if isinstance(data, dict) else None,
        "error": data.get("error") if isinstance(data, dict) else None,
    }

    pattern = re.compile(r"\{([a-zA-Z0-9_\.]+)\}")

    def replacer(match):
        path = match.group(1)
        value = _resolve_template_path(context, path)
        if path == "error" and value is None:
            return "Sin errores"
        if value is None:
            # Mantiene el placeholder visible si no se pudo resolver.
            return match.group(0)
        return str(value)

    return pattern.sub(replacer, template_text)

    
def notification_event_listener(event_name):
    def handler(payload):
        #logger.warning("[DEBUG Notificación] Handler llamado para evento '%s'", event_name)
        conn = sqlite3.connect(notifications_db)
        cursor = conn.cursor()
        cursor.execute('SELECT id_notif, user_mails, subject, message, conditions FROM notificaciones WHERE name = ?', (event_name,))
        results = cursor.fetchall()
        conn.close()
        #logger.warning("[DEBUG Notificación] Notificaciones encontradas en DB para '%s': %s", event_name, len(results))
        if results:
            # Obtener los datos del evento una sola vez.
            event_data = payload.get("data", {}) if isinstance(payload, dict) else {}
            event_kwargs = event_data.get("kwargs", {}) if isinstance(event_data, dict) else {}
            #logger.warning("[DEBUG Notificación] event_kwargs extraídos: %s", event_kwargs)

            for notif in results:
                id_notif, user_mails, subject, message, conditions_json = notif
            
                # Evaluar condiciones por cada notificación.
                conditions = json.loads(conditions_json) if conditions_json else None
                # logger.warning(
                #     "[DEBUG Notificación] id_notif=%s | conditions=%s | event_kwargs=%s",
                #     id_notif,
                #     conditions,
                #     event_kwargs,
                # )
                if not evaluate_notification_conditions(conditions, event_data):
                    #print(f"[Notificación] Notificación {id_notif} para evento '{event_name}' no cumple condiciones. No se enviará.")
                    continue

                rendered_subject = _render_notification_template(subject, payload)
                rendered_message = _render_notification_template(message, payload)
                destinatarios = [mail.strip() for mail in (user_mails or "").split(",") if mail.strip()]
                settings = _notification_config()
                if not destinatarios:
                    destinatarios = list(settings.default_recipients)
                for cc in settings.always_cc:
                    if cc not in destinatarios:
                        destinatarios.append(cc)
                for destinatario in destinatarios:
                    enviar_correo_sistema(destinatario, rendered_subject, rendered_message)
    return handler


