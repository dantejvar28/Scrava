# Profiles

A **profile** is the deployment-specific part of a Scrava application. It owns
pages, modules, operations, SQL, assets and configuration. The core never imports
a profile at module import time.

## Contract

A profile is an importable Python package that exposes either:

- a module-level `PROFILE = ProfileManifest(...)`, or
- a `get_profile()` function that returns a `ProfileManifest`.

`ProfileManifest` is defined in `scrava_core.profile` and re-exported from
`scrava_core.api`.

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

## Enabling a profile

```toml
# config/scrava.toml
[app]
profile_package = "acme_profile"
```

The core imports the configured package and validates the manifest. It does not
scan directories by prefix and does not keep a list of known profiles. The
package name only has to be importable (use underscores, not hyphens).

## Bootstrapping a new profile (no clone)

`scripts/new-profile.sh` (Linux/macOS/Git Bash) and `scripts/new-profile.ps1`
(PowerShell) create a complete deployment project without cloning this
repository. They download `main.py`, `config/scrava.toml` and the env templates
from the pinned tag and generate the profile package (`pages/`, `modules/`,
`operations/`, `queries/`, `assets/`), `pyproject.toml` (pinning
`scrava-core @ git+...@<ref>`), a smoke test and a `.gitignore`.

```bash
curl -fsSL https://raw.githubusercontent.com/dantejvar28/Scrava/main/scripts/new-profile.sh | sh -s -- acme_profile
```

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/dantejvar28/Scrava/main/scripts/new-profile.ps1))) acme_profile
```

Options: `--ref <tag>` / `-Ref`, `--install` / `-Install` (creates `.venv` and
installs), `--force` / `-Force`. When releasing, bump `DEFAULT_REF` in both
scripts so new projects pin the latest tag.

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

- `pages/`: `PAGE_CONFIG` + `Show()` modules.
- `modules/`: reusable business logic.
- `operations/`: `OPERATION_CONFIG` + `main()`/`run()` modules.
- `queries/`: business SQL.
- `assets/`: logos and profile images.

## Page ids

- Core pages use `core.*`.
- Profile pages use `profile.*`.
- `PAGE_CONFIG` must define `id`, `title`, `visible` and `MinRolAccess`;
  `priority` and `group` are optional.

## Operation ids

- Operations declare `OPERATION_CONFIG` with a stable `id`.
- The scheduler runs `python -m <module>`.
- Use plain ASCII in logs and avoid visual interfaces.

## Assets and queries

Use `profile.assets_directory` and `profile.query_directory` to locate bundled
files. `resolve_profile_path()` checks the profile package first and falls back
to the deployment root.

## Import boundary

Profile code should import only the public API:

```python
from scrava_core.api import db, ui, navigation, events, notifications, ProfileManifest
```

Do not import core internals that are not part of `scrava_core.api`. If a needed
symbol is missing, open an issue to extend the public API instead of reaching
into a private module.

## Testing a profile

- Import every page and operation in a smoke test.
- Assert unique page ids.
- Test the profile manifest.
- Run the core tests against the pinned core version.
- Keep profile tests in the profile repository.

## Updating the core

The profile pins a core tag:

```toml
dependencies = [
  "scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.16.0",
]
```

Update by changing the pin, reinstalling and running the profile tests. If the
core ships migrations, run them before deploying.

The supervisor TUI can also update components declared in `[updates]`
(`python app_admin_cli.py`, key `u`). Each component may declare `repo`,
`remote`, `refs` and `default_ref`, and its command can use the `{ref}` and
`{repo}` placeholders, so the operator picks the branch or tag per component
before running. Keep `default_ref` aligned with the pinned tag. See
[docs/updates.md](updates.md).
