# Changelog

All notable changes to Scrava Core are documented here.

## [Unreleased]

## [0.18.04] - 2026-12-11

### Fixed

- Sources: validated inserts (`insert_new_data_validated`) send SQL NULL instead of
  `NaN`/`NaT`/`pd.NA`/`inf`. pyodbc rejected those values with error 22003 even when
  the target column was `nvarchar`, which broke uploads with empty numeric cells.
  The new `_to_db_param` helper also converts numpy scalars to native types.

## [0.18.03] - 2026-12-09

### Added

- Sidebar: administrators (level 100) see a notice with a link to the latest GitHub
  release when it is newer than the installed core (`scrava_core.release_check`;
  cached in-process, silent if GitHub is unreachable).

### Fixed

- `scrava_core.__version__` was left at 0.18.0 in the 0.18.02 release; it now
  matches `pyproject.toml`.

## [0.18.02] - 2026-12-09

### Fixed

- ScravaLink: the query editor expanders stay open when adding or deleting a
  column, join or clause (stateful expanders that request to stay open on the
  next rerun).

## [0.18.0] - 2026-12-01

### Added

- `scrava_core.ui.widgets.ScravaCalendar`: calendar widget built as a Streamlit
  Custom Component v2 with its own JavaScript engine, rendered in the page DOM
  and without third-party calendar libraries. Week, Month and Agenda views;
  continuous jobs in a strip; inline confirmation bar for series moves; details
  popover with reschedule and delete; group filter, double-click to create and
  Ctrl+Z undo. The palette is derived from the theme with a WCAG AA contrast
  check. It returns a typed `CalendarResult` (`moved`, `confirmed`, `cancelled`,
  `clicked`, `create`, `delete`, `undo` and the visible range). The widget does
  not save changes; the page does.
- Scheduler page: calendar view with drag and drop. Once, daily, weekly,
  weekdays and monthly jobs can be moved; recurring moves apply to the whole
  series after confirmation, past dates are rejected and the last move can be
  undone. Interval and custom jobs are edited with the form.
- ScravaLink: calendar of schedules in the QueriesAdmin Scheduler tab. A drag
  changes only `frecuencia` in `UpdateBehavior`.
- `scrava_core.scheduler.service.update_job` replaces the stored cron of a job.

### Removed

- `streamlit-calendar` dependency. The calendar no longer uses a third-party
  calendar library.

### Fixed

- `load_jobs_from_db` re-registers a running job when its stored script or cron
  changed. Before, edits saved in the database were not picked up until restart.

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
