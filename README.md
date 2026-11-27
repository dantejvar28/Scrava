# Scrava Core

Scrava Core is the reusable framework behind Scrava deployments. It provides the
application shell, authentication, page and operation registries, SQL Server
connections, ingestion recipes, scheduler, notifications, supervisor and the
reusable Streamlit widgets.

A deployment is a **profile**: a separate, importable Python package that
declares its pages, modules, operations, queries and assets. The core never
imports a concrete profile at module import time.

## Requirements

- Python 3.13
- SQL Server + ODBC Driver 17 for SQL Server
- Streamlit 1.57 or newer

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp config/scrava.toml.example config/scrava.toml
cp -r examples/profile_hello examples/profile_hello   # already included
```

Create the `LoginDB/` directory with the `.env` files declared under
`[connections]` and start the shell:

```bash
streamlit run main.py
```

The repository ships a minimal example profile in `examples/profile_hello/`.
It is selected by `config/scrava.toml`:

```toml
[app]
profile_package = "examples.profile_hello"
```

## Profiles

A profile is any importable package that exposes `PROFILE` (or
`get_profile()`) with a `ProfileManifest`:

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

Point the deployment at it:

```toml
[app]
profile_package = "acme_profile"
```

The core imports the configured package and reads its manifest. It does not
scan folders by name prefix and does not require a specific package name.

## Layout

```text
scrava_core/
├── auth/              # SQL Server auth provider
├── db/                # named connections, sources, intermediate DB, migrations
├── events/            # event bus and notification registry
├── notifications/     # SMTP and notification store
├── recipes/           # source ingestion recipes
├── registry/          # page and operation discovery
├── scheduler/         # APScheduler service
├── supervisor/        # process supervisor and Textual TUI
├── ui/                # theme and reusable widgets
├── pages/             # core pages
└── integrations/      # optional NetSuite / Mercado Libre clients
```

## Tests

```bash
pytest
```

## License

MIT. See [LICENSE](LICENSE).
