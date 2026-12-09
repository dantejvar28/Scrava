"""Tests for the sidebar release notice helpers."""

from __future__ import annotations

import io
import json

import pytest

from scrava_core import release_check as rc


@pytest.fixture(autouse=True)
def reset_cache():
    rc._cache = None
    yield
    rc._cache = None


@pytest.mark.parametrize(
    ("candidate", "current", "expected"),
    [
        ("v0.18.02", "0.18.01", True),
        ("v0.18.02", "0.18.2", False),
        ("v0.18.02", "0.18.02", False),
        ("v0.18.01", "0.18.0", True),
        ("v0.19.0", "0.18.02", True),
        ("v0.18.0", "0.18.02", False),
        ("v1.0", "0.18.02", True),
        ("nightly", "0.18.02", False),
    ],
)
def test_is_newer(candidate, current, expected):
    assert rc.is_newer(candidate, current) is expected


def test_parse_version():
    assert rc.parse_version("latest") is None
    assert rc.parse_version("v0.18.02") == (0, 18, 2)


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_latest_release_parses_payload(monkeypatch):
    body = json.dumps(
        {"tag_name": "v0.18.02", "html_url": "https://github.com/o/r/releases/tag/v0.18.02"}
    ).encode()
    monkeypatch.setattr(rc.urllib.request, "urlopen", lambda *a, **k: _Response(body))
    info = rc.fetch_latest_release("o/r")
    assert info == rc.ReleaseInfo("v0.18.02", "https://github.com/o/r/releases/tag/v0.18.02")


def test_fetch_latest_release_swallows_errors(monkeypatch):
    def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(rc.urllib.request, "urlopen", boom)
    assert rc.fetch_latest_release("o/r") is None


def test_fetch_latest_release_rejects_foreign_url(monkeypatch):
    body = json.dumps({"tag_name": "v9.9.9", "html_url": "https://evil.example/x"}).encode()
    monkeypatch.setattr(rc.urllib.request, "urlopen", lambda *a, **k: _Response(body))
    assert rc.fetch_latest_release("o/r") is None


def test_available_update_and_cache(monkeypatch):
    calls = []

    def fake_fetch(repo):
        calls.append(repo)
        return rc.ReleaseInfo("v0.18.02", "https://github.com/o/r/releases/tag/v0.18.02")

    monkeypatch.setattr(rc, "fetch_latest_release", fake_fetch)
    monkeypatch.setattr(rc, "installed_version", lambda: "0.18.0")
    assert rc.available_update("o/r").tag == "v0.18.02"
    assert rc.available_update("o/r").tag == "v0.18.02"
    assert len(calls) == 1

    monkeypatch.setattr(rc, "installed_version", lambda: "0.18.2")
    assert rc.available_update("o/r") is None
