"""Tests for the optional component update service."""

from __future__ import annotations

from pathlib import Path

import pytest

from scrava_core import updates


def write_config(tmp_path: Path, enabled: bool = True) -> Path:
    config = tmp_path / "config" / "scrava.toml"
    config.parent.mkdir(parents=True)
    config.write_text(
        "\n".join(
            [
                "[updates]",
                f"enabled = {str(enabled).lower()}",
                "",
                "[updates.components.ok]",
                'label = "OK"',
                'command = ["python", "-c", "print(\'updated\')"]',
                "timeout = 30",
                "",
                "[updates.components.fail]",
                'label = "Fail"',
                'command = ["python", "-c", "raise SystemExit(2)"]',
                "timeout = 30",
                "",
                "[updates.components.dirty]",
                'label = "Dirty"',
                'command = ["python", "-c", "print(\'no\')"]',
                "requires_clean_git = true",
                "timeout = 30",
            ]
        ),
        encoding="utf-8",
    )
    return config


def load(tmp_path: Path, enabled: bool = True) -> updates.UpdateConfig:
    config = write_config(tmp_path, enabled=enabled)
    return updates.load_update_config(app_root=tmp_path, config_path=config)


def test_loads_components(tmp_path):
    config = load(tmp_path)

    assert config.enabled is True
    assert [component.id for component in config.components] == ["ok", "fail", "dirty"]
    assert config.components[0].label == "OK"
    assert config.components[0].timeout == 30


def test_component_can_be_disabled(tmp_path):
    config_path = tmp_path / "config" / "scrava.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        "\n".join(
            [
                "[updates]",
                "enabled = true",
                "",
                "[updates.components.hidden]",
                'label = "Hidden"',
                'command = ["python", "-c", "print(1)"]',
                "enabled = false",
                "",
                "[updates.components.visible]",
                'label = "Visible"',
                'command = ["python", "-c", "print(1)"]',
            ]
        ),
        encoding="utf-8",
    )

    config = updates.load_update_config(app_root=tmp_path, config_path=config_path)

    assert [component.id for component in config.components] == ["visible"]


def test_enabled_must_be_boolean(tmp_path):
    config_path = tmp_path / "config" / "scrava.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text('[updates]\nenabled = "false"\n', encoding="utf-8")

    with pytest.raises(updates.UpdateError, match="booleano"):
        updates.load_update_config(app_root=tmp_path, config_path=config_path)


def test_disabled_config_raises_on_run(tmp_path):
    config = load(tmp_path, enabled=False)

    with pytest.raises(updates.UpdateError, match="deshabilitadas"):
        updates.run_updates(["ok"], config=config)


def test_dry_run_does_not_execute(tmp_path):
    config = load(tmp_path)

    results = updates.run_updates(["ok"], config=config, dry_run=True)

    assert len(results) == 1
    assert "print" in results[0].output
    assert results[0].ok is True


def test_runs_selected_components_and_reports_failures(tmp_path):
    config = load(tmp_path)

    results = updates.run_updates(["ok", "fail"], config=config)

    assert [result.component_id for result in results] == ["ok", "fail"]
    assert results[0].ok is True
    assert "updated" in results[0].output
    assert results[1].ok is False
    assert results[1].returncode == 2


def test_all_expands_to_every_component(tmp_path):
    config = load(tmp_path)

    results = updates.run_updates(["all"], config=config, dry_run=True)

    assert [result.component_id for result in results] == ["ok", "fail", "dirty"]


def test_clean_git_guard_blocks_non_repository(tmp_path):
    config = load(tmp_path)
    dirty = next(component for component in config.components if component.id == "dirty")

    result = updates.run_updates(["dirty"], config=config)[0]

    assert result.ok is False
    assert "git" in result.output.lower()
    assert dirty.requires_clean_git is True
