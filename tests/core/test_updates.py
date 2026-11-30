"""Tests for the optional component update service."""

from __future__ import annotations

import subprocess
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


def write_lines(tmp_path: Path, lines: list[str]) -> updates.UpdateConfig:
    config_path = tmp_path / "config" / "scrava.toml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("\n".join(lines), encoding="utf-8")
    return updates.load_update_config(app_root=tmp_path, config_path=config_path)


REPO = "https://example.com/Scrava.git"


def refs_config_lines(
    *,
    refs: str = '["main", "v0.15.0"]',
    default_ref: str | None = 'default_ref = "main"',
) -> list[str]:
    lines = [
        "[updates]",
        "enabled = true",
        "",
        "[updates.components.core]",
        'label = "Core"',
        'command = ["python", "-c", "import sys; print(\'|\'.join(sys.argv[1:]))", "{ref}", "{repo}"]',
        f'repo = "{REPO}"',
        'remote = "upstream"',
        f"refs = {refs}",
        "timeout = 30",
    ]
    if default_ref is not None:
        lines.append(default_ref)
    return lines


def test_parses_repo_remote_refs_and_default_ref(tmp_path):
    config = write_lines(tmp_path, refs_config_lines())

    component = config.components[0]

    assert component.repo == REPO
    assert component.remote == "upstream"
    assert component.refs == ("main", "v0.15.0")
    assert component.default_ref == "main"


def test_ref_defaults_are_backward_compatible(tmp_path):
    config = load(tmp_path)

    for component in config.components:
        assert component.repo is None
        assert component.remote == "origin"
        assert component.refs == ()
        assert component.default_ref is None


@pytest.mark.parametrize(
    "ref",
    ["main", "feature/x", "v0.15.0", "release_1.2", "a", "0.1"],
)
def test_validate_ref_accepts_git_names(ref):
    assert updates.validate_ref(ref) == ref


@pytest.mark.parametrize(
    ("ref", "message"),
    [
        ("", "vacía"),
        ("   ", "vacía"),
        ("..", r"\.\."),
        ("main//x", "//"),
        ("release/", "terminar en '/'"),
        ("release.lock", ".lock"),
        ("HEAD@{1}", r"@\{"),
        ("main\\x", "barras invertidas"),
        ("bad ref", "inválida"),
        ("-main", "inválida"),
        ("main;rm", "inválida"),
    ],
)
def test_validate_ref_rejects_invalid_names(ref, message):
    with pytest.raises(updates.UpdateError, match=message):
        updates.validate_ref(ref)


def test_config_rejects_invalid_ref(tmp_path):
    with pytest.raises(updates.UpdateError, match="inválida"):
        write_lines(tmp_path, refs_config_lines(refs='["bad ref"]'))


def test_config_rejects_default_ref_outside_refs(tmp_path):
    with pytest.raises(updates.UpdateError, match="no está en"):
        write_lines(
            tmp_path,
            refs_config_lines(refs='["main", "v0.15.0"]', default_ref='default_ref = "dev"'),
        )


def test_config_validates_default_ref(tmp_path):
    with pytest.raises(updates.UpdateError, match="inválida"):
        write_lines(tmp_path, refs_config_lines(refs="[]", default_ref='default_ref = "bad ref"'))


def test_list_component_refs_prefers_static_refs(monkeypatch):
    def fail(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("subprocess.run must not be called for static refs")

    monkeypatch.setattr(updates.subprocess, "run", fail)
    component = updates.UpdateComponent(
        id="core", label="Core", refs=("main", "v0.15.0"), repo=REPO
    )

    assert updates.list_component_refs(component) == ["main", "v0.15.0"]


def test_list_component_refs_reads_remote_heads_and_tags(monkeypatch):
    calls: list[tuple[list[str], dict]] = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        stdout = "\n".join(
            [
                "1\trefs/heads/main",
                "2\trefs/heads/dev",
                "3\trefs/tags/v1.0.0",
                "4\trefs/tags/v1.0.0^{}",
                "5\trefs/tags/v0.9.0",
                "6\trefs/pull/7/head",
            ]
        )
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(updates.subprocess, "run", fake_run)
    component = updates.UpdateComponent(id="core", label="Core", repo=REPO)

    refs = updates.list_component_refs(component, timeout=5)

    assert refs == ["dev", "main", "v0.9.0", "v1.0.0"]
    assert calls[0][0] == ["git", "ls-remote", "--heads", "--tags", REPO]
    assert calls[0][1]["timeout"] == 5
    assert "shell" not in calls[0][1]


def test_list_component_refs_uses_local_remote_heads_only(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        stdout = "\n".join(
            [
                "1\trefs/heads/main",
                "2\trefs/heads/main",
                "3\trefs/heads/release/1.0",
                "4\trefs/tags/v9.0.0",
            ]
        )
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(updates.subprocess, "run", fake_run)
    component = updates.UpdateComponent(
        id="profile", label="Perfil", cwd=tmp_path, remote="upstream"
    )

    refs = updates.list_component_refs(component)

    assert refs == ["main", "release/1.0"]
    assert calls == [["git", "-C", str(tmp_path), "ls-remote", "--heads", "upstream"]]


@pytest.mark.parametrize(
    "effect",
    [
        subprocess.CompletedProcess(["git"], 128, stdout="", stderr="boom"),
        OSError("git not found"),
        subprocess.TimeoutExpired(["git"], 10),
    ],
)
def test_list_component_refs_returns_empty_on_failure(monkeypatch, effect):
    def fake_run(command, **kwargs):
        if isinstance(effect, Exception):
            raise effect
        return subprocess.CompletedProcess(command, effect.returncode, stdout="", stderr="")

    monkeypatch.setattr(updates.subprocess, "run", fake_run)
    component = updates.UpdateComponent(id="core", label="Core", repo=REPO)

    assert updates.list_component_refs(component) == []


def test_list_component_refs_without_repo_or_cwd_is_empty():
    component = updates.UpdateComponent(id="core", label="Core")

    assert updates.list_component_refs(component) == []


def test_run_updates_substitutes_ref_and_repo(tmp_path):
    config = write_lines(tmp_path, refs_config_lines())

    result = updates.run_updates(["core"], config=config)[0]

    assert result.ok is True
    assert result.ref == "main"
    assert result.output.strip() == f"main|{REPO}"


def test_run_updates_honours_explicit_ref_choice(tmp_path):
    config = write_lines(tmp_path, refs_config_lines())

    result = updates.run_updates(["core"], config=config, refs={"core": "v0.15.0"})[0]

    assert result.ref == "v0.15.0"
    assert result.output.strip().startswith("v0.15.0|")


def test_dry_run_shows_substituted_command(tmp_path):
    config = write_lines(tmp_path, refs_config_lines())

    result = updates.run_updates(["core"], config=config, dry_run=True)[0]

    assert result.ok is True
    assert result.ref == "main"
    assert "{ref}" not in result.output
    assert "{repo}" not in result.output
    assert result.output.endswith(f"main {REPO}")


def test_run_updates_requires_ref_for_placeholder(tmp_path):
    config = write_lines(
        tmp_path,
        [
            "[updates]",
            "enabled = true",
            "",
            "[updates.components.core]",
            'label = "Core"',
            'command = ["git", "checkout", "{ref}"]',
        ],
    )

    with pytest.raises(updates.UpdateError, match="referencia"):
        updates.run_updates(["core"], config=config)


def test_run_updates_rejects_ref_outside_static_refs(tmp_path):
    config = write_lines(tmp_path, refs_config_lines())

    with pytest.raises(updates.UpdateError, match="no está permitida"):
        updates.run_updates(["core"], config=config, refs={"core": "dev"})


def test_run_updates_rejects_invalid_ref(tmp_path):
    config = write_lines(tmp_path, refs_config_lines(refs="[]", default_ref=None))

    with pytest.raises(updates.UpdateError, match="inválida"):
        updates.run_updates(["core"], config=config, refs={"core": "bad ref"})


def test_run_updates_requires_repo_for_placeholder(tmp_path):
    config = write_lines(
        tmp_path,
        [
            "[updates]",
            "enabled = true",
            "",
            "[updates.components.core]",
            'label = "Core"',
            'command = ["git", "clone", "{repo}"]',
        ],
    )

    with pytest.raises(updates.UpdateError, match="repo"):
        updates.run_updates(["core"], config=config)


def test_run_updates_without_refs_keeps_ref_none(tmp_path):
    config = load(tmp_path)

    result = updates.run_updates(["ok"], config=config)[0]

    assert result.ok is True
    assert result.ref is None
