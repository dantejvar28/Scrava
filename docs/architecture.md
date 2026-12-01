# Architecture

Scrava Core is a framework with two compartments:

- **Core** (`scrava_core/`): reusable application framework, published as
  `scrava-core`.
- **Profile** (separate package): client-specific pages, modules, operations,
  SQL, assets and configuration.

The core never imports a concrete profile at module import time. It loads the
profile declared in `config/scrava.toml` through
`scrava_core.profile.load_profile()`.

## Repository layout

```text
Scrava/
├── scrava_core/
│   ├── auth/              SQL Server auth, bcrypt, roles
│   ├── db/                named connections, sources, intermediate DB, migrations
│   ├── events/            event bus and notificable decorator
│   ├── notifications/     SMTP transport and notification store
│   ├── recipes/           source ingestion recipes
│   ├── registry/          page and operation discovery
│   ├── scheduler/         APScheduler service
│   ├── supervisor/        process supervisor and TUI
│   ├── ui/                theme and widgets
│   ├── pages/             core pages
│   ├── integrations/      optional NetSuite / Mercado Libre clients
│   ├── migrations/        core SQL migrations
│   ├── profile.py         ProfileManifest and load_profile
│   └── api.py             public API surface
├── examples/profile_hello/
├── tests/core/
└── docs/
```

## Profile contract

A profile package exposes `PROFILE` or `get_profile()`:

```python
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

```toml
[app]
profile_package = "acme_profile"
```

The core validates the manifest and discovers pages and operations from the
declared packages. It does not scan folders by prefix.

## Layers

```text
pages → modules → data access / integrations
operations → modules → data access / integrations
```

- Pages are Streamlit modules with `PAGE_CONFIG` and `Show()`.
- Modules are backend logic; they never import Streamlit.
- Operations are batch processes with `OPERATION_CONFIG` and `main()`.
- Data access goes through `scrava_core.db` named connections.

## Runtime paths

`scrava_core.runtime.resolve_runtime()` resolves, relative to the deployment
root (`SCRAVA_HOME` or the current directory):

- `config_path` (`config/scrava.toml`)
- `credentials_dir` (`LoginDB/`)
- `data_dir` (`Data/`)
- `logs_dir` (`Data/logs/`)
- `queries_dir` (`Queries/`)
- `engine_queries_dir` (`Queries/EngineQueries/`)
- `assets_dir` (`assets/`)

No core module uses `Path(__file__).parents[...]` for deployment data.

## Import boundary

- Core modules must not import a concrete profile.
- Profile modules should import only `scrava_core.api`.
- If a needed symbol is missing from the public API, extend the API rather than
  importing a private module.

## Optional integrations

- **ScravaLink / NetSuite** (`scrava_core/integrations/netsuite/`): query
  constructor, mirror/staging tables, sync scheduler.
- **Mercado Libre** (`scrava_core/integrations/mercadolibre/`): read-only API
  client.

Both are disabled unless configured by the deployment.

## Calendar and scheduler moves

`scrava_core.ui.widgets.ScravaCalendar` is a Streamlit Custom Component v2
(`st.components.v2.component`) with its own vanilla JavaScript engine in
`scrava_core/ui/widgets/calendar_assets/` (`calendar.html`, `calendar.css`,
`calendar.js`, declared as package data in `pyproject.toml`). It renders in the
page DOM, with no third-party calendar library. The widget only
reports gestures. Python expands the recurrences, validates each move and saves
it; the widget never writes to a database itself.

Views are Semana, Mes and Agenda (Agenda is automatic below 720 px wide).
Continuous (`interval`) jobs sit in a "Continuas" strip above the grid instead of
repeating on every day. A group filter lives inside the component, Ctrl+Z emits
`undo`, and double-clicking an empty slot emits `create` so the Scheduler opens
its form prefilled.

`ScravaCalendar(events, *, key, view, editable, legend, height, empty_message,
pending_confirmation, revert_token) -> CalendarResult`. Each gesture arrives once
in the result:

| Field | Gesture |
|---|---|
| `moved` | Drag, or "Reprogramar…" in the details popover. |
| `confirmed`, `cancelled` | "Aplicar a la serie" and "Cancelar" in the inline confirmation bar. |
| `create` | Double-click on a free slot (datetime). |
| `delete` | "Eliminar" in the popover (offered only when `source == "scheduler"`). |
| `clicked`, `undo` | Click on an event; Ctrl+Z. |
| `view`, `range_start`, `range_end` | Visible view and range. |

Series moves follow a protocol. The page stores the proposal, passes its text as
`pending_confirmation` on the next run, and then saves it on `confirmed` or
discards it on `cancelled`. A move the page cannot apply increments
`revert_token`, so the event animates back without remounting the component.

- Scheduler page (`scrava_core/pages/scheduler.py`): the logic lives in
  `scrava_core/scheduler/calendar_events.py` (`build_events`, `apply_move`,
  `describe_move`). Saving goes through `service.update_job`, and the running
  service reloads the job when its stored script or cron changes.
- ScravaLink (`scrava_core/integrations/netsuite/schedule_calendar_ui.py`): the
  calendar section of the QueriesAdmin Scheduler tab. Its pure logic lives in
  `schedule_calendar.py`, and moves are saved through `change_update_behavior`.

Drag rules by schedule kind:

| Kind | Effect of a drag |
|---|---|
| once | Moves the date and time. |
| daily | Changes the time only. |
| monthly | Changes the day of the month (clamped to 1..28) and the time. |
| weekly, weekdays | Replaces the weekday and changes the time. `mon-fri` becomes an explicit list. |
| interval, custom | Not draggable. Edit them with the form. |

Recurring moves apply to the whole series and need confirmation. Moves to past
dates are rejected. The last saved move can be undone from the page.

## Related documents

- [Profiles](profiles.md)
- [Development](development.md)
- [Migration plan](migration-plan.md)
