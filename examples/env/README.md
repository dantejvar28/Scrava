# Environment file templates

Copy the files you need to `LoginDB/` at the deployment root and replace the
placeholders. Never commit the real files.

```bash
mkdir -p LoginDB
cp "examples/env/User Local.env.example" "LoginDB/User Local.env"
cp "examples/env/UserSources.env.example" "LoginDB/UserSources.env"
cp "examples/env/NetsuiteIntermediateDB.env.example" "LoginDB/NetsuiteIntermediateDB.env"
cp "examples/env/NetSuiteCredentials.env.example" "LoginDB/NetSuiteCredentials.env"
cp "examples/env/NetsuiteLink.env.example" "LoginDB/NetsuiteLink.env"
cp "examples/env/MailLogin.env.example" "LoginDB/MailLogin.env"
```

The connection names and env file paths are declared in
`config/scrava.toml` under `[connections.<name>]`.
