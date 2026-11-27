---
name: scrava-operations
description: Use this skill when creating, modifying or extending a Scrava Operation (batch processes schedulable by the core, with no visual UI, in a profile operations package). Covers OPERATION_CONFIG, execution, logging and query paths.
---

# Skill: Operations Development in Scrava Core

Operations are batch processes that run without UI. The scheduler is core
(`scrava_core/scheduler/`); the operations themselves belong to the profile
package (example: `examples/profile_hello/operations/`).

## Golden rule

> If it runs on schedule and needs no UI, it belongs in a profile operation.

## Operation contract

Each operation module declares:

```python
OPERATION_CONFIG = {
    "id": "profile.sync_orders",
    "name": "Sync orders",
    "description": "Synchronizes orders from the source system.",
    "timeout_minutes": 60,
    "singleton": True,
}
```

and exposes `main()` or `run()`:

```python
def main() -> None:
    ...


if __name__ == "__main__":
    main()
```

The scheduler executes:

```bash
python -m <profile_package>.operations.<module>
```

- Keep the module runnable manually with the same command.
- Do not depend on command-line flags for the default behavior.
- Use plain ASCII in logs, no emojis.
- Do not render UI.

## Recommended file structure

1. Imports.
2. Configuration/constants (`QUERIES_PATH`, `PROCESS_NAME`,
   `OPERATION_CONFIG`).
3. Process functions.
4. `main()` and the `if __name__ == "__main__"` guard.

## Queries

- Business SQL lives in the profile's `queries/` directory.
- Resolve it from the package, not from a hardcoded absolute path:

```python
QUERIES_PATH = Path(__file__).resolve().parents[1] / "queries"
```

- Read with `encoding="utf-8"`.
- Use the core data-access modules; do not open loose connections unless the
  connection is not covered by `scrava_core.db`.

## ScravaLink

Do not create operations to upsert ScravaLink mirrors. ScravaLink owns its
synchronization pipeline (`scrava_core/integrations/netsuite/updater.py`,
service `Scravalink`). Configure `UpdateBehavior` through ScravaLink, not through
a new operation.

## Logging and errors

- Log start, progress and completion.
- Let exceptions propagate or log them with enough context.
- Avoid printing secrets.
- Use timeouts for external calls.

## Testing

- Unit test the process functions with mocked clients.
- Do not execute real downloads/scrapes in tests.
- Verify `OPERATION_CONFIG` is a literal and the entrypoint exists.
- Test manual execution with a dry-run or fixture.

## Checklist

- [ ] Operation is in the profile package.
- [ ] `OPERATION_CONFIG` has a stable id and name.
- [ ] `main()`/`run()` exists and is guarded.
- [ ] No UI, no emojis.
- [ ] Queries resolve from the profile package.
- [ ] No secrets or hardcoded credentials.
- [ ] Tests mock external services.
