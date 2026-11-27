"""Tests for the core process supervisor package.

The supervisor moved from the legacy ``admin/`` package into
``scrava_core.supervisor``. These tests pin its public entry points and the
runtime paths it uses for configuration, state and logs.
"""

from __future__ import annotations

from pathlib import Path

import app_admin_cli
import scrava_core.supervisor
from scrava_core.runtime import resolve_runtime
from scrava_core.supervisor import cli, process_monitor, process_supervisor, tui


def test_supervisor_modules_are_importable():
    assert scrava_core.supervisor.__name__ == "scrava_core.supervisor"
    assert callable(cli.main)
    assert callable(process_supervisor.run_action)
    assert callable(process_monitor.run_monitor)
    assert callable(tui.run_tui)


def test_app_admin_cli_is_a_thin_wrapper():
    assert app_admin_cli.main is cli.main


def test_supervisor_paths_come_from_runtime(tmp_path: Path):
    runtime = resolve_runtime(app_root=tmp_path)
    paths = process_supervisor.resolve_paths(runtime)

    assert paths["base_dir"] == runtime.app_root
    assert paths["config_path"] == (
        runtime.app_root / "config" / "process_manager_config.json"
    )
    assert paths["state_path"] == runtime.data_dir / "process_manager_state.json"
    assert paths["logs_dir"] == runtime.data_dir / "logs"


def test_module_paths_use_the_deployment_runtime():
    runtime = resolve_runtime()

    assert process_supervisor.BASE_DIR == runtime.app_root
    assert process_supervisor.CONFIG_PATH.parent == runtime.config_path.parent
    assert process_supervisor.STATE_PATH.parent == runtime.data_dir
    assert process_supervisor.LOGS_DIR.parent == runtime.data_dir


def test_cli_uses_the_runtime_queries_directory():
    runtime = resolve_runtime()

    assert cli.APP_ROOT == runtime.app_root
    assert cli.RUNTIME.engine_queries_dir == runtime.engine_queries_dir


def test_ensure_dirs_creates_runtime_layout(monkeypatch, tmp_path: Path):
    config_path = tmp_path / "config" / "process_manager_config.json"
    state_path = tmp_path / "Data" / "process_manager_state.json"
    logs_dir = tmp_path / "Data" / "logs"

    monkeypatch.setattr(process_supervisor, "CONFIG_PATH", config_path)
    monkeypatch.setattr(process_supervisor, "STATE_PATH", state_path)
    monkeypatch.setattr(process_supervisor, "LOGS_DIR", logs_dir)

    process_supervisor.ensure_dirs()

    assert config_path.parent.is_dir()
    assert state_path.parent.is_dir()
    assert logs_dir.is_dir()


def test_default_services_come_from_config():
    services = process_supervisor.DEFAULT_CONFIG["services"]

    assert {"Scrava", "ScheduleService", "Scravalink"} <= set(services)
    assert services["ScheduleService"]["command"][-1] == (
        "scrava_core.scheduler.service"
    )
    assert services["Scravalink"]["command"][-1] == (
        "scrava_core.integrations.netsuite.updater"
    )


def test_update_binding_and_screen_exist():
    binding = next(binding for binding in tui.AdminTUI.BINDINGS if binding.key == "u")

    assert binding.action == "show_updates"
    assert issubclass(tui.UpdateScreen, tui.ModalScreen)
    assert callable(tui.AdminTUI.action_show_updates)


def test_read_log_tail_caps_huge_lines(monkeypatch, tmp_path: Path):
    log_path = tmp_path / "huge.log"
    log_path.write_bytes(b"X" * 5_000_000 + b"\nultima linea\n")
    monkeypatch.setattr(
        process_supervisor, "get_log_path", lambda service: log_path
    )

    lines = process_supervisor.read_log_tail("Scrava", 10)

    assert lines
    assert "ultima linea" in lines[-1]
    assert all(
        len(line) <= process_supervisor.MAX_LOG_LINE_CHARS + 4 for line in lines
    )
