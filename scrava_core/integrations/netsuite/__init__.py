"""NetSuite integration of the core.

Public surface:

- :func:`get_connection`: lazy DSN connection backed by the deployment
  credentials file.
- :func:`get_netsuite_data_with_query`: query helper returning a DataFrame.

Profile-specific queries live in the profile, never here.
"""

from __future__ import annotations

from scrava_core.integrations.netsuite.client import (
    CREDENTIALS_FILE,
    NetSuiteError,
    get_connection,
    get_netsuite_data_with_query,
)

__all__ = [
    "CREDENTIALS_FILE",
    "NetSuiteError",
    "get_connection",
    "get_netsuite_data_with_query",
]
