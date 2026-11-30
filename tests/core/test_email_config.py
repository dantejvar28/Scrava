"""Unit tests for the configurable SMTP layer in ``scrava_core.notifications.email``.

No test opens a network connection: ``smtplib.SMTP`` is replaced with a fake
and the notification SQLite store lives in ``tmp_path``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scrava_core.config import NotificationConfig

import scrava_core.notifications.email as email_ops


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.logged_in = None
        self.sent: list[tuple[str, str, str]] = []
        FakeSMTP.instances.append(self)

    def starttls(self):
        self.started_tls = True

    def login(self, username, password):
        self.logged_in = (username, password)

    def sendmail(self, sender, recipient, message):
        self.sent.append((sender, recipient, message))

    def quit(self):
        return None


def _settings(**overrides) -> NotificationConfig:
    values = {
        "smtp_host": "smtp.example.com",
        "smtp_port": 2525,
        "smtp_use_tls": False,
        "sender": "reports@example.com",
        "subject_prefix": "[Demo] ",
        "default_recipients": ("one@example.com", "two@example.com"),
        "always_cc": ("audit@example.com",),
    }
    values.update(overrides)
    return NotificationConfig(**values)


@pytest.fixture(autouse=True)
def _reset_fake_smtp():
    FakeSMTP.instances.clear()
    yield
    FakeSMTP.instances.clear()


def _patch_smtp(monkeypatch):
    monkeypatch.setattr(email_ops.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SYSTEM_MAIL", "login@example.com")
    monkeypatch.setenv("MAIL_PASSWORD", "secret")
    monkeypatch.setenv("SHARED_MAIL", "shared@example.com")


def test_enviar_correo_sistema_uses_config(monkeypatch):
    _patch_smtp(monkeypatch)
    monkeypatch.setattr(email_ops, "_notification_settings", _settings())

    email_ops.enviar_correo_sistema("dest@example.com", "Asunto", "Cuerpo")

    server = FakeSMTP.instances[-1]
    assert server.host == "smtp.example.com"
    assert server.port == 2525
    assert server.started_tls is False
    assert server.logged_in == ("login@example.com", "secret")

    sender, recipient, raw = server.sent[0]
    assert sender == "reports@example.com"
    assert recipient == "dest@example.com"
    assert "[Demo] Asunto" in raw


def test_subject_prefix_and_tls_come_from_config(monkeypatch):
    _patch_smtp(monkeypatch)
    monkeypatch.setattr(
        email_ops,
        "_notification_settings",
        _settings(subject_prefix="SCRAVA: ", smtp_use_tls=True),
    )

    email_ops.enviar_correo_sistema("dest@example.com", "Aviso", "Cuerpo")

    server = FakeSMTP.instances[-1]
    assert server.started_tls is True
    assert "Subject: SCRAVA: Aviso" in server.sent[0][2]


def test_sender_falls_back_to_shared_mail(monkeypatch):
    _patch_smtp(monkeypatch)
    monkeypatch.setattr(email_ops, "_notification_settings", _settings(sender=""))

    email_ops.enviar_correo_sistema("dest@example.com", "Asunto", "Cuerpo")

    assert FakeSMTP.instances[-1].sent[0][0] == "shared@example.com"


def test_send_to_default_recipients_uses_configured_list(monkeypatch):
    monkeypatch.setattr(email_ops, "_notification_settings", _settings())
    calls: list[tuple[str, str, str]] = []

    def fake_send(destinatario, asunto, mensaje):
        calls.append((destinatario, asunto, mensaje))

    monkeypatch.setattr(email_ops, "enviar_correo_sistema", fake_send)

    email_ops.send_to_default_recipients("Asunto", "Mensaje")

    assert [call[0] for call in calls] == ["one@example.com", "two@example.com"]
    assert all(call[1:] == ("Asunto", "Mensaje") for call in calls)


def test_listener_uses_configured_cc_and_defaults(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(email_ops, "notifications_db", tmp_path / "notifications.db")
    monkeypatch.setattr(email_ops, "_notification_settings", _settings())
    email_ops.crear_tabla_notificaciones()
    email_ops.add_notification("demo_event", "Demo", "", "Asunto", "Mensaje")

    calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        email_ops,
        "enviar_correo_sistema",
        lambda destinatario, asunto, mensaje: calls.append(
            (destinatario, asunto, mensaje)
        ),
    )

    email_ops.notification_event_listener("demo_event")(
        {"event": "demo_event", "data": {}}
    )

    recipients = [call[0] for call in calls]
    assert recipients == ["one@example.com", "two@example.com", "audit@example.com"]
    assert "equipo.bi@ceven.com" not in recipients
