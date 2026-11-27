"""Process supervisor for Scrava deployments.

The package provides the supervisor primitives
(:mod:`scrava_core.supervisor.process_supervisor`), the Textual TUI
(:mod:`scrava_core.supervisor.tui`), the ANSI fallback
(:mod:`scrava_core.supervisor.process_monitor`) and the CLI
(:mod:`scrava_core.supervisor.cli`).

Importing the package has no side effects: the executable entry point is
:mod:`scrava_core.supervisor.cli`, exposed through ``app_admin_cli.py``.
"""
