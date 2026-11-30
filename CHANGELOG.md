# Changelog

All notable changes to Scrava Core are documented here.

## [0.17.1] - 2026-11-30

### Fixed

- Package version, `scrava_core.__version__` and the `new-profile` scripts
  (`DEFAULT_REF`) now point at the release tag. They were left at 0.16.2 in
  0.17.0, so new projects pinned the previous core.

## [0.17.0] - 2026-11-30

### Added

- `scripts/new-profile.sh` and `scripts/new-profile.ps1`: bootstrap a
  deployment project with a starter profile via `curl`/`irm`, without cloning
  the repository.

## [0.16.2] - 2026-11-30

### Fixed

- `scrava_core.__version__` now matches the packaged version. It was left at
  0.16.0 in 0.16.1.

## [0.16.1] - 2026-11-30

### Fixed

- `netsuite.mirror.LoadDotEnv` no longer calls `load_dotenv(override=True)`.
  It reads the credentials file with `dotenv_values`, so reading the ScravaLink
  mirror stops leaving `DB_*` in `os.environ`. That leak made the `intermediate`
  connection reach the mirror database and fail with "invalid object name" on
  tables such as `EMPLOYEE`.

## [0.16.0] - 2026-11-30

### Added

- Per-component ref selection in the supervisor TUI: after choosing the
  components (`u`), the operator picks a branch or tag for each one and the
  choice is passed to the update command.
- `UpdateComponent` keys `repo`, `remote`, `refs` and `default_ref`.
- `{ref}` and `{repo}` placeholders, substituted in every command argument.
- `updates.list_component_refs()` discovers branches and tags with
  `git ls-remote` (static `refs` override discovery) and
  `updates.validate_ref()` rejects unsafe ref names.
- `docs/updates.md` documents the new keys, the placeholders, the ref flow and
  production recommendations.

### Changed

- The core update example in `config/scrava.toml` and `docs/updates.md` now
  builds the pip target from `{repo}`/`{ref}` instead of a hard-coded tag.

## [0.15.0] - 2026-11-27

### Added

- Optional component updates in the supervisor TUI (`u`): select one or more
  components, or **Todo**, and run the commands declared in `[updates]`.
- `scrava_core.updates` service with TOML loading, validation, dry-run,
  timeouts and a clean-git guard.
- Per-component `enabled = false` to hide a component from the selector.
- Documentation for optional updates and a core pin (`docs/updates.md`).

## [0.14.0] - 2026-11-27

Initial extraction of the core from the Scrava monorepo.

### Added

- Application shell, login, roles and session navigation.
- Page registry with stable ids and package discovery.
- Operation registry and scheduler service.
- Named SQL Server connections, source engine, intermediate DB and migrations.
- Event bus, notificable decorator, notification store and SMTP transport.
- Source ingestion recipes and transform engine.
- Supervisor CLI and Textual TUI.
- ScravaLink (NetSuite mirror) and Mercado Libre integrations.
- Reusable Streamlit widgets and theme.
- Example profile (`examples/profile_hello`).
- Core test suite.
