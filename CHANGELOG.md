# Changelog

All notable changes to Scrava Core are documented here.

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
