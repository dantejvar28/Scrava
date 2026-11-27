"""Low-priority v2 page declaration fixture."""

PAGE_CONFIG = {
    "id": "profile.board",
    "title": "Tablero",
    "visible": True,
    "min_role": "Analist",
    "priority": 10,
    "group": "General",
}


def Show():
    """Render the page."""
