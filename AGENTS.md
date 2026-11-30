# Scrava Core — agent guide

Scrava Core is the reusable framework repository. Client-specific pages and
business logic live in separate profile repositories.

Stack: **Python 3.13 + Streamlit 1.57+ + SQL Server (pyodbc) + pandas**.
Entrypoint: `main.py`. Services: `app_admin_cli.py` (Textual TUI, with
`monitor --classic` as fallback).

## Skills

The source of truth is `Agent Skills/`. Mirrors:

- `.agents/skills/` for Codex
- `.claude/skills/` for Claude Code
- `.opencode/skills/` for OpenCode

When editing a skill in `Agent Skills/`, copy it to all mirrors byte-identically.

| Task | Skill |
|---|---|
| General context, architecture, conventions | `scrava-development` |
| `scrava_core/pages/`, profile pages | `scrava-apppages` |
| `scrava_core/` modules, profile modules | `scrava-modules` |
| Profile operations, `scrava_core/scheduler/` | `scrava-operations` |
| Profile packages, manifests, `profile_package` | `scrava-profiles` |
| ScravaLink / NetSuite mirror | `scrava-scravalink` |
| Mercado Libre | `scrava-mercadolibre` |

## Profile package

The default quick-start profile is `examples/profile_hello/`. Its manifest lives
in `examples/profile_hello/profile.py` as `PROFILE = ProfileManifest(...)`.

The core loads the deployment profile through
`scrava_core.profile.load_profile()`, which imports the package declared in
`[app].profile_package` of `config/scrava.toml` and reads `PROFILE` or
`get_profile()`.

The core never scans folders by prefix and never imports a concrete profile at
module import time. A client can ship its own package (for example
`acme_profile`) and only change `[app].profile_package`. Keep page and operation
ids in the `profile.*` namespace.

To start a new profile without cloning this repo, use `scripts/new-profile.sh`
(or `.ps1`). When releasing, bump `DEFAULT_REF` in both scripts. See
`docs/profiles.md`.

## Verification

```bash
pytest tests/core -q
```

With the project virtualenv:

```bash
.venv/Scripts/python.exe -m pytest tests/core -q
```

## Security

- Never commit `.env` files, `LoginDB/`, `Data/`, tokens or credentials.
- Use parameterized SQL.
- Do not add import-time DB connections, network calls or `.env` reads.
- Report vulnerabilities per `SECURITY.md`.
