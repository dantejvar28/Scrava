"""Unit tests for :mod:`scrava_core.ui.theme`.

The CSS builder is pure and tested with a duck-typed branding object. The
Streamlit entry point is tested with a monkeypatched ``markdown`` call, so no
Streamlit runtime or page import is required.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace

import scrava_core.ui.theme as theme


BRANDING = SimpleNamespace(
    primary_color="#123456",
    background_color="#F0F0F0",
    secondary_background_color="#CCDDEE",
    text_color="#222222",
)

CLIENT_COLORS = ("#00010D", "#16376C", "#FDEFC1")


def test_build_theme_css_uses_branding_colors():
    css = theme.build_theme_css(BRANDING)

    assert BRANDING.primary_color in css
    assert BRANDING.background_color in css
    assert BRANDING.secondary_background_color in css
    assert BRANDING.text_color in css

    for client_color in CLIENT_COLORS:
        assert client_color not in css


def test_build_theme_css_uses_optional_design_tokens():
    branding = SimpleNamespace(
        primary_color="#123456",
        background_color="#F0F0F0",
        secondary_background_color="#CCDDEE",
        text_color="#222222",
        shadow_color="#ABCDEF",
        form_glow_color="#FEDCBA",
        tab_background_color="#111111",
        tab_selected_background_color="#222233",
    )

    css = theme.build_theme_css(branding)

    assert "box-shadow: 0px 2px 6px #ABCDEF" in css
    assert "#FEDCBA" in css
    assert "background-color: #111111" in css
    assert "background-color: #222233" in css


def test_build_theme_css_includes_shell_and_detection_helpers():
    css = theme.build_theme_css(BRANDING)

    assert "box-shadow" in css
    assert ".stForm::before" in css
    assert ".stExpander" in css
    assert '[data-testid="stDataFrame"]' in css
    assert ".stTabs" in css
    assert ".scrava-hide-sidebar" in css
    assert ".scrava-hide-login" in css


def test_build_theme_css_falls_back_to_neutral_defaults():
    css = theme.build_theme_css(SimpleNamespace())

    assert "#2F5D8C" in css
    assert "#FFFFFF" in css
    assert "#F2F5F9" in css
    assert "#1F2933" in css
    for client_color in CLIENT_COLORS:
        assert client_color not in css


def test_apply_theme_calls_streamlit_markdown(monkeypatch):
    calls: list[tuple[str, dict]] = []

    import streamlit as st

    def fake_markdown(body: str, **kwargs) -> None:
        calls.append((body, kwargs))

    monkeypatch.setattr(st, "markdown", fake_markdown)

    theme.apply_theme(BRANDING)

    assert len(calls) == 1
    body, kwargs = calls[0]
    assert body == theme.build_theme_css(BRANDING)
    assert kwargs["unsafe_allow_html"] is True


def test_logo_data_uri_reads_a_png(tmp_path):
    payload = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    logo = tmp_path / "logo.png"
    logo.write_bytes(payload)

    uri = theme.logo_data_uri(logo)

    expected = base64.b64encode(payload).decode("ascii")
    assert uri == f"data:image/png;base64,{expected}"


def test_logo_data_uri_returns_none_when_missing(tmp_path):
    assert theme.logo_data_uri(tmp_path / "missing.png") is None


def test_get_theme_colors_returns_all_four_values():
    colors = theme.get_theme_colors(BRANDING)

    assert colors == {
        "primary_color": "#123456",
        "background_color": "#F0F0F0",
        "secondary_background_color": "#CCDDEE",
        "text_color": "#222222",
    }
