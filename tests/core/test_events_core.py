"""Core contract for the event bus and the notification store.

The event bus and the notification/e-mail modules live in
``scrava_core.events`` and ``scrava_core.notifications``. These tests pin three
properties:

* the core packages re-export the *same* objects as their implementation
  modules;
* ``notificable`` emits the documented payload and returns the result;
* importing the core event layer is cheap: no Streamlit, no SQL Server driver,
  and the notification store lives under the runtime ``data_dir``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import scrava_core.events as core_events
import scrava_core.events.bus as core_bus
import scrava_core.events.event_registry as core_event_registry
import scrava_core.events.registry as core_registry
import scrava_core.notifications as core_notifications
import scrava_core.notifications.email as core_email

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_isolated(script: str, extra_env: dict[str, str] | None = None):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(REPO_ROOT), env.get("PYTHONPATH")) if part
    )
    if extra_env:
        env.update(extra_env)

    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


# ---------------------------------------------------------------------------
# Package wiring
# ---------------------------------------------------------------------------


def test_event_package_reexports_the_implementation_objects():
    assert core_events.EventBus is core_bus.EventBus
    assert core_events.event_bus is core_bus.event_bus
    assert core_events.notificable is core_registry.notificable
    assert (
        core_events.register_notification_listeners
        is core_event_registry.register_notification_listeners
    )
    assert (
        core_events.reload_notification_listeners
        is core_event_registry.reload_notification_listeners
    )
    assert (
        core_events.get_project_notification_events
        is core_event_registry.get_project_notification_events
    )


def test_notifications_package_shares_the_email_module_state():
    # Module-level state (notifications_db, _notification_settings) must be
    # shared between the package and the implementation module.
    assert core_notifications.notifications_db == core_email.notifications_db
    assert (
        core_notifications.enviar_correo_sistema is core_email.enviar_correo_sistema
    )


def test_packages_export_the_public_names():
    assert core_events.notificable is core_registry.notificable
    assert core_events.event_bus is core_bus.event_bus
    assert core_events.register_notification_listeners is (
        core_event_registry.register_notification_listeners
    )
    assert core_notifications.enviar_correo_sistema is core_email.enviar_correo_sistema
    assert core_notifications.get_notifications is core_email.get_notifications


# ---------------------------------------------------------------------------
# Behaviour
# ---------------------------------------------------------------------------


@pytest.fixture()
def bus_listener():
    """Subscribe a recorder to the global bus and always clean it up."""

    received: list[dict] = []

    def listener(payload):
        received.append(payload)

    core_bus.event_bus.subscribe("test.core.notificable", listener)
    try:
        yield received
    finally:
        core_bus.event_bus.clear_event_listeners("test.core.notificable")


def test_notificable_emits_and_returns_the_wrapped_result(bus_listener):
    @core_events.notificable("test.core.notificable")
    def transfer(client, amount=0):
        return amount * 2

    result = transfer("ACME", 5)

    assert result == 10
    assert len(bus_listener) == 1

    payload = bus_listener[0]
    assert payload["event"] == "test.core.notificable"
    assert "timestamp" in payload

    data = payload["data"]
    assert data["function"] == "transfer"
    assert data["result"] == 10
    # Positional arguments are normalised to parameter names for conditions.
    assert data["kwargs"] == {"client": "ACME", "amount": 5}


def test_notificable_supports_notify_false(bus_listener):
    @core_events.notificable("test.core.notificable")
    def read_only(client):
        return client.upper()

    assert read_only("acme", notify=False) == "ACME"
    assert bus_listener == []


def test_notificable_emits_the_error_event_and_reraises():
    errors: list[dict] = []

    @core_events.notificable(
        "test.core.notificable.ok", error_event="test.core.notificable.error"
    )
    def failing(client):
        raise ValueError("boom")

    core_bus.event_bus.subscribe("test.core.notificable.error", errors.append)
    try:
        with pytest.raises(ValueError, match="boom"):
            failing("ACME")
    finally:
        core_bus.event_bus.clear_event_listeners("test.core.notificable.error")

    assert len(errors) == 1
    assert errors[0]["data"]["error"] == "boom"
    # The error payload keeps the raw call arguments (no normalisation).
    assert errors[0]["data"]["args"] == ("ACME",)
    assert errors[0]["data"]["kwargs"] == {}


def test_get_project_notification_events_scans_the_given_root(tmp_path: Path):
    module = tmp_path / "sample_module.py"
    module.write_text(
        "from scrava_core.events.registry import notificable\n"
        "\n"
        "\n"
        "@notificable('demo.event', error_event='demo.error')\n"
        "def publish(client, year=2026):\n"
        "    return client\n",
        encoding="utf-8",
    )

    events = core_event_registry.get_project_notification_events(root=tmp_path)

    assert [event["event"] for event in events] == ["demo.event"]
    assert events[0]["module"] == "sample_module.py"
    assert events[0]["function"] == "publish"
    assert events[0]["kwargs"] == ["client", "year"]
    assert events[0]["accepts_any_kwargs"] is False


# ---------------------------------------------------------------------------
# Import hygiene and runtime paths
# ---------------------------------------------------------------------------


def test_notification_store_uses_the_runtime_data_dir(tmp_path: Path):
    script = "\n".join(
        [
            "import json",
            "import scrava_core.notifications.email as email",
            "print(json.dumps({",
            "    'db': str(email.notifications_db),",
            "    'credentials': str(email.email_credentials),",
            "}))",
        ]
    )

    result = _run_isolated(script, {"SCRAVA_HOME": str(tmp_path)})

    assert result.returncode == 0, result.stderr
    paths = json.loads(result.stdout.strip().splitlines()[-1])
    assert Path(paths["db"]) == (tmp_path / "Data" / "notifications.db").resolve()
    assert Path(paths["credentials"]) == (
        tmp_path / "LoginDB" / "MailLogin.env"
    ).resolve()


def test_core_events_import_does_not_import_streamlit_or_pyodbc():
    script = "\n".join(
        [
            "import sys",
            "import scrava_core.events",
            "import scrava_core.notifications.email",
            "unexpected = sorted(",
            "    name for name in ('streamlit', 'pyodbc') if name in sys.modules",
            ")",
            "if unexpected:",
            "    print('unexpected imports: ' + ', '.join(unexpected))",
            "    raise SystemExit(1)",
        ]
    )

    result = _run_isolated(script)

    assert result.returncode == 0, (
        "Importing the core event layer must not drag in Streamlit or pyodbc.\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
