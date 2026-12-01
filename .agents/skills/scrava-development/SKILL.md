---
name: scrava-development
description: Use this skill as general context before touching Scrava Core code. It defines the architecture (scrava_core + profile packages), where each type of functionality lives, development conventions and how to verify changes. Combine it with the specialized skills (apppages, modules, operations, profiles, integrations).
---

# Skill: General Development in Scrava Core

Scrava Core is the reusable framework for a data-management application. Stack:
**Python 3.13 + Streamlit 1.57+ + SQL Server (pyodbc) + pandas**. The UI
entrypoint is `main.py`; services are supervised by `app_admin_cli.py`, a thin
wrapper over `scrava_core/supervisor/`.

## Repository compartments

- `scrava_core/`: framework package, published as `scrava-core`.
- `examples/profile_hello/`: minimal example profile used by the quick start.
- `tests/core/`: core contract tests.
- `docs/`: architecture, profiles and migration documentation.

A real client profile is a **separate repository** and package. The core never
imports a concrete profile at module import time.

## Profile loading

The deployment declares its profile in `config/scrava.toml`:

```toml
[app]
profile_package = "acme_profile"
```

`scrava_core.profile.load_profile(config)` imports the configured package, reads
`PROFILE` (or `get_profile()`) and validates it as a `ProfileManifest`.
`profile_package_dir()` and `resolve_profile_path()` resolve the profile's assets
and queries. The core does not scan folders by prefix and does not keep a list of
known profiles.

Page and operation ids live in the `profile.*` namespace in profile code; core
pages use `core.*`.

## Feature location map

| Path | Contents | Skill |
|---|---|---|
| `scrava_core/pages/` | Core pages: users, sources, scheduler, notifications, recipes | `scrava-apppages` |
| `scrava_core/integrations/netsuite/pages/` | ScravaLink page | `scrava-apppages` |
| `scrava_core/ui/widgets/` | `Kpicard`, `DataTable`, `LoadingSpinner`, `ConfirmDialog`, `ScravaCalendar` (Custom Component v2, own JS engine), column classes | `scrava-apppages` |
| `scrava_core/auth/` | SQL Server auth, bcrypt, roles | `scrava-modules` |
| `scrava_core/db/` | Named connections, sources engine, intermediate DB, migrations | `scrava-modules` |
| `scrava_core/events/` | Event bus and `notificable` decorator | `scrava-modules` |
| `scrava_core/notifications/` | SMTP transport and notification store | `scrava-modules` |
| `scrava_core/recipes/` | Source ingestion recipes | `scrava-modules` |
| `scrava_core/registry/` | Page and operation discovery | `scrava-modules` |
| `scrava_core/scheduler/` | APScheduler service and job store | `scrava-operations` |
| `scrava_core/supervisor/` | Process supervisor and Textual TUI | `scrava-development` |
| `scrava_core/integrations/netsuite/` | ScravaLink query builder and mirror | `scrava-scravalink` |
| `scrava_core/integrations/mercadolibre/` | Mercado Libre read-only client | `scrava-mercadolibre` |
| `scrava_core/migrations/` | Core SQL migrations | `scrava-modules` |
| `config/scrava.toml` | Deployment configuration | `scrava-development` |
| `LoginDB/` | Secrets and `.env` files (git-ignored) | `scrava-development` |
| `Data/` | Runtime SQLite/data (git-ignored) | `scrava-development` |
| `Agent Skills/` | Source of truth for skills, mirrored below | `scrava-development` |

## Conventions

- Do NOT add unnecessary comments.
- Follow the existing style: uppercase `Show()`, short aliases (`db`, `dbs`),
  Spanish UI text when the deployment is Spanish.
- Use `scrava_core.api` from profile code; core code imports core modules
  directly.
- Do not add import-time side effects: no DB connections, network calls, `.env`
  reads or file creation at import.
- Do not add UI to backend modules.
- Parameterize SQL; never interpolate user values.
- Keep the core free of client names, credentials, domains and business tables.

## Optional updates

The supervisor TUI exposes an update selector with `u` (or `updates` in the
command prompt). Components and their commands are declared in `[updates]` in
`config/scrava.toml`; "Todo" runs every component. Updates are opt-in and never
run on a timer. See `docs/updates.md`.

## Verification

```bash
pytest tests/core -q
```

When changing a page or operation, also import all pages/operations and check
unique ids. For DB changes, run the relevant connection/migration tests.

## Skills mirrors

`Agent Skills/scrava-*/SKILL.md` is the source of truth. Keep these mirrors
byte-identical:

- `.agents/skills/`
- `.claude/skills/`
- `.opencode/skills/`

## Final checklist

- [ ] Change is in the correct layer.
- [ ] Core does not import a concrete profile.
- [ ] No secrets, `.env`, `LoginDB/` or `Data/`.
- [ ] Tests pass.
- [ ] Docs and skills updated.
- [ ] Page/operation ids are stable.
