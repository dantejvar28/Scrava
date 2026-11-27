# Scrava Core

See [AGENTS.md](AGENTS.md) for the full agent guide.

Quick rules:

- This repo is the **core**; client code belongs in a separate profile package.
- Core modules must not import a concrete profile.
- Profiles should import only `scrava_core.api`.
- Run `pytest tests/core -q` before finishing.
- Update `docs/` and the matching `scrava-*` skills when conventions change.
- Never commit secrets, `LoginDB/` or `Data/`.

The default example profile is `examples/profile_hello/`; the deployment selects
its profile with `[app].profile_package` in `config/scrava.toml`.
