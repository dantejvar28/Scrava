# Optional component updates

Core updates are **opt-in**. A deployment pins a core tag and decides when to
move. The supervisor TUI exposes a small update selector so an operator can run
the update commands declared by the deployment.

The UI is intentionally generic: it does not know how to update the core. It
lists the components declared in `config/scrava.toml` and runs the command
configured for each one.

## Configuration

```toml
[updates]
enabled = true

[updates.components.core]
label = "Scrava Core"
description = "Instala el tag configurado del paquete scrava-core."
command = [
  "python", "-m", "pip", "install", "--upgrade",
  "scrava-core @ git+https://github.com/dantejvar28/Scrava-Core@v0.15.0",
]
timeout = 600

[updates.components.profile]
label = "Repositorio actual"
description = "Actualiza el checkout del perfil con git pull --ff-only."
command = ["git", "pull", "--ff-only"]
requires_clean_git = true
timeout = 120
```

| Key | Meaning |
|---|---|
| `enabled` | On `[updates]`: master switch. If false or missing, the TUI refuses to update. On a component: set to false to hide it from the selector. |
| `label` | Name shown in the selector. |
| `description` | Optional explanation. |
| `command` | Argument list. `python`/`python3` resolves to the running interpreter. |
| `cwd` | Optional working directory, relative to the deployment root. |
| `timeout` | Seconds before the command is killed. |
| `requires_clean_git` | Refuse to run when the target checkout has local changes. |

## TUI usage

1. Open `python app_admin_cli.py`.
2. Press `u` (or type `updates` in the prompt).
3. Select one or more components.
4. Select **Todo** to run every configured component.
5. Confirm with **Actualizar**.
6. Follow the output in the **Actividad** panel.
7. Restart the application and services after a core update.

The update runs in a background thread; the TUI stays responsive.

## Safety

- `[updates].enabled` defaults to false when the section is missing; the
  example config enables it explicitly.
- Commands are executed without a shell, so shell metacharacters are not
  interpreted.
- Do not put secrets in the command; use `LoginDB/*.env`.
- Use `requires_clean_git = true` for repository pulls.
- Keep timeouts finite.
- The TUI does not auto-merge, auto-deploy or update on a timer.

## Core pin

For production, pin an exact tag:

```text
scrava-core @ git+https://github.com/dantejvar28/Scrava-Core@v0.15.0
```

Update by changing the tag, running tests and deploying. The TUI command should
update the same pin (for example through a small `scripts/update_core.py` in the
profile repository) so the change survives the next `pip install`.

## Limitations

- The running process keeps the old Python modules in memory; restart after an
  update.
- In a development checkout that still contains a local `scrava_core/` copy, the
  local source shadows the installed package. Remove the local copy before
  relying on package updates.
- Database migrations are not run automatically. Apply them explicitly and take
  a backup first.
