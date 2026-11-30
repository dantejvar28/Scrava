# Optional component updates

Core updates are **opt-in**. A deployment pins a core tag and decides when to
move. The supervisor TUI exposes a small update selector so an operator can run
the update commands declared by the deployment.

The UI is intentionally generic: it does not know how to update the core. It
lists the components declared in `config/scrava.toml`, asks for the branch or tag
of each one and runs the configured command.

## Configuration

```toml
[updates]
enabled = true

[updates.components.core]
label = "Scrava Core"
description = "Instala el tag o la rama elegida del paquete scrava-core."
command = [
  "python", "-m", "pip", "install", "--upgrade",
  "scrava-core @ git+{repo}@{ref}",
]
repo = "https://github.com/dantejvar28/Scrava"
remote = "origin"
refs = ["main", "v0.16.0"]
default_ref = "v0.16.0"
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
| `command` | Argument list. `python`/`python3` resolves to the running interpreter. `{ref}` and `{repo}` are substituted (see below). |
| `cwd` | Optional working directory, relative to the deployment root. |
| `timeout` | Seconds before the command is killed. |
| `requires_clean_git` | Refuse to run when the target checkout has local changes. |
| `repo` | Remote URL used by `{repo}` and by ref discovery. Optional. |
| `remote` | Remote name used to discover refs when only `cwd` is available. Defaults to `origin`. |
| `refs` | Optional static list of branches/tags. When present it replaces discovery. |
| `default_ref` | Ref preselected in the picker and used when a command needs a ref but none was chosen. |

### Placeholders

Every command argument is expanded before the command runs:

- `{ref}` becomes the branch or tag chosen by the operator (or `default_ref`).
  If the command uses `{ref}` and no ref is available, the update fails with a
  clear message instead of running the command.
- `{repo}` becomes the component `repo`. If the command uses `{repo}` without a
  `repo` key, the update fails.

Placeholders are plain text replacement inside each argument; commands are
always executed without a shell, so both values are safe to interpolate.

### Where the refs come from

The TUI fills the picker like this:

1. If `refs` is declared, that static list is used and discovery is skipped.
2. Otherwise, when `repo` is set, `git ls-remote` lists the remote branches and
   tags of that repository.
3. Otherwise, when `cwd` points to a git checkout, `git ls-remote <remote>`
   lists the branches of the configured `remote` (`origin` by default).
4. If discovery fails (offline, missing remote, no git), the picker is skipped
   and `default_ref` is used.

Discovery is dynamic: new tags and branches appear without editing the config.
A static `refs` list overrides discovery, which keeps a closed catalogue of
allowed refs. Any ref chosen must pass validation (no whitespace, `..`, `//`,
`@{`, `.lock`, backslashes or shell metacharacters). When `refs` is declared,
`default_ref` must be one of its entries.

## Examples

### a) Core installed from pip with a tag or branch

```toml
[updates.components.core]
label = "Scrava Core"
description = "Instala el tag o la rama elegida del paquete scrava-core."
command = ["python", "-m", "pip", "install", "--upgrade", "scrava-core @ git+{repo}@{ref}"]
repo = "https://github.com/dantejvar28/Scrava"
default_ref = "v0.16.0"
timeout = 600
```

The operator picks `v0.16.0` (production) or `main` / a feature branch
(testing). The rendered command is:

```text
python -m pip install --upgrade "scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.16.0"
```

### b) Profile checkout updated by a wrapper script

```toml
[updates.components.profile]
label = "Perfil"
description = "Actualiza el checkout del perfil a la rama o tag elegido."
command = ["python", "scripts/update_profile.py", "--ref", "{ref}"]
cwd = "."
remote = "origin"
default_ref = "main"
requires_clean_git = true
timeout = 300
```

`scripts/update_profile.py` belongs to the profile repository (the core does not
ship it). It must validate the ref, run `git fetch --prune origin`, then
`git checkout <ref>` and `git pull --ff-only`, and exit non-zero on failure.
Because only `cwd` is configured, the picker lists the branches of `origin`.

## TUI usage

1. Open `python app_admin_cli.py`.
2. Press `u` (or type `updates` in the prompt).
3. Select one or more components (or **Todo** for every configured component).
4. Confirm with **Actualizar**.
5. For each selected component, the **Rama / tag** screen appears; the
   configured `default_ref` is highlighted. Pick a ref and confirm with
   **Continuar**. `Escape` cancels the whole update.
6. The update starts by itself once every ref is chosen.
7. Follow the output in the **Actividad** panel. Each line shows the component
   and the ref used.
8. Restart the application and services after a core update.

Components without selectable refs are not shown a picker: they use
`default_ref` when declared and run without one otherwise. The update runs in a
background thread; the TUI stays responsive.

## Safety

- `[updates].enabled` defaults to false when the section is missing; the
  example config enables it explicitly.
- Commands are executed without a shell, so shell metacharacters are not
  interpreted.
- Do not put secrets in the command; use `LoginDB/*.env`.
- Use `requires_clean_git = true` for repository pulls.
- Keep timeouts finite.
- The TUI does not auto-merge, auto-deploy or update on a timer.

## Choosing a ref in production

- **Core:** pin a release tag (`default_ref = "v0.16.0"`). Deploy the tag,
  reinstall, restart the services.
- **Profile:** stay on `main` (or the deployment branch) with
  `requires_clean_git = true`.
- **Branches and feature refs are for testing.** They move under your feet and
  are not reproducible; do not leave a deployment pointing at a branch on
  purpose.
- Prefer a static `refs` list in production to keep the picker narrow, for
  example `refs = ["v0.16.0", "v0.15.0"]`.
- After a core update, reinstall the profile dependencies if they pin the core,
  run the migrations explicitly and restart every service.
- The TUI never merges: a `git pull --ff-only` fails instead of creating a merge
  commit.

## Core pin

For production, pin an exact tag in `requirements.txt`:

```text
scrava-core @ git+https://github.com/dantejvar28/Scrava@v0.16.0
```

Update by changing the pin, running tests and deploying. Keep the TUI
`default_ref` in sync with that pin so both paths install the same version.

## Limitations

- The running process keeps the old Python modules in memory; restart after an
  update.
- A development checkout that still contains a local `scrava_core/` directory
  shadows the installed package: remove it before relying on package updates.
- Database migrations are not run automatically. Apply them explicitly and take
  a backup first.
