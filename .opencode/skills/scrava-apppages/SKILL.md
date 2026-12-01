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
- Calendars: `ScravaCalendar` is a Streamlit Custom Component v2 with its own
  vanilla JS engine (`scrava_core/ui/widgets/calendar_assets/`). It renders in
  the page DOM, with no third-party calendar library. Views:
  Semana, Mes and Agenda (Agenda is automatic below 720 px wide). It returns a
  `CalendarResult` and does not save anything; the page validates and saves.

```python
from scrava_core.ui.widgets import ScravaCalendar

events = [
    {
        "id": "job-7",
        "title": "Export diario",
        "start": "2026-12-05T08:00:00",
        "extendedProps": {
            "series_id": "job-7",
            "kind": "daily",
            "group": "Exports",
            "source": "scheduler",
            "frequency": "Every day at 08:00",
            "every": None,
            "next_run": "2026-12-05T08:00:00",
            "frequency_json": "",
        },
    },
]
result = ScravaCalendar(
    events,
    key="my_calendar",
    view="month",
    editable=True,
    pending_confirmation=st.session_state.get("my_pending_text"),  # None when no series move is pending
    revert_token=st.session_state.get("my_revert_token", 0),
)
```

Calendar gestures, one per run. Each trigger arrives once: handle it in the run
that received it and do not store it.

| Field | Page action |
|---|---|
| `moved` | `kind == "once"`: validate and save now. Series: validate, store the plan in `st.session_state`, pass its text as `pending_confirmation` and rerun. A rejected or unsaved move: increment `revert_token` and rerun. |
| `confirmed` | Save the stored plan for `confirmed.series_id`, clear it and rerun. |
| `cancelled` | Drop the stored plan and increment `revert_token`. |
| `create` | Prefill the new-job form with the datetime. |
| `delete` | Delete the job with this `series_id`. The component offers it only for `source == "scheduler"`. |
| `undo` | Revert the last saved change (Ctrl+Z inside the component). |
| `clicked` | Optional; the popover already shows the event details. |

The component keeps the chosen view and visible range in `st.session_state`
under `<key>_view` and `<key>_range`. Do not use `st.dialog` or a refresh token
for calendar confirmations: the component shows the confirmation bar itself.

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
