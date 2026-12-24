"""Tests for the core process supervisor package.

The supervisor moved from the legacy ``admin/`` package into
``scrava_core.supervisor``. These tests pin its public entry points and the
runtime paths it uses for configuration, state and logs.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import app_admin_cli
import scrava_core.supervisor
from textual.app import App
from textual.widgets import OptionList

from scrava_core import updates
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


def test_ref_screen_is_a_modal_with_continue_and_cancel():
    assert issubclass(tui.RefScreen, tui.ModalScreen)
    assert callable(tui.RefScreen.selected_ref)
    assert callable(tui.RefScreen.action_cancel)


def test_ref_screen_preselects_default_ref_and_returns_the_choice():
    component = updates.UpdateComponent(
        id="core",
        label="Scrava Core",
        refs=("main", "develop"),
        default_ref="develop",
    )
    results: list[str | None] = []

    async def scenario() -> None:
        app = App()
        async with app.run_test() as pilot:
            app.push_screen(
                tui.RefScreen(component, ["main", "develop"]), results.append
            )
            await pilot.pause()
            options = app.screen.query_one("#ref-list", OptionList)
            assert options.highlighted == 1
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())

    assert results == ["develop"]


def test_ref_screen_escape_cancels_the_update():
    component = updates.UpdateComponent(id="core", label="Scrava Core")
    results: list[str | None] = []

    async def scenario() -> None:
        app = App()
        async with app.run_test() as pilot:
            app.push_screen(tui.RefScreen(component, ["main"]), results.append)
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(scenario())

    assert results == [None]


def test_admin_tui_has_the_ref_flow_entrypoints():
    for name in (
        "_handle_updates",
        "_list_refs_worker",
        "_begin_ref_screens",
        "_next_ref_screen",
        "_handle_ref_choice",
        "_cancel_updates",
        "_start_updates",
    ):
        assert callable(getattr(tui.AdminTUI, name)), name


def test_ref_plan_skips_components_without_refs():
    with_default = updates.UpdateComponent(
        id="core", label="Core", default_ref="main"
    )
    without_default = updates.UpdateComponent(id="profile", label="Profile")
    pickable = updates.UpdateComponent(
        id="extra", label="Extra", refs=("main", "develop")
    )

    pickers, preset = tui._build_ref_plan(
        [with_default, without_default, pickable],
        {"core": [], "profile": [], "extra": ["main", "develop"]},
    )

    assert [component.id for component, _ in pickers] == ["extra"]
    assert pickers[0][1] == ["main", "develop"]
    assert preset == {"core": "main"}


def test_ref_plan_falls_back_when_no_refs_are_listed():
    component = updates.UpdateComponent(id="core", label="Core", default_ref="v0.15.0")

    pickers, preset = tui._build_ref_plan([component], {})

    assert pickers == []
    assert preset == {"core": "v0.15.0"}


def test_ref_plan_filters_invalid_refs():
    component = updates.UpdateComponent(id="core", label="Core")

    pickers, preset = tui._build_ref_plan(
        [component], {"core": ["main", "feature/x", "bad ref", "..", "v1.0"]}
    )

    assert [refs for _, refs in pickers] == [["main", "feature/x", "v1.0"]]
    assert preset == {}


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


def test_cli_main_verifies_users_table_before_tui(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr("sys.argv", ["app_admin_cli.py"])
    monkeypatch.setattr(cli, "initialize_users_table", lambda: calls.append("users") or True)
    monkeypatch.setattr(cli, "run_tui", lambda: calls.append("tui") or 0)

    assert cli.main() == 0
    assert calls == ["users", "tui"]


def test_cli_initialize_app_components_verifies_users_table(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(cli, "initialize_required_directories", lambda: calls.append("dirs"))
    monkeypatch.setattr(cli, "initialize_users_table", lambda: calls.append("users") or True)
    monkeypatch.setattr(cli, "initialize_scravalink_components", lambda: calls.append("scravalink"))

    cli.initialize_app_components()

    assert calls == ["dirs", "users", "scravalink"]


def test_cli_initialize_users_table_handles_db_error(monkeypatch):
    import scrava_core.auth.sqlserver as auth_sqlserver

    def _fail(*_args, **_kwargs):
        raise RuntimeError("db offline")

    monkeypatch.setattr(auth_sqlserver, "ensure_users_table", _fail)

    assert cli.initialize_users_table() is False
