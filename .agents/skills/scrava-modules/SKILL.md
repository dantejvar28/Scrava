---
name: scrava-modules
description: Use this skill when creating, modifying or extending a reusable Scrava module (backend logic with no visual UI in scrava_core/ or a profile modules package). Covers layering, data access, environment isolation and testing.
---

# Skill: Module Development in Scrava Core

Modules contain reusable functional logic with no visual UI.

- Core modules: `scrava_core/auth/`, `db/`, `events/`, `notifications/`,
  `recipes/`, `registry/`, `validation.py`, `integrations/`.
- Profile modules: the profile package's `modules/` (example:
  `examples/profile_hello/modules/`).

## Golden rule

> If it must be consumed by pages or operations and does not render an interface,
> it belongs in a module.

## What goes in a module

- Reusable business functions.
- Database adapters and utilities.
- Validations, helpers and shared access layers.
- External integrations.
- Subdomains that need more than one file, grouped in a package.

## What does NOT go in a module

- Streamlit UI code (`import streamlit as st`).
- Screens or visual components.
- Scheduled scripts (go to the profile's `operations/`).

## Layering

```text
pages → modules → data access / integrations
operations → modules → data access / integrations
```

- Do not import pages from modules.
- Do not import a concrete profile from core code.
- Profile modules may import `scrava_core.api` (preferred) or public core
  packages; they must not reach into private core internals.

## Data access

- Use `scrava_core.db.connections` for named SQL Server connections.
- Use `scrava_core.db.sources` for the Additional Sources engine.
- Use `scrava_core.db.intermediate` for the intermediate staging database.
- Read credentials from `LoginDB/*.env`; never hardcode them.
- Do not load one connection's `.env` globally and leak `DB_*` into another
  connection. `ConnectionManager` isolates the environment per connection.

## File structure

1. Imports.
2. Constants/configuration (paths, logger).
3. Private helpers (`_` prefix).
4. Public API.

```python
import logging
from pathlib import Path

from scrava_core.db.connections import ConnectionManager, load_connections
from scrava_core.runtime import resolve_runtime

logger = logging.getLogger(__name__)


def _normalize(value):
    ...


def get_data(parameter):
    ...
```

## Rules

- No execution or side effects at import.
- Do not connect to a database or network at import.
- Parameterize SQL; validate identifiers.
- Expose focused, testable functions.
- Document inputs, outputs and side effects for critical functions.
- Keep business rules in the module, not in the page.

## Testing

- Unit test pure helpers.
- Mock DB/network clients; do not require a live server.
- Test error paths and empty results.
- Keep profile-specific tests in the profile repository.

## Checklist

- [ ] Module has no Streamlit UI.
- [ ] No import-time side effects.
- [ ] Credentials come from `.env`/config.
- [ ] SQL is parameterized.
- [ ] No core → profile import.
- [ ] Tests cover the public API.
