---
name: scrava-scravalink
description: Use this skill when building, editing or consuming ScravaLink (NetSuite mirror synchronization) in Scrava. Covers the query constructor, QueriesAdmin, mirror and staging tables, schema sync, primary keys, upsert/cleanup, reading mirror data from pages/modules and UpdateBehavior scheduling.
---

# Skill: ScravaLink Development in Scrava

ScravaLink keeps SQL Server mirror tables synchronized with NetSuite. It has two layers:

- **Query construction** (`QueryConstructor`): builds and parses the SQL used by the mirror.
- **Mirror synchronization** (`scrava_core/integrations/netsuite/mirror.py`; legacy module name `NetsuiteLinkOnServer`): creates the local tables, loads staging, upserts, manages schemas/PKs and stores scheduling behavior.

The UI is `scrava_core/integrations/netsuite/pages/queries_admin.py` (menu title **Scravalink**). The scheduler is `scrava_core/integrations/netsuite/updater.py` (service `Scravalink`).

## Golden rules

1. **Do not open loose `pyodbc` connections** to NetSuite or the local SQL Server if `mirror.py` already exposes the operation. Do not hand-write `MERGE`, `CREATE TABLE` or staging loads.
2. **Read mirror tables only through `select_data_from_scravalink_table`.** Its `where_clause` is raw SQL: never pass user input or unvalidated text.
3. **Never use `upsert_query_constructor` / `create_table_query_constructor` for production loads.** They are legacy helpers. The supported path is staging + `upsert_from_staging_to_main`.
4. **Do not create operations or custom schedulers for ScravaLink upserts.** ScravaLink owns its synchronization pipeline through `scrava_core/integrations/netsuite/updater.py` (service `Scravalink`) and `UpdateBehavior`. Do not add a file in `acme_profile/operations/` to upsert mirrors; configure or update `UpdateBehavior` instead.
5. **Check for an empty DataFrame before loading staging.** `get_netsuite_data` returns an empty DataFrame on error, and `insert_data_on_staging_table` returns `0` without truncating when the input is empty. Abort the run instead of merging stale staging rows.
6. **Preview schema changes before applying them** and never let a script silently drop PK columns or mirror tables.
7. **Destructive operations require explicit confirmation:** `allow_deletions=True`, `cleanup_unmatched`, `delete_mirror_and_staging_tables`, `change_pk`, `sync_mirror_schema(..., drop_removed_columns=True)`.

## Main files

| File | Responsibility |
|---|---|
| `scrava_core/integrations/netsuite/query_constructor.py` | Builds/parses marker-formatted SQL, saves queries to `Queries/EngineQueries/`. |
| `scrava_core/integrations/netsuite/mirror.py` | Connections, mirror/staging lifecycle, schema sync, PK, read, upsert, cleanup and scheduling metadata. |
| `scrava_core/integrations/netsuite/updater.py` | APScheduler service that executes `UpdateBehavior` jobs. |
| `scrava_core/integrations/netsuite/pages/queries_admin.py` | Reference UI: create/edit queries, create mirror, sync schema, merge data, configure scheduling. |
| `Queries/EngineQueries/` | Runtime query files (`Main/` and `User/<user>/`); `SaveQueryToFile` writes here. |
| `QueryCorrespondence` (SQL Server) | TableName -> query file path (`CorrespondingQuery`) and `UpdateBehavior` JSON. |

Credentials come from `LoginDB/NetSuiteCredentials.env` (NetSuite) and `LoginDB/NetsuiteLink.env` (local SQL Server). The project uses `ODBC Driver 17 for SQL Server`.

## QueryConstructor: the query creator

### Important: module-level global state

`QueryConstructor` keeps the query fragments in module globals (`columns`, `main_table`, `joins`, `filters`, `engine`, etc.). It is **not thread-safe or reentrant**.

- Always call `qc.ClearGlobalQueryData()` in a `finally` block after constructing or disassembling a query.
- Do not run two `QueryConstructor` flows concurrently in threads or background tasks.
- Prefer `InitializeOtherQuery(...)` with explicit components over the older `AddColumnToQuery` / `AddJoinToQuery` / `AddFilterToQuery` mutators. The mutators are fine for small interactive additions, but explicit initialization is easier to reproduce and test.

### Marker contract

Queries used by ScravaLink/QueriesAdmin must keep the structural comments. Do not strip them.

```sql
/*Engine=Netsuite*/
SELECT
    /*ColumnSection*/
    /*column*/
    SO.TRANDATE AS TRANDATE,
    /*column*/
    SO.ID AS ID
    /*EndColumnSection*/
/*MainTable*/
FROM SalesOrder SO
/*JoinsSection*/
    /*Join*/
    LEFT JOIN TransactionLines TL ON TL.TRANSACTION = SO.ID
/*EndJoinsSection*/
/*FiltersSection*/
    /*filter*/
    SO.TRANDATE >= '2026-01-01'
/*EndFiltersSection*/
```

- `/*Engine=Netsuite*/` or `/*Engine=SQLServer*/` is written at the top. If absent, `DisassembleQuery` assumes SQLServer.
- `DisassembleQuery(query)` returns `(columns, main_table, joins, filters, engine, main_table_alias)`.
- `ConstructQuery("select" | "select10" | "update" | "delete", engine)` rebuilds the SQL.
- `Netsuite` only supports `SELECT` / `SELECT TOP 10`; do not use `update`/`delete` with the NetSuite engine.
- Queries that will be scheduled with `fecha_base` / `fecha_tope` must keep the markers: the scheduler calls `DisassembleQuery` to inject the date filters.

### Standard flow for a new query

```python
import importlib

qc = importlib.import_module("scrava_core.integrations.netsuite.query_constructor")

columns = [
    {"column": "SO.TRANDATE", "alias": "TRANDATE"},
    {"column": "SO.ID", "alias": "ID"},
]
joins = [
    {"table": "LEFT JOIN TransactionLines TL", "condition": "TL.TRANSACTION = SO.ID"},
]
where_filters = ["SO.TRANDATE >= '2026-01-01'"]
clauses = {
    "where": where_filters,
    "group_by": [],
    "having": [],
    "order_by": [],
    "other_tail": [],
}

try:
    qc.InitializeOtherQuery(
        columns,
        "SalesOrder",          # main table
        "SO",                  # alias
        joins,
        where_filters,
        "Netsuite",
        other_query_clauses=clauses,
    )
    query = qc.ConstructQuery("select", "Netsuite")
finally:
    qc.ClearGlobalQueryData()
```

Save it under `Queries/EngineQueries/` through the same API used by QueriesAdmin:

```python
query_path = qc.SaveQueryToFile(query, "SalesOrder", user_email, "Main")
# Main -> Queries/EngineQueries/Main/SalesOrder.sql
# User -> Queries/EngineQueries/User/<user_email>/SalesOrder.sql
```

`SaveQueryToFile` is the supported writer for the query editor. Do not save mirror queries in the root `Queries/` folder or in `Data/`.

### Editing an existing query

```python
from pathlib import Path
import importlib

qc = importlib.import_module("scrava_core.integrations.netsuite.query_constructor")
query_text = Path(query_path).read_text(encoding="utf-8")
components = qc.DisassembleQuery(query_text)
# components = (columns, main_table, joins, filters, engine, main_table_alias)
try:
    qc.InitializeOtherQuery(
        components[0], components[1], components[5],
        components[2], components[3], components[4],
    )
    rebuilt = qc.ConstructQuery("select", components[4])
finally:
    qc.ClearGlobalQueryData()
```

### QueryConstructor pitfalls

- `InitializeQuery()` / `GetTransactionsMainQuery()` point to `Queries/RebatesQueries/MainTransactionQuery.sql`, a legacy path that is not present in the current repo. Do not use them in new code.
- `LoadQueryFromFile` does not force UTF-8. For new code, read files with `Path(...).read_text(encoding="utf-8")`.
- Do not lose the `/*filter*/, /*filter_group_by*/, /*filter_having*/, /*filter_order_by*/` markers: `DisassembleQuery` uses them to rebuild clauses. Flat filters are routed by keyword, but typed buckets via `other_query_clauses` are safer.
- `ConstructQuery` uses module globals even when called with explicit arguments. Clear the state after every flow.
- `SaveQueryToFile` chooses the category by exact string: `"Main"` gets `EngineQueries/Main`; anything else gets `EngineQueries/User/<username>`. It appends `.sql` if missing. It builds the path from `os.getcwd()`, so call it from the project root (or save/read with an absolute path).
- `upsert_query_constructor` builds a single-row `MERGE` with placeholders and is only kept for backward compatibility. It is not the ScravaLink staging/upsert path.

## mirror.py: mirror lifecycle (legacy name NetsuiteLinkOnServer)

Use the same aliases as the UI:

```python
import importlib

nsl = importlib.import_module("scrava_core.integrations.netsuite.mirror")
qc = importlib.import_module("scrava_core.integrations.netsuite.query_constructor")
```

### 1. Create the mirror table

The query must be a **file path** when the table will be scheduled. A raw SQL string also works for an immediate run, but `QueryCorrespondence` will store that raw text and the scheduler will not be able to resolve a query file later.

```python
nsl.sql_link_table_creator(query_path, "SalesOrder", user=user_email)
```

`sql_link_table_creator`:

- reads the NetSuite query file (or SQL text);
- creates the mirror table from the query metadata;
- creates `<Table>_Staging`;
- records the correspondence row.

It does **not** define the primary key. Define it explicitly:

```python
nsl.define_pk_column("SalesOrder", ["ID"])       # simple PK
nsl.define_pk_column("SalesOrder", ["ID", "LINE"])  # composite PK
```

`define_pk_column` validates that the columns exist, converts them to `NOT NULL`, rejects duplicate combinations and validates the SQL Server 900-byte PK limit. It syncs the staging PK by default.

Do not call `sql_link_table_creator` on an existing table to "refresh" it. It can add a duplicate `QueryCorrespondence` row. Use schema sync and the upsert path instead.

### 2. Sync the schema

```python
preview = nsl.preview_mirror_schema_sync(query_path, "SalesOrder")
if preview["status"] == "ok" and preview["has_changes"]:
    nsl.sync_mirror_schema(query_path, "SalesOrder", drop_removed_columns=False)
```

- `preview_mirror_schema_sync` reports columns to add, removable non-PK columns, blocked PK columns and type mismatches.
- `sync_mirror_schema` applies the changes. Keep `drop_removed_columns=False` unless the user explicitly wants to drop columns.
- PK columns are protected from removal; type changes must be reviewed first.
- `verify_if_exists_on_server` / `verify_if_exists_on_netsuite` check table existence.
- `get_table_column_names` returns the physical mirror columns for PK selection.

### 3. Load and upsert

```python
from pathlib import Path

query_text = Path(query_path).read_text(encoding="utf-8")
df = nsl.get_netsuite_data(query_text)
if not isinstance(df, pd.DataFrame) or df.empty:
    raise RuntimeError("NetSuite returned no rows; aborting before staging/upsert.")

row_count = nsl.insert_data_on_staging_table(df, "SalesOrder")
pk_columns = nsl.get_pk_columns_from_table("SalesOrder")
nsl.upsert_from_staging_to_main(
    "SalesOrder",
    pk_columns=pk_columns,
    user=user_email,
    operation="Manual SalesOrder sync",
    allow_deletions=False,
)
```

Rules:

- `insert_data_on_staging_table` truncates and loads `<Table>_Staging`, coerces values to the SQL types, fills `SystemID` for the batch when the staging table has that column and returns the number of rows.
- If `df` is empty, it returns `0` **before truncating**; abort before calling the upsert, or stale staging rows can be merged.
- `get_netsuite_data` catches errors and returns an empty DataFrame. Check emptiness and log the failure; do not continue.
- `upsert_from_staging_to_main` uses a `MERGE` from staging to the main table, validates the PK exists in both tables, truncates staging after success and registers the operation in `SystemRegister`.
- `allow_deletions=False` is the safe default. `allow_deletions=True` adds `WHEN NOT MATCHED BY SOURCE THEN DELETE` and deletes **all** unmatched main rows; use it only for a full-sync table.
- `cleanup_unmatched=True` deletes unmatched rows inside a date window. If `date_column` is provided, it calls `delete_unmatched_in_period`; if not, it falls back to a full delete.
- The cleanup path requires an index whose first column is the date column. Use `ensure_index_on_table(table_name, [date_column], user=...)` before enabling cleanup. Without it, `delete_unmatched_in_period` returns a warning and the cleanup is skipped; staging is still truncated.
- Do not set `allow_deletions=True` and `cleanup_unmatched=True` together unless you really intend a full refresh plus a period cleanup.

### 4. Read mirror data

```python
df = nsl.select_data_from_scravalink_table(
    "SalesOrder",
    columns="ID, TRANDATE, USD",
    where_clause="TRANDATE >= '2026-01-01'",
)
```

- This is the **only** public reader for mirror tables.
- `where_clause` is appended raw. Use trusted constants only; never interpolate user input.
- It uses `get_connection()` internally, so both `LoginDB/NetSuiteCredentials.env` and `LoginDB/NetsuiteLink.env` must be configured even when you only read the local mirror.
- It returns an empty DataFrame and prints the error on failure; validate the result.
- For ad-hoc SQL Server reads not covered by the mirror reader, `get_sql_server_data(sql_query)` exists, but prefer the mirror reader.

### 5. Primary keys and renames

```python
nsl.verify_sql_table_has_pk("SalesOrder")       # bool
nsl.get_pk_columns_from_table("SalesOrder")     # list (may be empty)
nsl.change_pk("SalesOrder", ["ID", "LINE"])     # replace an existing PK
```

- `define_pk_column` is for a table with no PK.
- `change_pk` is for replacing an existing PK; it drops the current constraint, restores nullability for removed columns, rejects NULLs/duplicates and syncs staging by default.
- PK keys must fit SQL Server's 900-byte limit.
- Rename through `change_table_and_stagging_name(old, new)` (note the module's `stagging` spelling) or `rename_query_file_and_update_correspondence(old_path, new_path, table)`. Do not rename mirror tables manually.

### 6. Scheduling with UpdateBehavior

`QueryCorrespondence.UpdateBehavior` stores a JSON document. The scheduler (`scrava_core/integrations/netsuite/updater.py`) reads it and runs the job; the supervisor service is `Scravalink`.

```json
{
  "columna_periodo": "SO.TRANDATE",
  "fecha_base": {
    "mode": "relative",
    "amount": 1,
    "unit": "months",
    "direction": "ago"
  },
  "fecha_tope": {
    "mode": "absolute",
    "value": "2026-04-30"
  },
  "frecuencia": {
    "type": "cron",
    "args": {
      "cron": {"hour": 2, "minute": 30}
    }
  },
  "cleanup_unmatched": {
    "enabled": false
  }
}
```

Save it with the module, not with an ad-hoc `UPDATE`:

```python
import json

behavior = { ... }
nsl.change_update_behavior("SalesOrder", json.dumps(behavior, ensure_ascii=False))
# or remove scheduling:
nsl.clear_update_behavior("SalesOrder")
```

Semantics:

- `columna_periodo` is the date column used to filter the query. It can use the query alias (`SO.TRANDATE`); the scheduler maps it to the mirror column (`TRANDATE`).
- If `columna_periodo` is empty, the job runs without a date filter (full refresh).
- If `fecha_base` or `fecha_tope` is set, `columna_periodo` is mandatory; the absolute/relative boundary becomes `>=` / `<=` predicates.
- `frecuencia.type`: `cron`, `interval` or `datetime`. Prefer `cron`; common interval values may be normalized to cron by the updater to avoid reload drift.
- `cleanup_unmatched.enabled` with `date_column`/`period` controls deletion of rows that disappeared from the source. Without a period, cleanup is a full delete.
- The updater reloads jobs every 30 seconds; after saving `UpdateBehavior`, you do not need to restart the service.
- `get_update_behavior(table)` returns the stored JSON; `get_correspondence_table_data()` lists all TableName/query/behavior rows.

### 6b. Calendar of schedules (Scheduler tab)

The QueriesAdmin Scheduler tab (`scrava_core/integrations/netsuite/schedule_calendar_ui.py`) shows every `UpdateBehavior` as calendar events. The pure logic (expansion, moves, validation, next run) lives in `scrava_core/integrations/netsuite/schedule_calendar.py` and does not import Streamlit.

- A drag changes only `frecuencia`. `columna_periodo`, `fecha_base`, `fecha_tope` and `cleanup_unmatched` are kept.
- Drag rules: `once` moves the date and time; `daily` changes the time; `monthly` changes the day (clamped to 1..28) and the time; `weekly` and `weekdays` replace the weekday and change the time (`mon-fri` becomes an explicit list). `interval` and custom `cron` shapes are not draggable; edit them with the form.
- Recurring moves apply to the whole series and need confirmation. Moves to past dates are rejected.
- The calendar is the `ScravaCalendar` component (Custom Component v2, own JS engine in `scrava_core/ui/widgets/calendar_assets/`, rendered in the page DOM). Gestures used: `moved`, `confirmed`, `cancelled`, `create`, `undo`. A series move waits in session state and is shown through `pending_confirmation`; `confirmed` saves it, while `cancelled` or a rejected move increments `revert_token`. Ctrl+Z inside the component emits `undo`. See `scrava-apppages` for the page protocol.
- The new JSON is saved with `persist_schedule_behavior(table, json_text)`, which calls `mirror.change_update_behavior` (the same path as the form). Do not write `UpdateBehavior` with an ad-hoc `UPDATE`. The last saved move can be undone from the page.

### 7. Diagnostics and maintenance

| Function | Use |
|---|---|
| `get_query_real_path(table_name)` | Resolve the query file path and category from `QueryCorrespondence`. Returns a tuple or an error string. |
| `get_correspondence_table_data()` | Inspect all scheduled/linked tables. |
| `get_last_update_from_table(table_name)` | Last `SystemRegister` operation for the table. |
| `register_system_operation(user, table, operation)` | Audit an operation. |
| `delete_mirror_and_staging_tables(table_name)` | Drop mirror + staging and remove correspondence. Destructive. |
| `delete_mirror_table(table_name)` | Drop mirror + staging and remove correspondence. Destructive. |
| `drop_cleanup_indexes(table_name, date_column=None)` | Remove only the cleanup indexes created by the tool. |

## How to consume ScravaLink

### From pages

- Use `scrava_core/integrations/netsuite/pages/queries_admin.py` as the reference for query editing, mirror creation, schema sync, PK selection and scheduling.
- Import with `importlib` like QueriesAdmin does, or with normal imports in new code; do not duplicate the SQL logic in the page.
- Keep the page responsible for UI only: validation, confirmations and `LoadingSpinner`; leave table creation/upsert in `nsl`.
- If you cache mirror reads with `st.cache_data`, clear the cache after a sync (`st.cache_data.clear()` or the specific cached function).

### From Operations

- **Do not create an operation to upsert a ScravaLink mirror.** `acme_profile/operations/` is for other batch processes; ScravaLink has its own scheduler.
- If an Operation needs mirror data, read it with `select_data_from_scravalink_table` and assume the `Scravalink` service keeps it updated. Do not run staging/upsert inside the Operation.
- To add or change a sync schedule, update `UpdateBehavior` and let `updater.py` pick it up (reload every 30 seconds). A one-off manual sync is an administrative action in QueriesAdmin, not a new operation.

### From Modules

- Modules must not import Streamlit or render UI. If a module needs mirror data, call `select_data_from_scravalink_table`. For a one-off administrative sync, expose a function that orchestrates the `nsl` calls; recurring synchronization must remain in `UpdateBehavior` and the `Scravalink` service, not in a new Operation.
- Do not import `QueryConstructor` into a page and then call its mutators from multiple threads.

## Recommended end-to-end example

The flow below is a **manual/admin first load** (or a one-off repair run), not an Operation. For recurring synchronization, configure `UpdateBehavior` and let the `Scravalink` service run it.

```python
from pathlib import Path
import importlib
import pandas as pd

nsl = importlib.import_module("scrava_core.integrations.netsuite.mirror")
qc = importlib.import_module("scrava_core.integrations.netsuite.query_constructor")

query_path = Path("Queries/EngineQueries/Main/SalesOrder.sql").resolve()
table_name = "SalesOrder"

# 1) Create the mirror only if it does not exist; ensure the PK exists.
if not nsl.verify_if_exists_on_server(table_name):
    nsl.sql_link_table_creator(query_path, table_name, user=user_email)
if not nsl.verify_sql_table_has_pk(table_name):
    nsl.define_pk_column(table_name, ["ID"])

# 2) Keep the schema aligned with the query.
preview = nsl.preview_mirror_schema_sync(query_path, table_name)
if preview["status"] == "ok" and preview["has_changes"]:
    nsl.sync_mirror_schema(query_path, table_name, drop_removed_columns=False)

# 3) Load and merge.
query_text = query_path.read_text(encoding="utf-8")
df = nsl.get_netsuite_data(query_text)
if not isinstance(df, pd.DataFrame) or df.empty:
    raise RuntimeError("No rows returned by NetSuite; aborting.")

nsl.insert_data_on_staging_table(df, table_name)
nsl.upsert_from_staging_to_main(
    table_name,
    pk_columns=nsl.get_pk_columns_from_table(table_name),
    user=user_email,
    operation="SalesOrder sync",
    allow_deletions=False,
)
```

For recurring synchronization, do not move step 3 into `acme_profile/operations/`. Save an `UpdateBehavior` through `change_update_behavior`; the `Scravalink` service will run the same staging/upsert flow on its own schedule.

## Final checklist

- [ ] The query file keeps the `/*column*/`, `/*MainTable*/`, `/*JoinsSection*/`, `/*FiltersSection*/` markers.
- [ ] `ClearGlobalQueryData()` runs in a `finally` after any `QueryConstructor` flow.
- [ ] The query is saved under `Queries/EngineQueries/` and the `QueryCorrespondence` path points to a real file.
- [ ] `sql_link_table_creator` is used only when creating a mirror, followed by `define_pk_column`/`change_pk`.
- [ ] Schema is previewed before `sync_mirror_schema`; PK columns are not dropped.
- [ ] The NetSuite DataFrame is checked for emptiness before staging/upsert.
- [ ] `upsert_from_staging_to_main` receives the real PK columns; `allow_deletions` is intentional.
- [ ] No new Operation was created for a ScravaLink upsert; recurring sync is configured through `UpdateBehavior` and the `Scravalink` service.
- [ ] Cleanup has the required date index (`ensure_index_on_table`) and matches the query period.
- [ ] `UpdateBehavior` is valid JSON and saved with `change_update_behavior`; `columna_periodo` is present when dates are used.
- [ ] No raw `pyodbc` connections or hand-written MERGE statements were added.
- [ ] `where_clause` / raw SQL never contains unvalidated user input.

## Reference documentation

- `Docs/Integraciones/scrava-link.md` — functional overview of ScravaLink.
- `Docs/Modulos/Queries.md` — where SQL files live and how they are versioned.
- `Docs/Modulos/Modules.md` — Modules rules and data-access modules.
- `scrava_core/integrations/netsuite/pages/queries_admin.py` — reference consumer of both modules.
- `scrava_core/integrations/netsuite/query_constructor.py`, `mirror.py`, `updater.py` — source of truth.
- `Agent Skills/scrava-modules/SKILL.md` — general Modules conventions and data-access aliases.
