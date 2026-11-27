import os
import sys
import time
import ctypes

if os.name == "nt":
    import msvcrt
else:
    import select

from scrava_core.supervisor import process_supervisor as supervisor


_ANSI_READY = False


def _enable_ansi_if_needed() -> bool:
    global _ANSI_READY
    if _ANSI_READY:
        return True

    if os.name != "nt":
        _ANSI_READY = True
        return True

    try:
        kernel32 = ctypes.windll.kernel32
        stdout_handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(stdout_handle, ctypes.byref(mode)) == 0:
            return False
        new_mode = mode.value | 0x0004
        if kernel32.SetConsoleMode(stdout_handle, new_mode) == 0:
            return False
        _ANSI_READY = True
        return True
    except Exception:
        return False


def _clear_screen(fast: bool = False) -> None:
    if fast and _enable_ansi_if_needed():
        sys.stdout.write("\x1b[H\x1b[J")
        sys.stdout.flush()
        return
    os.system("cls" if os.name == "nt" else "clear")


def _clear_rendered_block(previous_frame_lines: list) -> None:
    previous_count = len(previous_frame_lines)
    if previous_count <= 0:
        return

    if _enable_ansi_if_needed():
        lines_up = max(previous_count - 1, 0)
        if lines_up:
            sys.stdout.write(f"\x1b[{lines_up}A")
        sys.stdout.write("\x1b[J")
        sys.stdout.flush()
        return

    _clear_screen(fast=False)


def _render_frame_diff(frame_text: str, previous_frame_lines: list) -> list:
    current_lines = frame_text.splitlines()
    previous_lines = previous_frame_lines or []
    current_count = len(current_lines)
    previous_count = len(previous_lines)

    if _enable_ansi_if_needed():
        if previous_count > 1:
            sys.stdout.write(f"\x1b[{previous_count - 1}A")

        max_lines = max(previous_count, current_count)
        for index in range(max_lines):
            new_line = current_lines[index] if index < current_count else ""
            old_line = previous_lines[index] if index < previous_count else None

            if old_line != new_line:
                sys.stdout.write("\r")
                sys.stdout.write(new_line)
                sys.stdout.write("\x1b[K")

            if index < max_lines - 1:
                sys.stdout.write("\n")

        if max_lines == 0:
            sys.stdout.write("\r")
        elif current_count > 0:
            # Keep cursor parked at the end of the last visible line.
            sys.stdout.write("\r")
            sys.stdout.write(current_lines[-1])
            sys.stdout.write("\x1b[K")

        sys.stdout.flush()
        return current_lines

    _clear_screen(fast=False)
    print(frame_text)
    return current_lines


def _resolve_target(selector: str, service_names: list) -> str:
    raw = (selector or "").strip()
    if raw.lower() == "all":
        return "all"

    if raw.isdigit():
        index = int(raw) - 1
        if 0 <= index < len(service_names):
            return service_names[index]

    if raw in service_names:
        return raw

    raise ValueError("Servicio invalido. Usa nombre, indice o 'all'.")


def _build_table(rows: list) -> str:
    service_header = "SERVICES"
    status_header = "STATUS"
    health_header = "HEALTH"
    service_w = max(len(service_header), *(len(str(row["service"])) for row in rows), 10)
    status_w = max(len(status_header), *(len(str(row["status"])) for row in rows), 8)
    health_w = max(len(health_header), *(len(str(row.get("health", "-"))) for row in rows), 10)

    top = "╭" + "─" * (service_w + status_w + health_w + 8) + "╮"
    header = "│ " + "SERVICES".ljust(service_w + status_w + health_w + 6) + "│"
    separator = (
        "├"
        + "─" * (service_w + 2)
        + "┬"
        + "─" * (status_w + 2)
        + "┬"
        + "─" * (health_w + 2)
        + "┤"
    )
    lines = [top, header, separator]

    for row in rows:
        service_text = str(row["service"]).ljust(service_w)
        status_text = str(row["status"]).ljust(status_w)
        health_text = str(row.get("health", "-")).ljust(health_w)
        lines.append(f"│ {service_text} │ {status_text} │ {health_text} │")

    bottom = (
        "╰"
        + "─" * (service_w + 2)
        + "┴"
        + "─" * (status_w + 2)
        + "┴"
        + "─" * (health_w + 2)
        + "╯"
    )
    lines.append(bottom)
    return "\n".join(lines)


def _print_help() -> None:
    print("Comandos:")
    print("  start <servicio|indice|all>")
    print("  stop <servicio|indice|all>")
    print("  restart <servicio|indice|all>")
    print("  logs <servicio|indice> [lineas]")
    print("  follow <servicio|indice>")
    print("  watch [segundos]")
    print("  refresh")
    print("  q (detiene todo y sale)")


def _print_watch_help(refresh_seconds: float) -> None:
    print(
        "Modo watch: c=comandos | q=detener todo y salir | +=mas rapido | -=mas lento "
        f"| refresh={refresh_seconds:.1f}s"
    )


def _stop_all_before_exit(config: dict, state: dict) -> list:
    messages = supervisor.run_action("stop", "all", config, state)
    supervisor.save_state(state)
    return messages


def _read_key_non_blocking() -> str | None:
    if os.name == "nt":
        if not msvcrt.kbhit():
            return None
        key = msvcrt.getwch()
        if key in {"\x00", "\xe0"}:
            # Consumir secuencia extendida (flechas, F-keys).
            _ = msvcrt.getwch()
            return None
        return key.lower()

    readable, _, _ = select.select([sys.stdin], [], [], 0)
    if not readable:
        return None
    return sys.stdin.read(1).lower()


def _watch_services(config: dict, state: dict, refresh_seconds: float = 2.0) -> None:
    refresh_seconds = max(0.5, float(refresh_seconds))
    previous_snapshot = {}
    previous_frame_lines = []

    try:
        while True:
            rows = supervisor.list_service_status(config, state, persist_fix=True)
            supervisor.save_state(state)

            frame_parts = [
                _build_table(rows),
                "",
                (
                    f"Modo watch activo (refresh={refresh_seconds:.1f}s). "
                    "Ctrl+C para volver al monitor."
                ),
            ]

            current_snapshot = {row["service"]: (row["status"], row.get("health", "-")) for row in rows}
            events = []
            for service_name, values in current_snapshot.items():
                if service_name in previous_snapshot and previous_snapshot[service_name] != values:
                    old_status, old_health = previous_snapshot[service_name]
                    new_status, new_health = values
                    events.append(
                        f"{service_name}: {old_status}/{old_health} -> {new_status}/{new_health}"
                    )

            if events:
                frame_parts.append("")
                frame_parts.append("Cambios detectados:")
                for line in events:
                    frame_parts.append(f"- {line}")

            previous_snapshot = current_snapshot
            previous_frame_lines = _render_frame_diff("\n".join(frame_parts), previous_frame_lines)
            time.sleep(refresh_seconds)
    except KeyboardInterrupt:
        _clear_rendered_block(previous_frame_lines)
        print("\nSaliendo de watch...")


def _watch_until_action(
    config: dict,
    state: dict,
    last_messages: list,
    refresh_seconds: float,
) -> tuple:
    refresh_seconds = max(0.5, float(refresh_seconds))
    previous_snapshot = {}
    previous_frame_lines = []
    _clear_screen(fast=True)

    while True:
        rows = supervisor.list_service_status(config, state, persist_fix=True)
        supervisor.save_state(state)

        frame_parts = [_build_table(rows), ""]
        for index, row in enumerate(rows, start=1):
            pid_text = row["pid"] if row["pid"] is not None else "-"
            health_text = row.get("health", "-")
            frame_parts.append(
                f"{index}. {row['service']} | {row['status']} | {health_text} | pid={pid_text}"
            )

        frame_parts.append("")
        frame_parts.append(
            "Modo watch: c=comandos | q=detener todo y salir | +=mas rapido | -=mas lento "
            f"| refresh={refresh_seconds:.1f}s"
        )
        if last_messages:
            frame_parts.append("")
            frame_parts.append("Ultimo resultado:")
            for message in last_messages[-6:]:
                frame_parts.append(f"- {message}")

        current_snapshot = {row["service"]: (row["status"], row.get("health", "-")) for row in rows}
        events = []
        for service_name, values in current_snapshot.items():
            if service_name in previous_snapshot and previous_snapshot[service_name] != values:
                old_status, old_health = previous_snapshot[service_name]
                new_status, new_health = values
                events.append(f"{service_name}: {old_status}/{old_health} -> {new_status}/{new_health}")

        if events:
            frame_parts.append("")
            frame_parts.append("Cambios detectados:")
            for line in events:
                frame_parts.append(f"- {line}")

        previous_snapshot = current_snapshot
        previous_frame_lines = _render_frame_diff("\n".join(frame_parts), previous_frame_lines)

        end_time = time.time() + refresh_seconds
        while time.time() < end_time:
            key = _read_key_non_blocking()
            if not key:
                time.sleep(0.08)
                continue

            if key == "q":
                _clear_screen(fast=True)
                return ("quit", refresh_seconds)
            if key == "c":
                _clear_screen(fast=True)
                return ("command", refresh_seconds)
            if key == "+":
                refresh_seconds = max(0.5, refresh_seconds - 0.5)
                break
            if key == "-":
                refresh_seconds = min(20.0, refresh_seconds + 0.5)
                break


def _run_command_prompt(config: dict, state: dict, last_messages: list) -> list:
    rows = supervisor.list_service_status(config, state, persist_fix=True)
    supervisor.save_state(state)
    service_names = [row["service"] for row in rows]

    _clear_screen()
    print(_build_table(rows))
    print()
    _print_help()
    if last_messages:
        print("\nUltimo resultado:")
        for message in last_messages[-6:]:
            print(f"- {message}")

    command_line = input("\nmonitor> ").strip()
    if not command_line:
        return ["Sin cambios."]

    tokens = command_line.split()
    command = tokens[0].lower()

    if command in {"q", "quit", "exit"}:
        return ["__QUIT__"]

    if command in {"refresh", "r"}:
        return ["Monitor actualizado."]

    if command in {"start", "stop", "restart"}:
        if len(tokens) < 2:
            raise ValueError("Falta el servicio objetivo.")
        target = _resolve_target(tokens[1], service_names)
        messages = supervisor.run_action(command, target, config, state)
        supervisor.save_state(state)
        return messages

    if command == "logs":
        if len(tokens) < 2:
            raise ValueError("Falta el servicio objetivo.")
        target = _resolve_target(tokens[1], service_names)
        line_count = int(tokens[2]) if len(tokens) > 2 and tokens[2].isdigit() else 80
        log_lines = supervisor.read_log_tail(target, line_count)
        if log_lines:
            _clear_screen()
            print(f"LOGS {target} (ultimas {line_count})")
            print("".join(log_lines), end="")
        else:
            _clear_screen()
            print(f"No hay logs para {target}.")
        input("\nEnter para volver al monitor...")
        return [f"Logs consultados para {target}."]

    if command == "follow":
        if len(tokens) < 2:
            raise ValueError("Falta el servicio objetivo.")
        target = _resolve_target(tokens[1], service_names)
        _clear_screen()
        supervisor.follow_logs(target)
        input("\nEnter para volver al monitor...")
        return [f"Follow finalizado para {target}."]

    if command == "watch":
        refresh_seconds = 2.0
        if len(tokens) > 1:
            try:
                refresh_seconds = float(tokens[1])
            except ValueError as exc:
                raise ValueError("watch requiere un numero de segundos valido.") from exc
        _watch_services(config, state, refresh_seconds)
        return ["Watch finalizado."]

    raise ValueError("Comando desconocido.")


def run_monitor() -> int:
    config = supervisor.load_config()
    state = supervisor.load_state()
    last_messages = []
    refresh_seconds = 2.0

    while True:
        action, refresh_seconds = _watch_until_action(
            config=config,
            state=state,
            last_messages=last_messages,
            refresh_seconds=refresh_seconds,
        )

        if action == "quit":
            _stop_all_before_exit(config, state)
            return 0

        try:
            last_messages = _run_command_prompt(config, state, last_messages)
            if last_messages and last_messages[0] == "__QUIT__":
                _stop_all_before_exit(config, state)
                return 0
        except ValueError as exc:
            last_messages = [f"Error: {exc}"]
