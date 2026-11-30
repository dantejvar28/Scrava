---
name: scrava-profiles
description: Use this skill when creating or modifying a Scrava profile package (pages, modules, operations, queries, assets and ProfileManifest) or when configuring [app].profile_package. Covers the profile/core contract, package layout, page/operation ids, assets, tests and core updates.
---

# Skill: Scrava Profiles

A profile is the deployment-specific part of a Scrava application. It is a
separate importable Python package; the core never imports it at module import
time.

## Contract

A profile package exposes either:

- `PROFILE = ProfileManifest(...)`, or
- `def get_profile() -> ProfileManifest`.

```python
# acme_profile/profile.py
from scrava_core.api import ProfileManifest

PROFILE = ProfileManifest(
    id="acme",
    name="Acme",
    core_version=">=0.14,<1.0",
    page_packages=("acme_profile.pages",),
    operation_packages=("acme_profile.operations",),
    home_page="profile.home",
    enabled_integrations=(),
    module_packages=("acme_profile.modules",),
    query_directory="queries",
    assets_directory="assets",
)
```

```python
# acme_profile/__init__.py
from .profile import PROFILE
```

```toml
# config/scrava.toml
[app]
profile_package = "acme_profile"
```

The core loads the configured package with
`scrava_core.profile.load_profile(config)`, reads `PROFILE`/`get_profile()` and
validates it. It does not scan folders by prefix and does not know the package
name in advance.

## Recommended layout

```text
acme_profile/
├── __init__.py
├── profile.py
├── pages/
├── modules/
├── operations/
├── queries/
└── assets/
```

- `pages/`: `PAGE_CONFIG` + `Show()`.
- `modules/`: reusable business logic, no Streamlit UI.
- `operations/`: `OPERATION_CONFIG` + `main()`/`run()`.
- `queries/`: business SQL.
- `assets/`: branding and images.

## Manifest fields

| Field | Purpose |
|---|---|
| `id` | Stable unique profile id. |
| `name` | Human-readable name. |
| `core_version` | Supported core range. |
| `page_packages` | Packages scanned for pages. |
| `operation_packages` | Packages scanned for operations. |
| `home_page` | Landing page id. |
| `enabled_integrations` | Optional integrations to enable. |
| `module_packages` | Profile business module packages. |
| `query_directory` | SQL directory from the profile package. |
| `assets_directory` | Assets directory from the profile package. |

## Page ids

- Core pages: `core.*`.
- Profile pages: `profile.*`.
- `PAGE_CONFIG` requires `id`, `title`, `visible`, `MinRolAccess`; `priority`,
  `group` and `legacy_titles` are optional.
- Do not reuse an id or a title from another page.

## Operation ids

- `OPERATION_CONFIG` requires a stable `id` and a friendly `name`.
- The scheduler executes `python -m <module>`.
- Keep logs plain ASCII and provide a controlled `if __name__ == "__main__":`
  entry point.

## Assets and queries

Use `resolve_profile_path(profile, package_name, relative_path)` to locate files.
It checks the profile package first and falls back to the deployment root.
Prefer package-relative assets over absolute paths.

## Import boundary

Profile code should import the public API:

```python
from scrava_core.api import db, ui, navigation, events, notifications, ProfileManifest
```

Do not import core internals outside `scrava_core.api`. If something is missing,
extend the public API instead of reaching into a private module.

## Tests

- Import every page and operation in a smoke test.
- Assert page ids are unique.
- Validate the manifest.
- Run the profile tests against the pinned core tag.
- Keep tests in the profile repository.

## Core updates

The profile pins a tag:

```toml
dependencies = [
  "scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.16.0",
]
```

Update by changing the pin, reinstalling, running tests and applying core
migrations if needed. Never patch core source inside the profile repository.

## Creating a profile from scratch

Fastest path (no clone): `curl -fsSL https://raw.githubusercontent.com/dantejvar28/Scrava/main/scripts/new-profile.sh | sh -s -- acme_profile`
(PowerShell: `scripts/new-profile.ps1`). It generates steps 1-4 below plus the
pinned `pyproject.toml`. Bump `DEFAULT_REF` in both scripts on each release.
Manual steps:

1. Create the package and `profile.py`.
2. Create `pages/`, `modules/`, `operations/`, `queries/`, `assets/`.
3. Set `[app].profile_package` in `config/scrava.toml`.
4. Add a smoke test for page and operation discovery.
5. Add the profile to CI with a pinned core version.
6. Keep `LoginDB/` and `Data/` out of git.
