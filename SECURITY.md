# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| `0.14.x` | Yes |
| Older | Best effort |

## Reporting a vulnerability

Do **not** open a public issue for a security vulnerability.

Report it privately to the maintainers through the repository security advisory
feature or by email to the address listed in the repository profile. Include:

- a description of the issue and impact;
- steps to reproduce;
- affected versions;
- any suggested fix.

We will acknowledge the report and coordinate a fix and disclosure.

## Secrets

- Never commit `.env` files, `LoginDB/`, `Data/`, tokens or passwords.
- Credentials belong in `LoginDB/*.env` on the deployment server.
- If a secret is committed, rotate it immediately and remove it from history.

## SQL

- Use parameterized queries (`?` placeholders) for all user-provided values.
- Never interpolate table or column names without validation.
- Validate identifiers with the helpers in `scrava_core.db.sources` and
  `scrava_core.db.connections`.

## Authentication

- Passwords are hashed with bcrypt.
- Session state is per Streamlit session.
- Page access is enforced by role level (`MinRolAccess` / `min_role`).
- Keep `allow_self_registration` disabled unless the deployment explicitly needs
  it.

## Dependencies

- Keep dependencies pinned in `requirements.txt` and `pyproject.toml`.
- Review dependency updates before merging.
- Do not add a dependency that executes code at import time without a clear need.

## Reporting checklist

- [ ] No secrets in the report.
- [ ] The report does not include real customer data.
- [ ] A private channel is used.
