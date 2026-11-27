"""Invalid fixture: declares PAGE_CONFIG but no Show callable."""

PAGE_CONFIG = {
    "id": "fixture.no_show",
    "title": "Sin Show",
}


def helper():
    """Not a page entry point."""
