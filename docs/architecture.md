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
scrava-core/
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

## Related documents

- [Profiles](profiles.md)
- [Development](development.md)
- [Migration plan](migration-plan.md)
