"""Deployment wrapper for the Scrava process supervisor."""

from scrava_core.supervisor.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
