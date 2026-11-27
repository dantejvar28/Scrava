"""Invalid fixture: declares OPERATION_CONFIG but no callable entry point."""

OPERATION_CONFIG = {
    "id": "fixture.no_entrypoint",
    "name": "Sin entrada",
}


def helper():
    """Not a scheduler entry point."""
