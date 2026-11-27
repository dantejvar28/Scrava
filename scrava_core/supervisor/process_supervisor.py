import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from copy import deepcopy
from pathlib import Path

from scrava_core.config import load_config
from scrava_core.runtime import resolve_runtime


RUNTIME = resolve_runtime()


def resolve_paths(runtime=None) -> dict:
    """Return the runtime paths used by the supervisor.

    Configuration lives next to ``scrava.toml`` (``<app_root>/config``); state
    and logs live under the runtime data directory.
    """
    runtime = runtime or RUNTIME
    return {
        "base_dir": runtime.app_root,
        "config_path": runtime.config_path.parent / "process_manager_config.json",
        "state_path": runtime.data_dir / "process_manager_state.json",
        "logs_dir": runtime.data_dir / "logs",
    }


_PATHS = resolve_paths()
BASE_DIR = _PATHS["base_dir"]
CONFIG_PATH = _PATHS["config_path"]
STATE_PATH = _PATHS["state_path"]
LOGS_DIR = _PATHS["logs_dir"]

SERVICE_ALIASES = {
    "streamlit": "Scrava",
    "scheduler": "ScheduleService",
    "db_scheduler": "Scravalink",
    "SchedulerService": "ScheduleService",
    "ScravaLink": "Scravalink",
    "streamlit_main": "Scrava",
    "scheduler_service": "ScheduleService",
    "netsuite_link_updater": "Scravalink",
}


def _service_payload(service) -> dict:
    payload = {
        "enabled": service.enabled,
        "cwd": service.cwd or ".",
        "command": list(service.command),
        "env": dict(service.env),
    }
    if service.health:
        payload["health"] = dict(service.health)
    return payload


def _default_services() -> dict:
    return {
        name: _service_payload(service)
        for name, service in load_config().services.items()
        if service.command
    }


DEFAULT_CONFIG = {
    "services": _default_services()
}


def ensure_dirs() -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def _load_json(path: Path, fallback: dict) -> dict:
    if not path.exists():
        return deepcopy(fallback)

    try:
        with path.open("r", encoding="utf-8") as file_handle:
            content = file_handle.read()

        if not content.strip():
            raise json.JSONDecodeError("Empty JSON file", content, 0)

        payload = json.loads(content)
        if not isinstance(payload, dict):
            raise json.JSONDecodeError("Top-level JSON object must be a dict", content, 0)
        return payload
    except (OSError, json.JSONDecodeError):
        recovered = deepcopy(fallback)
        _save_json(path, recovered)
        return recovered


def _save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file_handle:
        json.dump(payload, file_handle, indent=2, ensure_ascii=True)


def _normalize_service_dict(services: dict) -> tuple:
    if not isinstance(services, dict):
        return {}, False

    normalized = {}
    changed = False
    for original_name, payload in services.items():
        mapped_name = SERVICE_ALIASES.get(original_name, original_name)
        if mapped_name != original_name:
            changed = True

        if mapped_name in normalized:
            changed = True
            continue

        normalized[mapped_name] = payload

    return normalized, changed


def _merge_service_defaults(config: dict) -> bool:
    changed = False
    services = config.setdefault("services", {})
    default_services = DEFAULT_CONFIG.get("services", {})

    for service_name, default_payload in default_services.items():
        service_payload = services.get(service_name)
        if not isinstance(service_payload, dict):
            services[service_name] = default_payload.copy()
            changed = True
            continue

        default_health = default_payload.get("health")
        if isinstance(default_health, dict) and "health" not in service_payload:
            service_payload["health"] = default_health.copy()
            changed = True

    return changed


def load_config() -> dict:
    ensure_dirs()
    if not CONFIG_PATH.exists():
        _save_json(CONFIG_PATH, DEFAULT_CONFIG)

    config = _load_json(CONFIG_PATH, DEFAULT_CONFIG)
    services = config.get("services", {})
    normalized_services, changed = _normalize_service_dict(services)
    if changed:
        config["services"] = normalized_services

    changed_defaults = _merge_service_defaults(config)

    if changed or changed_defaults:
        _save_json(CONFIG_PATH, config)
    return config


def load_state() -> dict:
    ensure_dirs()
    if not STATE_PATH.exists():
        return {"services": {}}

    state = _load_json(STATE_PATH, {"services": {}})
    services = state.get("services", {})
    normalized_services, changed = _normalize_service_dict(services)
    if changed:
        state["services"] = normalized_services
        _save_json(STATE_PATH, state)
    return state


def save_state(state: dict) -> None:
    _save_json(STATE_PATH, state)


def _resolve_service_targets(config: dict, service: str) -> list:
    services = config.get("services", {})
    if service == "all":
        return [name for name, item in services.items() if item.get("enabled", True)]

    if service not in services:
        raise ValueError(f"Servicio desconocido: {service}")

    return [service]


def pid_is_alive(pid: int) -> bool:
    if not pid:
        return False

    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        output = (result.stdout or "").strip().lower()
        if "no tasks are running" in output or "no hay tareas" in output:
            return False
        return output.startswith('"') and f'"{int(pid)}"' in output

    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _stop_pid(pid: int, timeout_seconds: int = 10) -> bool:
    if not pid_is_alive(pid):
        return True

    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return True

    end_time = time.time() + timeout_seconds
    while time.time() < end_time:
        if not pid_is_alive(pid):
            return True
        time.sleep(0.2)

    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return not pid_is_alive(pid)

    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return True
    return not pid_is_alive(pid)


def _build_env(extra_env: dict) -> dict:
    env = os.environ.copy()
    if isinstance(extra_env, dict):
        env.update({str(k): str(v) for k, v in extra_env.items()})
    return env


def _resolve_command_tokens(raw_command: list) -> list:
    if not raw_command:
        raise ValueError("command no puede estar vacio")

    # In Windows, streamlit.exe can delegate and exit quickly.
    # Running as python -m streamlit keeps a stable process PID.
    first = str(raw_command[0]).strip().lower()
    if first == "streamlit":
        streamlit_args = [str(token) for token in raw_command[1:]]
        has_address = "--server.address" in streamlit_args
        if not has_address:
            # Default to all interfaces so the app is reachable via VPN/LAN.
            bind_address = str(os.getenv("STREAMLIT_SERVER_ADDRESS", "0.0.0.0")).strip() or "0.0.0.0"
            streamlit_args.extend(["--server.address", bind_address])
        return [sys.executable, "-m", "streamlit", *streamlit_args]

    resolved = []
    python_aliases = {"python", "python3", "py"}
    first_token = str(raw_command[0]).strip().lower()
    for index, token in enumerate(raw_command):
        token_text = str(token)
        if index == 0 and first_token in python_aliases:
            resolved.append(sys.executable)
            continue
        resolved.append(token_text)

    # When stdout is redirected to files, Python defaults to full buffering.
    # Add -u so service logs receive prints immediately.
    if first_token in python_aliases and "-u" not in resolved[1:]:
        resolved.insert(1, "-u")
    return resolved


def _service_health_label(service_cfg: dict, running: bool) -> str:
    if not running:
        return "DOWN"

    health_cfg = service_cfg.get("health", {}) if isinstance(service_cfg, dict) else {}
    if not isinstance(health_cfg, dict) or not health_cfg:
        return "PROCESS OK"

    health_type = str(health_cfg.get("type", "")).strip().lower()
    if health_type != "http":
        return "PROCESS OK"

    url = str(health_cfg.get("url", "")).strip()
    if not url:
        return "PROCESS OK"

    timeout = health_cfg.get("timeout", 1.5)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = 1.5

    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            code = getattr(response, "status", None) or response.getcode()
        if int(code) < 400:
            return f"HTTP {code}"
        return f"HTTP FAIL {code}"
    except (urllib.error.URLError, TimeoutError, ValueError):
        return "HTTP FAIL"


def list_service_status(config: dict, state: dict, persist_fix: bool = True) -> list:
    rows = []
    state_services = state.setdefault("services", {})

    for service_name, service_cfg in config.get("services", {}).items():
        row_state = state_services.setdefault(service_name, {})
        pid = row_state.get("pid")
        running = pid_is_alive(pid) if pid else False

        if pid and not running and persist_fix:
            row_state["pid"] = None
            row_state["stopped_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

        rows.append(
            {
                "service": service_name,
                "enabled": bool(service_cfg.get("enabled", True)),
                "status": "RUNNING" if running else "STOPPED",
                "health": _service_health_label(service_cfg, running),
                "pid": pid if running else None,
                "started_at": row_state.get("started_at", "-"),
            }
        )

    return rows


def start_service(config: dict, state: dict, service_name: str) -> str:
    service_cfg = config["services"][service_name]
    state_services = state.setdefault("services", {})
    current_state = state_services.get(service_name, {})
    current_pid = current_state.get("pid")

    if pid_is_alive(current_pid):
        return f"[{service_name}] ya esta corriendo (pid={current_pid})"

    command = _resolve_command_tokens(service_cfg.get("command", []))
    cwd = (BASE_DIR / service_cfg.get("cwd", ".")).resolve()
    log_path = LOGS_DIR / f"{service_name}.log"
    env = _build_env(service_cfg.get("env", {}))

    with log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(f"\n=== START {service_name} @ {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        creation_flags = 0
        popen_kwargs = {}
        if os.name == "nt":
            new_process_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            creation_flags = new_process_group | no_window
        else:
            popen_kwargs["start_new_session"] = True

        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=creation_flags,
            close_fds=True,
            **popen_kwargs,
        )

    state_services[service_name] = {
        "pid": process.pid,
        "log": str(log_path.relative_to(BASE_DIR)),
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "command": command,
    }
    return f"[{service_name}] iniciado pid={process.pid}"


def stop_service(state: dict, service_name: str) -> str:
    state_services = state.setdefault("services", {})
    current_state = state_services.get(service_name, {})
    pid = current_state.get("pid")

    if not pid:
        return f"[{service_name}] no tiene PID registrado"

    stopped = _stop_pid(int(pid))
    if stopped:
        message = f"[{service_name}] detenido (pid={pid})"
    else:
        message = f"[{service_name}] no se pudo detener (pid={pid})"

    current_state["pid"] = None
    current_state["stopped_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state_services[service_name] = current_state
    return message


def restart_service(config: dict, state: dict, service_name: str) -> list:
    return [stop_service(state, service_name), start_service(config, state, service_name)]


def run_action(action: str, target: str, config: dict, state: dict) -> list:
    targets = _resolve_service_targets(config, target)
    messages = []

    if action == "start":
        for name in targets:
            messages.append(start_service(config, state, name))
        return messages

    if action == "stop":
        for name in targets:
            messages.append(stop_service(state, name))
        return messages

    if action == "restart":
        for name in targets:
            messages.extend(restart_service(config, state, name))
        return messages

    raise ValueError(f"Accion no soportada: {action}")


def get_log_path(service_name: str) -> Path:
    return LOGS_DIR / f"{service_name}.log"


MAX_LOG_TAIL_BYTES = 2 * 1024 * 1024
MAX_LOG_LINE_CHARS = 4000


def _truncate_log_line(line: str) -> str:
    if len(line) <= MAX_LOG_LINE_CHARS:
        return line
    return line[:MAX_LOG_LINE_CHARS] + "...\n"


def read_log_tail(service_name: str, lines: int = 80) -> list:
    log_path = get_log_path(service_name)
    if not log_path.exists():
        return []

    line_count = max(lines, 1)
    block_size = 8192
    bytes_read = 0
    with log_path.open("rb") as file_handle:
        file_handle.seek(0, os.SEEK_END)
        position = file_handle.tell()
        data = b""
        while (
            position > 0
            and data.count(b"\n") <= line_count
            and bytes_read < MAX_LOG_TAIL_BYTES
        ):
            step = min(block_size, position, MAX_LOG_TAIL_BYTES - bytes_read)
            position -= step
            bytes_read += step
            file_handle.seek(position)
            data = file_handle.read(step) + data

    text = data.decode("utf-8", errors="replace")
    tail = text.splitlines(keepends=True)[-line_count:]
    return [_truncate_log_line(line) for line in tail]


def follow_logs(service_name: str) -> None:
    log_path = get_log_path(service_name)
    if not log_path.exists():
        print(f"No existe log para {service_name}: {log_path}")
        return

    print(f"-- follow activo para {service_name}. Ctrl+C para salir --")
    with log_path.open("r", encoding="utf-8", errors="replace") as file_handle:
        file_handle.seek(0, os.SEEK_END)
        try:
            while True:
                line = file_handle.readline()
                if not line:
                    time.sleep(0.3)
                    continue
                print(line, end="")
        except KeyboardInterrupt:
            print("\nFollow detenido.")
