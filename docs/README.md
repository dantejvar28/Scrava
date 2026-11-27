# Documentation

- [Architecture](architecture.md) — core/profile boundaries, repository layout
  and design decisions.
- [Profiles](profiles.md) — how to build and configure a profile.
- [Updates](updates.md) — optional component updates and the supervisor TUI.
- [Development](development.md) — local setup, Docker SQL Server and tests.
- [Migration plan](migration-plan.md) — historical plan used to extract the core
  from the Scrava monorepo.

## Development

- [Contributing](../CONTRIBUTING.md)
- [Security policy](../SECURITY.md)
- [Code of conduct](../CODE_OF_CONDUCT.md)

## Skills

The `scrava-*` skills live under `Agent Skills/` and are mirrored to
`.agents/skills/`, `.claude/skills/` and `.opencode/skills/`:

- `scrava-development` — general architecture and conventions.
- `scrava-apppages` — pages and `PAGE_CONFIG`.
- `scrava-modules` — reusable backend modules.
- `scrava-operations` — batch operations and scheduler.
- `scrava-profiles` — profile packages and manifests.
- `scrava-scravalink` — NetSuite mirror.
- `scrava-mercadolibre` — Mercado Libre client.
