"""Generic NetSuite client shared by every profile.

Only the transport lives here: opening a DSN connection and running a query.
The Bench-specific queries and transformations belong to the profile
(``scrava_profile/modules/netsuite_data/extraction.py``).

Credentials are read lazily from
``<credentials_dir>/NetSuiteCredentials.env`` on every connection attempt.
Importing this module never reads the file, never touches ``os.environ`` and
never opens a connection. The values are loaded with
``load_dotenv(override=False)`` so real process variables win, and the
environment is restored afterwards to avoid leaking secrets into the process.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from scrava_core.runtime import resolve_runtime

__all__ = [
    "CREDENTIALS_FILE",
    "NetSuiteError",
    "get_connection",
    "get_netsuite_data_with_query",
]

CREDENTIALS_FILE = "NetSuiteCredentials.env"

_REQUIRED_VARIABLES = ("NETSUITE_DSN", "NETSUITE_USER", "NETSUITE_PASSWORD")


class NetSuiteError(RuntimeError):
    """Raised when the NetSuite client cannot be configured or imported."""


def _import_pyodbc():
    try:
        return importlib.import_module("pyodbc")
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise NetSuiteError(
            "pyodbc is required to connect to NetSuite. "
            "Install it with 'pip install pyodbc'."
        ) from exc


def _load_credentials() -> dict[str, str]:
    """Read the NetSuite credentials without leaving traces in ``os.environ``."""
    env_path = resolve_runtime().credentials_dir / CREDENTIALS_FILE
    if not env_path.is_file():
        raise NetSuiteError(
            "NetSuite credentials not found. Expected the file "
            f"'{env_path}'. Create it with NETSUITE_DSN, NETSUITE_USER and "
            "NETSUITE_PASSWORD."
        )

    before = dict(os.environ)
    try:
        load_dotenv(dotenv_path=env_path, override=False)
        values = {name: os.environ.get(name) for name in _REQUIRED_VARIABLES}
    finally:
        for key in list(os.environ):
            if key not in before:
                del os.environ[key]
        for key, value in before.items():
            if os.environ.get(key) != value:
                os.environ[key] = value

    missing = [name for name, value in values.items() if not value or not value.strip()]
    if missing:
        raise NetSuiteError(
            "Missing NetSuite credentials in "
            f"'{env_path}': {', '.join(missing)}."
        )

    return {name: value.strip() for name, value in values.items()}  # type: ignore[union-attr]


def get_connection():
    """Open and return a NetSuite pyodbc connection (autocommit)."""
    credentials = _load_credentials()
    pyodbc = _import_pyodbc()

    connection_string = (
        f"DSN={credentials['NETSUITE_DSN']};"
        f"UID={credentials['NETSUITE_USER']};"
        f"PWD={credentials['NETSUITE_PASSWORD']}"
    )
    return pyodbc.connect(connection_string, autocommit=True)


def get_netsuite_data_with_query(query: str) -> pd.DataFrame:
    """Run ``query`` against NetSuite and return the rows as a DataFrame.

    The connection is opened on demand and always closed, including when the
    query raises.
    """
    connection = get_connection()
    try:
        return pd.read_sql(query, connection)
    finally:
        connection.close()
