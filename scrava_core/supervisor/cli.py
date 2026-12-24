"""Command line interface for the Scrava process supervisor.

The deployment entrypoint is ``app_admin_cli.py``, which only forwards to
:func:`main`. Configuration, state and logs live under the runtime directories
resolved by :func:`scrava_core.runtime.resolve_runtime`.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from scrava_core.runtime import resolve_runtime
from scrava_core.supervisor import process_supervisor as supervisor


RUNTIME = resolve_runtime()
APP_ROOT = RUNTIME.app_root


def get_query_files():
    """Get all .sql files from Queries/EngineQueries and classify them."""
    query_files = []
    queries_folder = RUNTIME.engine_queries_dir

    queries_folder.mkdir(parents=True, exist_ok=True)

    for root, _, files in os.walk(queries_folder):
        for file_name in files:
            if not file_name.endswith(".sql"):
                continue

            file_path = Path(root) / file_name
            parent = file_path.parent.name
            if parent == "Main":
                category = "Main"
            else:
                parent1 = file_path.parent.parents[1].name if len(file_path.parent.parents) > 1 else ""
                category = "User" if parent1 == "User" else "Other"

            relative_path = file_path.relative_to(queries_folder).as_posix()
            query_files.append(
                {
                    "name": file_name,
                    "path": str(file_path),
                    "display_name": relative_path,
                    "category": category,
                }
            )

    query_files.sort(key=lambda item: item["display_name"].lower())
    return query_files


def initialize_required_directories():
    """Create required app directories if they do not exist."""
    required_dirs = [
        RUNTIME.engine_queries_dir / "Main",
        RUNTIME.engine_queries_dir / "User",
        RUNTIME.queries_dir / "Main",
    ]
    for directory in required_dirs:
        directory.mkdir(parents=True, exist_ok=True)


def initialize_scravalink_components():
    """Initialize ScravaLink base components for service startup."""
    from scrava_core.integrations.netsuite import mirror as nsl

    print("[init] Verificando componentes de ScravaLink...")

    correspondence_exists = nsl.verify_if_exists_on_server("QueryCorrespondence")
    if correspondence_exists is False:
        print("[init] Tabla QueryCorrespondence no existe. Creando...")
        nsl.create_correspondence_query_to_table()
    else:
        print("[init] Tabla QueryCorrespondence verificada.")

    alignment_result = nsl.ensure_staging_tables_pk_alignment(auto_fix_missing_pk=False)
    if alignment_result:
        print("[init] Verificacion de PK en staging completada.")

    query_files = get_query_files()
    print(f"[init] Consultas detectadas: {len(query_files)}")


def initialize_users_table() -> bool:
    """Verify that the configured users table exists, creating it if missing."""
    from scrava_core.auth.sqlserver import ensure_users_table
    from scrava_core.config import load_config
    from scrava_core.db.connections import ConnectionManager, load_connections

    try:
        app_config = load_config(app_root=APP_ROOT)
        connections = load_connections(
            config_path=app_config.runtime.config_path,
            app_root=app_config.runtime.app_root,
        )
        manager = ConnectionManager(connections, app_config.runtime)
        table_name = app_config.auth.users_table
        print(f"[init] Verificando tabla de usuarios '{table_name}'...")
        created = ensure_users_table(manager, app_config.auth)
        if created:
            print(f"[init] Tabla de usuarios '{table_name}' creada.")
        else:
            print(f"[init] Tabla de usuarios '{table_name}' verificada.")
        return True
    except Exception as exc:
        print(f"[init] Advertencia: no se pudo verificar la tabla de usuarios: {exc}")
        return False


def initialize_app_components():
    """Run all startup initializers for the app."""
    initialize_required_directories()
    initialize_users_table()
    initialize_scravalink_components()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Supervisor de procesos para Streamlit y jobs operativos"
    )
    subparsers = parser.add_subparsers(dest="command")

    for cmd in ["start", "stop", "restart"]:
        command_parser = subparsers.add_parser(cmd)
        command_parser.add_argument("service", help="Nombre de servicio o all")

    subparsers.add_parser("status")

    logs_parser = subparsers.add_parser("logs")
    logs_parser.add_argument("service", help="Nombre de servicio")
    logs_parser.add_argument("-n", "--lines", type=int, default=80)
    logs_parser.add_argument("-f", "--follow", action="store_true")

    monitor_parser = subparsers.add_parser("monitor")
    monitor_parser.add_argument(
        "--classic",
        action="store_true",
        help="Usar el monitor ANSI anterior en lugar de la TUI",
    )
    subparsers.add_parser("config")
    return parser


def _print_status(config: dict, state: dict) -> None:
    rows = supervisor.list_service_status(config, state, persist_fix=True)
    print("Estado de servicios:")
    for row in rows:
        pid_text = row["pid"] if row["pid"] is not None else "-"
        health_text = row.get("health", "-")
        print(f"- {row['service']}: {row['status']} health={health_text} pid={pid_text}")


def _show_logs(service_name: str, line_count: int, follow: bool) -> None:
    lines = supervisor.read_log_tail(service_name, line_count)
    if lines:
        print("".join(lines), end="")
    else:
        print(f"No hay logs para {service_name}.")

    if follow:
        supervisor.follow_logs(service_name)


def run_tui() -> int:
    try:
        from scrava_core.supervisor.tui import run_tui as start_tui
    except ImportError:
        print("La TUI requiere Textual. Instala con: python -m pip install -r requirements.txt")
        return 3
    return start_tui()


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        initialize_users_table()
        return run_tui()

    if args.command == "monitor":
        initialize_users_table()
        if getattr(args, "classic", False):
            from scrava_core.supervisor import process_monitor

            return process_monitor.run_monitor()
        return run_tui()

    config = supervisor.load_config()
    state = supervisor.load_state()

    try:
        if args.command in {"start", "stop", "restart"}:
            if args.command in {"start", "restart"}:
                initialize_app_components()
            for message in supervisor.run_action(args.command, args.service, config, state):
                print(message)
            supervisor.save_state(state)
            return 0

        if args.command == "status":
            _print_status(config, state)
            supervisor.save_state(state)
            return 0

        if args.command == "logs":
            _show_logs(args.service, args.lines, args.follow)
            return 0

        if args.command == "config":
            print(f"Config: {supervisor.CONFIG_PATH}")
            print(f"State: {supervisor.STATE_PATH}")
            print(f"Logs:  {supervisor.LOGS_DIR}")
            return 0

        parser.print_help()
        return 1
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
