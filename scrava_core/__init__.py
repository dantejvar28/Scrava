"""Scrava core: runtime, configuration and shared application framework.

The core is a reusable, profile-agnostic package. It never imports a client
profile and it never resolves data or credentials relative to ``__file__``;
deployments describe their layout through :mod:`scrava_core.runtime` and
``scrava.toml``.

Profiles should import from :mod:`scrava_core.api`, not from internal modules.
"""

from __future__ import annotations

__version__ = "0.18.03"

__all__ = ["__version__"]
