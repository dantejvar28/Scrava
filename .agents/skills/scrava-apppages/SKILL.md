---
name: scrava-apppages
description: Use this skill when creating, modifying or extending a Scrava page (Streamlit UI in scrava_core/pages/, scrava_core/integrations/netsuite/pages/ or a profile pages package). Covers PAGE_CONFIG, Show(), access levels, widgets and package discovery.
---

# Skill: Page Development in Scrava Core

Pages are Streamlit modules with visual UI. Core pages live in
`scrava_core/pages/`; integration pages live next to their integration; profile
pages live in the profile package (example:
`examples/profile_hello/pages/`).

## Golden rule

> If the user sees it and operates it from the UI, it belongs in a page package.

## Page contract

A page module must expose:

```python
PAGE_CONFIG = {
    "id": "core.users",          # stable, unique
    "title": "Usuarios y Roles", # menu label
    "visible": 1,                # 1 = menu, 0 = hidden/internal
    "MinRolAccess": 100,         # minimum role level
    "priority": 89,              # optional, lower first
    "group": "Administración",   # optional
}

def Show() -> None:
    ...
```

- `id` is required and must be unique. Core ids use `core.*`; profile ids use
  `profile.*`.
- `Show()` is the single render point.
- Do not run visible code at import time.
- Hidden pages (`visible: 0`) need an explicit internal navigation flow.
- The loader discovers packages declared by `PAGE_CONFIG` and the profile
  manifest; `main.py` builds the menu.

## Imports

Core pages import core modules directly. Profile pages should import the public
API:

```python
from scrava_core.api import navigation, ui
```

Use the shared widgets:

```python
from scrava_core.ui.widgets import Kpicard, DataTable, LoadingSpinner, ConfirmDialog
```

- Metrics: `Kpicard`, not `st.metric`.
- Tables: `DataTable`, not raw `st.dataframe` when the project component fits.
- Long operations: `LoadingSpinner` created before the slow call and cleared
  afterwards; use `overlay=True` by default.
- Destructive actions: `ConfirmDialog`.

## Template

```python
import streamlit as st
import pandas as pd

from scrava_core.api import navigation, ui
from scrava_core.ui.widgets import Kpicard, LoadingSpinner

PAGE_CONFIG = {
    "id": "profile.my_page",
    "title": "Mi Página",
    "visible": 1,
    "MinRolAccess": 70,
    "priority": 50,
}

def _load_data():
    ...

def Show() -> None:
    st.title("Mi Página")
    ...
```

## Navigation

- Use `scrava_core.navigation.set_page(page_id)` to navigate.
- Do not import `main.py`.
- Do not address pages by display title in new code.

## Testing

- Import the page module and assert `PAGE_CONFIG` and `Show` exist.
- Assert ids are unique across the enabled packages.
- For UI changes, verify the page renders in Streamlit.
- Keep business logic out of the page; move it to a module.

## Checklist

- [ ] Page is in the correct package.
- [ ] `PAGE_CONFIG` has a unique id and required keys.
- [ ] `Show()` is the only render point.
- [ ] Access level matches the role model.
- [ ] Widgets from `scrava_core.ui.widgets` are used.
- [ ] Business logic lives in a module.
- [ ] No secrets or client-specific data in core pages.
