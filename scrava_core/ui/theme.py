"""Branding-driven CSS for the Scrava application shell.

The core ships neutral branding. Profiles override colours, logo and titles in
``scrava.toml`` and the shell adapts without touching this module. All colours
used by the generated stylesheet come from the supplied branding object, so no
client-specific palette is baked into the core.

:func:`build_theme_css` is a pure function. :func:`apply_theme` is the only
function that talks to Streamlit, and it imports Streamlit lazily so this
module has no import-time side effects.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Protocol

__all__ = [
    "build_theme_css",
    "apply_theme",
    "get_theme_colors",
    "logo_data_uri",
]


class BrandingLike(Protocol):
    """Duck-typed subset of :class:`scrava_core.config.BrandingConfig`."""

    primary_color: str
    background_color: str
    secondary_background_color: str
    text_color: str


_DEFAULT_COLORS = {
    "primary_color": "#2F5D8C",
    "background_color": "#FFFFFF",
    "secondary_background_color": "#F2F5F9",
    "text_color": "#1F2933",
}

_LOGO_MIME_TYPES = {
    ".apng": "image/apng",
    ".avif": "image/avif",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
}


def _color(branding: Any, name: str) -> str:
    """Read a branding colour, falling back to the neutral core default."""
    value = getattr(branding, name, None)
    if value is None:
        return _DEFAULT_COLORS[name]

    text = str(value).strip()
    return text or _DEFAULT_COLORS[name]


def get_theme_colors(branding: Any) -> dict[str, str]:
    """Return the four base branding colours used by the shell CSS."""
    return {name: _color(branding, name) for name in _DEFAULT_COLORS}


def _token(branding: Any, name: str, fallback: str) -> str:
    """Read an optional design token, falling back to ``fallback``."""
    value = getattr(branding, name, None)
    if value is None:
        return fallback
    text = str(value).strip()
    return text or fallback


def build_theme_css(branding: BrandingLike | Any) -> str:
    """Build the application shell CSS from ``branding``.

    The stylesheet covers button/form/expander/dataframe shadows, the animated
    form glow, tabs and generic helper classes that hide the sidebar or the
    Streamlit developer tools when a page needs a focused shell.
    """
    colors = get_theme_colors(branding)
    primary = colors["primary_color"]
    background = colors["background_color"]
    secondary = colors["secondary_background_color"]
    text = colors["text_color"]
    shadow = _token(branding, "shadow_color", "#E2E8F0")
    glow = _token(branding, "form_glow_color", "#E2E8F0")
    tab_background = _token(branding, "tab_background_color", background)
    tab_selected = _token(
        branding, "tab_selected_background_color", primary
    )

    return f"""
<style>
:root {{
    --scrava-primary: {primary};
    --scrava-background: {background};
    --scrava-secondary-background: {secondary};
    --scrava-text: {text};
}}

/* Base surface */
.stApp {{
    background-color: {background};
    color: {text};
}}

/* Buttons */
button[kind="primary"],
button[kind="secondary"],
.stButton > button,
.stFormSubmitButton > button {{
    box-shadow: 0px 2px 6px {shadow} !important;
    transition: box-shadow 0.2s ease-in-out;
}}

.stButton > button:hover,
.stFormSubmitButton > button:hover {{
    box-shadow: 0px 4px 10px {shadow} !important;
}}

/* Forms: glow frame */
.stForm {{
    position: relative;
    border-radius: 10px !important;
    padding: 20px !important;
    margin-top: 10px !important;
    background: {background} !important;
    overflow: hidden;
}}

.stForm::before {{
    content: "";
    position: absolute;
    inset: -150%;
    background: conic-gradient(
        from 0deg,
        transparent,
        transparent,
        {glow},
        transparent,
        transparent
    );
    animation: scravaRotateGlow 4s linear infinite;
    z-index: 0;
    filter: blur(12px);
    opacity: 1;
}}

.stForm::after {{
    content: "";
    position: absolute;
    inset: 2px;
    background: {background};
    border-radius: inherit;
    z-index: 1;
}}

.stForm > * {{
    position: relative;
    z-index: 2;
}}

@keyframes scravaRotateGlow {{
    from {{
        transform: rotate(0deg);
    }}
    to {{
        transform: rotate(360deg);
    }}
}}

/* Expanders */
.stExpander {{
    box-shadow: 0px 2px 6px {shadow} !important;
    border-radius: 10px !important;
    margin-top: 8px;
    transition: box-shadow 0.2s ease-in-out;
}}

.stExpander:hover {{
    box-shadow: 0px 4px 12px {shadow} !important;
}}

[data-testid="stExpander"] summary {{
    font-weight: 600 !important;
}}

/* Dataframes */
[data-testid="stDataFrame"] {{
    box-shadow: 0px 2px 6px {shadow} !important;
    border-radius: 10px !important;
    overflow: hidden !important;
    margin-top: 10px !important;
}}

[data-testid="stDataFrame"]:hover {{
    box-shadow: 0px 4px 12px {shadow} !important;
}}

[data-testid="stDataFrame"] table {{
    border-collapse: separate !important;
    border-spacing: 0 !important;
}}

[data-testid="stDataFrame"] td,
[data-testid="stDataFrame"] th {{
    border: none !important;
}}

/* Tabs */
.stTabs [role="tablist"] {{
    gap: 8px;
}}

.stTabs [data-testid="stTab"] {{
    height: 50px;
    white-space: pre-wrap;
    background-color: {tab_background} !important;
    color: {text} !important;
    border-radius: 10px 10px 0 0 !important;
    overflow: hidden;
    padding: 10px 20px !important;
    font-weight: 600;
    font-size: 16px;
}}

.stTabs [data-testid="stTab"][aria-selected="true"] {{
    background-color: {tab_selected} !important;
    color: {text} !important;
}}

/* Shell helpers. Add the class to a wrapper (for example a login page) to
   hide the sidebar without affecting the rest of the application. */
.scrava-hide-sidebar [data-testid="stSidebar"],
.scrava-hide-sidebar [data-testid="collapsedControl"],
.scrava-hide-login [data-testid="stSidebar"],
.scrava-hide-login [data-testid="collapsedControl"] {{
    display: none !important;
}}

/* Optional helper for production deployments: hide Streamlit developer
   tools while keeping the header (and its sidebar expand button) usable. */
.scrava-hide-devtools [data-testid="stMainMenu"],
.scrava-hide-devtools [data-testid="stAppDeployButton"] {{
    display: none !important;
}}
</style>
""".strip()


def apply_theme(branding: BrandingLike | Any) -> None:
    """Render the generated stylesheet into the active Streamlit app."""
    import streamlit as st

    st.markdown(build_theme_css(branding), unsafe_allow_html=True)


def logo_data_uri(path: str | Path) -> str | None:
    """Return ``path`` as a base64 data URI, or ``None`` if it is missing."""
    if path is None:
        return None

    logo_path = Path(path)
    if not logo_path.is_file():
        return None

    try:
        payload = logo_path.read_bytes()
    except OSError:
        return None

    mime = _LOGO_MIME_TYPES.get(logo_path.suffix.lower(), "application/octet-stream")
    encoded = base64.b64encode(payload).decode("ascii")
    return f"data:{mime};base64,{encoded}"
