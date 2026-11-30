# Scrava Core

[![Python](https://img.shields.io/badge/python-3.13-blue?logo=python)](https://www.python.org/)
[![Streamlit](https://img.shields.io/badge/streamlit-1.57%2B-orange?logo=streamlit)](https://streamlit.io/)
[![SQL Server](https://img.shields.io/badge/SQL%20Server-ODBC%2017-red)](https://learn.microsoft.com/sql/connect/odbc/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Scrava Core is the reusable framework behind Scrava deployments: an internal
data-management application built with Python, Streamlit and SQL Server.

The core provides the application shell, authentication and roles, page and
operation registries, named database connections, ingestion recipes, scheduler,
notification system, process supervisor and reusable widgets. Client-specific
screens and business logic live in a separate **profile** package.

> The core never imports a profile at module import time. A deployment loads the
> profile declared in `config/scrava.toml` through `scrava_core.profile.load_profile()`.

## Why Scrava Core

- **One shell, many deployments.** Reuse authentication, navigation, data access,
  scheduler and notifications across clients.
- **Profiles are isolated.** A profile owns its pages, modules, operations, SQL,
  assets and configuration. The core stays generic.
- **Versioned updates.** Profiles pin a core tag and upgrade when they are ready.
- **SQL Server native.** Named pyodbc connections, per-connection `.env` files and
  a small migration layer.
- **Dynamic UI.** Pages are discovered through `PAGE_CONFIG`; operations are
  discovered through `OPERATION_CONFIG`.
- **Operational tooling included.** Scheduler service, supervisor CLI and Textual
  TUI.

## Architecture

```text
Scrava (this repository)
├── scrava_core/          framework package (scrava-core)
├── examples/profile_hello/  minimal profile used by the quick start
├── tests/                core contract tests
└── docs/                 architecture, profiles and migration docs

scrava-profile-<client> (separate private repository)
├── acme_profile/         pages, modules, operations, queries, assets
├── config/scrava.toml    deployment configuration
├── LoginDB/              secrets, not versioned
├── Data/                 runtime data, not versioned
├── tests/profile/        profile tests
└── main.py               thin entrypoint (optional)
```

The profile is any importable Python package that exposes `PROFILE` (or
`get_profile()`). The core does not scan folders by name prefix.

## Features

- SQL Server authentication with bcrypt and configurable roles.
- Dynamic page registry with stable page ids (`core.*`, `profile.*`).
- Dynamic operation registry for the scheduler.
- Named connections: `main`, `sources`, `intermediate`, `netsuite`,
  `netsuite_link`.
- Source ingestion recipes with a visual editor.
- Event bus, notification store and configurable SMTP transport.
- APScheduler service with a SQLite job store.
- Process supervisor with an ANSI monitor and a Textual TUI.
- ScravaLink: NetSuite query builder and SQL Server mirror synchronization.
- Mercado Libre read-only API client (optional integration).
- Reusable Streamlit widgets: `Kpicard`, `DataTable`, `LoadingSpinner`,
  `ConfirmDialog`.

## Requirements

- **Python 3.13**
- **SQL Server** (2019 or newer recommended)
- **Microsoft ODBC Driver 17 for SQL Server**
- **Streamlit 1.57+**
- Windows or Linux. The project is developed on Windows and runs on Linux.

## Installation

### With `requirements.txt`

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate
# Linux/macOS
source .venv/bin/activate

pip install -r requirements.txt
```

### As a package

```bash
pip install -e ".[dev]"
```

For a profile deployment, the profile repository usually declares the core as a
dependency instead of installing from this checkout:

```toml
dependencies = [
  "scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.16.0",
]
```

## Quick start

```bash
cp config/scrava.toml.example config/scrava.toml
```

The included example config selects the bundled hello profile:

```toml
[app]
profile_package = "examples.profile_hello"
```

Create the `LoginDB/` directory and the `.env` files declared under
`[connections]`. Templates live in `examples/env/`; copy them with:

```bash
mkdir -p LoginDB
cp "examples/env/User Local.env.example" "LoginDB/User Local.env"
cp "examples/env/UserSources.env.example" "LoginDB/UserSources.env"
```

Optionally copy the Streamlit theme example:

```bash
mkdir -p .streamlit
cp examples/streamlit/config.toml.example .streamlit/config.toml
```

The files declared under `[connections]` are, for example:

```text
LoginDB/User Local.env
LoginDB/UserSources.env
LoginDB/NetsuiteIntermediateDB.env
LoginDB/NetSuiteCredentials.env
LoginDB/NetsuiteLink.env
LoginDB/MailLogin.env
```

Never commit these files.

Start the application:

```bash
streamlit run main.py
```

Or through the supervisor:

```bash
python app_admin_cli.py start all
python app_admin_cli.py status
python app_admin_cli.py logs Scrava -n 120
```

Without arguments, `app_admin_cli.py` opens the Textual TUI. Use
`python app_admin_cli.py monitor --classic` for the ANSI fallback.

## Configuration

Configuration lives in `config/scrava.toml`. Secrets stay in `LoginDB/*.env`.

```toml
[app]
name = "Scrava"
environment = "local"
profile_package = "examples.profile_hello"

[auth]
provider = "sqlserver"
connection = "main"
users_table = "Usuarios"
email_column = "userMail"
password_column = "PasswordHash"
name_column = "Usuario"
role_column = "RolUsuario"
allowed_email_domains = []
allow_self_registration = false
default_role = "User"

[roles]
Admin = 100
SuperUser = 90
Lead = 80
SectorHead = 75
Analist = 70
Back = 60
User = 1
```

`scrava_core.config.load_config()` validates types and returns an `AppConfig`.
`scrava_core.runtime.resolve_runtime()` resolves `config_path`, `credentials_dir`,
`data_dir`, `logs_dir`, `queries_dir`, `engine_queries_dir` and `assets_dir`
relative to the deployment root (`SCRAVA_HOME` or the current directory).

## Profiles

A profile is a package with a `ProfileManifest`:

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

Skip the boilerplate: `scripts/new-profile.sh` / `scripts/new-profile.ps1`
create a ready-to-run project with this layout, without cloning the repo:

```bash
curl -fsSL https://raw.githubusercontent.com/dantejvar28/Scrava/main/scripts/new-profile.sh | sh -s -- acme_profile
```

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/dantejvar28/Scrava/main/scripts/new-profile.ps1))) acme_profile
```

Or write it by hand and point the deployment at it:

```toml
[app]
profile_package = "acme_profile"
```

The core imports the configured package, validates `PROFILE` and discovers pages
and operations from the declared package names. The package name is arbitrary as
long as it is importable (use underscores, not hyphens). See
[docs/profiles.md](docs/profiles.md).

### Page ids

- Core pages use `core.*` (for example `core.users`, `core.scheduler`).
- Profile pages use `profile.*` (for example `profile.home`, `profile.report`).
- `PAGE_CONFIG` requires `id`, `title`, `visible`, `MinRolAccess` and (optionally)
  `priority`, `group` and `legacy_titles`.

### Operation ids

Operations declare `OPERATION_CONFIG`:

```python
OPERATION_CONFIG = {
    "id": "profile.sync_orders",
    "name": "Sync orders",
    "timeout_minutes": 60,
    "singleton": True,
}
```

The scheduler runs operations with `python -m <module>` and stores jobs in
`Data/scheduler.db`.

## Data access

The core exposes named connections in `scrava_core.db`:

```python
from scrava_core.db.connections import load_connections, ConnectionManager
from scrava_core.runtime import resolve_runtime

runtime = resolve_runtime()
manager = ConnectionManager(load_connections(runtime.config_path, runtime.app_root), runtime)
rows = manager.select("main", "SELECT ... WHERE id = ?", (id,))
```

Connection credentials are declared per connection in `[connections.<name>]` and
loaded lazily from the referenced `.env` file. The manager does not leak one
connection's environment into another.

## Integrations

- **ScravaLink / NetSuite** — `scrava_core/integrations/netsuite/`. Core feature,
  disabled unless configured. It owns the query constructor, mirror/staging
  tables and the `Scravalink` supervisor service.
- **Mercado Libre** — `scrava_core/integrations/mercadolibre/`. Read-only API
  client. Accounts are configured by the profile in
  `[integrations.mercadolibre]`.

## Tests

```bash
pytest tests/core -q
```

The suite covers runtime/config, page and operation registries, navigation,
theme, DB connection strings, migrations, auth, events, recipes, supervisor and
widgets. Tests do not require a live SQL Server.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request. In short:

1. Create a branch from `develop`.
2. Keep the core/profile boundary: core never imports a concrete profile.
3. Add or update tests.
4. Update `docs/` and the relevant `Agent Skills/scrava-*` skill.
5. Open a pull request against `develop`.

The community expectations are described in [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
Security issues should follow [SECURITY.md](SECURITY.md).

## Repository layout

```text
scrava_core/
├── auth/              SQL Server authentication
├── db/                named connections, sources, intermediate DB, migrations
├── events/            event bus and notificable decorator
├── notifications/     SMTP transport and SQLite notification store
├── recipes/           source ingestion recipes
├── registry/          page and operation discovery
├── scheduler/         APScheduler service
├── supervisor/        process supervisor and TUI
├── ui/                theme and widgets
├── pages/             core pages
├── integrations/      optional NetSuite and Mercado Libre clients
├── migrations/        core SQL migrations
└── api.py             public API for profiles
```

## Versioning and updates

The core uses semantic versioning. Profiles pin a tag and upgrade deliberately:

```bash
pip install "scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.16.0"
pytest
```

Backward-compatible changes ship in minor or patch releases. Changes to the
public API (`scrava_core.api`) or the profile manifest contract require a major
release. See [CHANGELOG.md](CHANGELOG.md).

Updates are optional. The supervisor TUI exposes a selector (`u`) with the
components declared in `[updates]`:

```bash
python app_admin_cli.py
# press u, select components or "Todo", then pick a ref for each one
```

Each component can declare `repo`, `remote`, `refs` and `default_ref`. Commands
may use the `{ref}` and `{repo}` placeholders, so the operator chooses the branch
or tag per component before the update runs (refs are discovered from the
repository, or taken from `refs` when it is set).

The TUI runs the configured commands; it does not update anything on a timer.
See [docs/updates.md](docs/updates.md) for the full reference.

## Documentation

- [docs/README.md](docs/README.md) — documentation index.
- [docs/architecture.md](docs/architecture.md) — core/profile architecture.
- [docs/profiles.md](docs/profiles.md) — profile development guide.
- [docs/updates.md](docs/updates.md) — optional component updates and TUI.
- [docs/development.md](docs/development.md) — local setup and Docker SQL Server.
- [docs/migration-plan.md](docs/migration-plan.md) — migration plan that produced
  this repository.

## License

MIT. See [LICENSE](LICENSE).
