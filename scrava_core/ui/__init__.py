"""Reusable UI building blocks for the Scrava core.

The theme helpers are pure functions except :func:`apply_theme`, which renders
the generated CSS into the active Streamlit app. Branding comes from
``scrava.toml`` so no client-specific colour, logo or name lives in the core.
"""

from __future__ import annotations

from scrava_core.ui.theme import (
    apply_theme,
    build_theme_css,
    get_theme_colors,
    logo_data_uri,
)

__all__ = [
    "apply_theme",
    "build_theme_css",
    "get_theme_colors",
    "logo_data_uri",
]
