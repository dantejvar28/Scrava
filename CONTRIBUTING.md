# Contributing to Scrava Core

Thanks for contributing. This repository is the reusable framework; client
screens and business logic belong in a profile repository.

## Code of conduct

By participating, you agree to follow [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Branch model

| Branch | Use |
|---|---|
| `main` | Stable releases. Only maintainers merge into it. |
| `develop` | Integration branch. Pull requests target `develop`. |
| `feature/<topic>` | New functionality. Create from `develop`. |
| `fix/<topic>` | Bug fixes. Create from `develop`. |
| `docs/<topic>` | Documentation and skills. |
| `refactor/<topic>` | Internal refactors without behavior changes. |

Do not push directly to `main` or `develop`. Open a pull request against
`develop`; a maintainer promotes `develop` to `main`.

## Development setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

Optional but recommended:

```bash
pip install -e ".[dev]"
```

Run the tests:

```bash
pytest tests/core -q
```

The test suite does not need a SQL Server instance. Integration tests that do
need one are marked and documented separately.

## What belongs in this repository

- `scrava_core/`: framework code, reusable modules, core pages and integrations.
- `examples/profile_hello/`: minimal example profile.
- `tests/core/`: core contract tests.
- `docs/`: architecture, profile and migration documentation.
- `Agent Skills/scrava-*`: source of truth for development skills.

Do **not** add:

- client-specific pages, operations, SQL, branding or credentials;
- a concrete profile import in core modules;
- secrets, `.env` files, `LoginDB/` or `Data/`;
- generated runtime files.

## Architecture rules

1. The core never imports a concrete profile at module import time. Profiles are
   loaded through `scrava_core.profile.load_profile()` using
   `[app].profile_package`.
2. A profile should import only the public API, `scrava_core.api`.
3. Keep the layers separated:
   - pages → modules/services;
   - modules → data access/integrations;
   - operations → modules, executed by the scheduler.
4. Do not add import-time side effects (DB connections, `.env` reads, network
   calls, file creation).
5. Page ids: `core.*` for core pages, `profile.*` for profile pages.
6. Operation ids live in the profile namespace.

## Adding a page

1. Create the module in `scrava_core/pages/` or an integration page package.
2. Define `PAGE_CONFIG` with `id`, `title`, `visible`, `MinRolAccess` and
   `priority`.
3. Implement `Show()` as the single render point.
4. Register tests for discovery and import safety.
5. Update `Agent Skills/scrava-apppages`.

## Adding a module

1. Create the module under the appropriate core package.
2. Keep the file order: imports → constants/config → private helpers → public API.
3. Do not import Streamlit in backend modules.
4. Add focused tests.
5. Update `Agent Skills/scrava-modules`.

## Adding an integration

1. Put the client under `scrava_core/integrations/<name>/`.
2. Keep credentials in `.env` files declared by the deployment; never hardcode
   secrets.
3. Make network access lazy and testable; do not call APIs at import time.
4. Document the configuration and failure modes.
5. Add an optional integration toggle in `config/scrava.toml`.

## Adding a profile

Profiles live in separate repositories. See [docs/profiles.md](docs/profiles.md)
and the `scrava-profiles` skill. A profile must expose `PROFILE` or
`get_profile()` and must not be imported by the core.

## Documentation and skills

- Functional/architecture changes update `docs/`.
- Developer conventions update `Agent Skills/scrava-*`.
- Skills are mirrored byte-identically:
  - `Agent Skills/scrava-*/SKILL.md`
  - `.agents/skills/scrava-*/SKILL.md`
  - `.claude/skills/scrava-*/SKILL.md`
  - `.opencode/skills/scrava-*/SKILL.md`

## Pull requests

Include:

- a clear title and description;
- the motivation and user impact;
- the files/modules affected;
- tests executed and their result;
- screenshots for UI changes;
- migration notes for schema changes;
- confirmation that no secrets were added.

Checklist:

- [ ] `pytest tests/core -q` passes.
- [ ] No core → profile import.
- [ ] No secrets, `.env`, `LoginDB/` or `Data/`.
- [ ] Tests cover the change.
- [ ] Docs and skills updated.
- [ ] The change is in the correct layer.

## Releases

Maintainers:

1. Merge the release PR into `develop`.
2. Run the full test suite.
3. Merge `develop` into `main`.
4. Tag `vX.Y.Z` and publish release notes.
5. Attach a wheel to the release for offline deployments.

## Questions

Open a discussion or an issue with the `question` label. For security issues,
follow [SECURITY.md](SECURITY.md).
