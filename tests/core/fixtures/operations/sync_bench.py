"""Operation fixture with a full OPERATION_CONFIG."""

OPERATION_CONFIG = {
    "id": "fixture.sync",
    "name": "Sincronizar Bench",
    "description": "Sincroniza las publicaciones del bench",
    "timeout_minutes": 45,
    "singleton": True,
}


def main():
    """Run the operation."""
