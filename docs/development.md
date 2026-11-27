# Local development

## Python

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest tests/core -q
```

## SQL Server with Docker

The core needs SQL Server for a real deployment, but the test suite does not.

```bash
export MSSQL_SA_PASSWORD='ChangeMe_12345!'
docker compose -f docker-compose.dev.yml up -d
```

Create `LoginDB/User Local.env` (never commit it):

```text
DB_SERVER=localhost,1433
DB_NAME=ScravaDev
DB_USER=sa
DB_PASS=ChangeMe_12345!
```

Use the same pattern for `UserSources.env`, `NetsuiteIntermediateDB.env`,
`NetSuiteCredentials.env` and `NetsuiteLink.env` as needed by your deployment.

## Run the shell

```bash
cp config/scrava.toml.example config/scrava.toml
streamlit run main.py
```

The example profile is `examples/profile_hello`. Replace
`[app].profile_package` with your profile package when one exists.

## Supervisor

```bash
python app_admin_cli.py start all
python app_admin_cli.py status
python app_admin_cli.py logs Scrava -n 120
```
