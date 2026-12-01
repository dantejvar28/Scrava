"""Background scheduler service for Scrava operations.

Run it with::

    python -m scrava_core.scheduler.service

The service keeps APScheduler alive, reloads jobs from the local SQLite
database every 30 seconds and launches each operation in its own process.

Operations are discovered with :func:`discover_operation_specs`, which parses
the source with :mod:`ast` instead of importing it. Importing an operation can
connect to SQL Server, start Selenium or trigger a scrape, so it must never
happen inside the scheduler process.

The database lives in the runtime data directory (``<app_root>/Data`` by
default). On first start, a legacy ``SchedulingOperations/scheduler.db`` is
copied there so existing jobs survive the migration.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Mapping

from apscheduler.schedulers.background import BackgroundScheduler

from scrava_core.config import load_config
from scrava_core.profile import ProfileError, load_profile
from scrava_core.registry.operations import (
    OperationRegistryError,
    OperationSpec,
    discover_operation_specs,
)
from scrava_core.runtime import resolve_runtime

__all__ = [
    "DB_PATH",
    "LEGACY_DB_RELATIVE_PATH",
    "build_command",
    "clear_job_signature_cache",
    "get_automation_count",
    "init_db",
    "legacy_scheduler_db_path",
    "load_jobs_from_db",
    "load_operation_specs",
    "operations_package_names",
    "resolve_operation",
    "run_script",
    "save_log",
    "scheduler_db_path",
    "start_auto_reloader",
    "start_scheduler",
    "update_job",
]

DB_FILENAME = "scheduler.db"
LEGACY_DB_RELATIVE_PATH = Path("SchedulingOperations") / DB_FILENAME

# Kept as a module-level value for callers that imported it from the legacy
# service. New code should call :func:`scheduler_db_path` instead.
DB_PATH = str(resolve_runtime().data_dir / DB_FILENAME)


# ---------------------------------------------------------------------------
# Paths and operation registry
# ---------------------------------------------------------------------------


def scheduler_db_path() -> Path:
    """Return the scheduler database path inside the runtime data directory."""
    return resolve_runtime().data_dir / DB_FILENAME


def legacy_scheduler_db_path() -> Path:
    """Return the pre-migration database path inside ``SchedulingOperations``."""
    return resolve_runtime().app_root / LEGACY_DB_RELATIVE_PATH


def operations_package_names() -> tuple[str, ...]:
    """Return the packages scanned for schedulable operations.

    They come from the deployment profile, which is the single source of
    operations now that the legacy ``Operations/`` folder was deleted
    (Fase 2.5/3). The profile is loaded lazily so importing this module never
    reads configuration or imports a profile package.
    """
    return tuple(load_profile(load_config()).operation_packages)


def load_operation_specs() -> dict[str, OperationSpec]:
    """Discover operation specs without importing the operation modules."""
    try:
        return discover_operation_specs(operations_package_names())
    except (OperationRegistryError, ProfileError) as exc:
        print(f"Error descubriendo operaciones: {exc}")
        return {}


# ---------------------------------------------------------------------------
# DB INIT
# ---------------------------------------------------------------------------


def ensure_scheduler_db(db_path: str | Path | None = None) -> Path:
    """Create the data directory and migrate the legacy database if needed.

    Migration only applies to the default (runtime) database. When an explicit
    path is given, it is treated as an independent database.
    """
    if db_path is not None:
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    path = scheduler_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    if not path.exists():
        legacy = legacy_scheduler_db_path()
        if legacy.exists() and legacy != path:
            shutil.copy2(legacy, path)
            print(f"scheduler.db migrado: {legacy} -> {path}")

    return path


def init_db(db_path: str | Path | None = None) -> Path:
    path = ensure_scheduler_db(db_path)
    conn = sqlite3.connect(path)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            script TEXT NOT NULL,
            cron TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT,
            timestamp TEXT,
            output TEXT,
            error TEXT
        )
    """)

    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# SAVE LOG
# ---------------------------------------------------------------------------


def save_log(
    job_id: str,
    output: str,
    error: str,
    db_path: str | Path | None = None,
) -> None:
    path = Path(db_path) if db_path is not None else scheduler_db_path()
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO logs (job_id, timestamp, output, error)
        VALUES (?, ?, ?, ?)
        """,
        (job_id, datetime.now().isoformat(), output, error),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# OPERATION RESOLUTION AND EXECUTION
# ---------------------------------------------------------------------------


def resolve_operation(
    script: str,
    registry: Mapping[str, OperationSpec],
) -> OperationSpec | None:
    """Resolve a stored job script (id, module or legacy ``.py``) to a spec.

    Legacy jobs store file names (``BenchCompleto.py``), module names
    (``Operations.BenchCompleto``) or bare stems (``BenchCompleto``). Matching
    is case and separator insensitive so every historical value still resolves
    to the migrated module (``bench_completo``).
    """
    if not script:
        return None

    spec = registry.get(script)
    if spec is not None:
        return spec

    for candidate in registry.values():
        if candidate.module_name == script:
            return candidate

    key = _normalize_script_key(script)
    if not key:
        return None

    for candidate in registry.values():
        names = (
            candidate.id,
            candidate.module_name,
            candidate.module_name.rsplit(".", 1)[-1],
        )
        if any(_normalize_script_key(name) == key for name in names):
            return candidate

    return None


def _normalize_script_key(value: str) -> str:
    """Normalize an operation id, module or file name for legacy lookup."""
    text = value.strip()
    if text.casefold().endswith(".py"):
        text = text[:-3]
    if text.casefold().startswith("operations."):
        text = text.split(".", 1)[1]
    return "".join(char for char in text.casefold() if char.isalnum())


def build_command(
    script: str,
    registry: Mapping[str, OperationSpec] | None = None,
    app_root: str | Path | None = None,
) -> tuple[list[str] | None, str | None]:
    """Build the command for a stored job.

    Returns ``(argv, error)``. ``argv`` is ``None`` when the job cannot be
    executed; ``error`` then explains why.
    """
    specs = registry if registry is not None else load_operation_specs()

    spec = resolve_operation(script, specs)
    if spec is not None:
        return [sys.executable, "-u", "-m", spec.module_name], None

    return None, (
        f"Operación desconocida: '{script}'. No está registrada en el "
        "registro de operaciones."
    )


def run_script(job_id: str, script_file: str) -> subprocess.Popen | None:
    argv, error = build_command(script_file)

    if argv is None:
        print(f"[{datetime.now()}] Error en job {job_id}: {error}")
        save_log(job_id, "", error)
        return None

    print(
        f"[{datetime.now()}] Ejecutando: {' '.join(argv)} "
        f"(Job ID: {job_id})"
    )

    try:
        process = subprocess.Popen(
            argv,
            cwd=str(resolve_runtime().app_root),
            close_fds=True,
        )
    except Exception as exc:
        save_log(job_id, "", f"Error al iniciar el script: {exc}")
        return None

    save_log(job_id, f"Proceso {process.pid} iniciado", "")
    return process


# ---------------------------------------------------------------------------
# TRIGGER RESOLUTION
# ---------------------------------------------------------------------------


def _resolve_trigger(cron_args):
    """
    Returns (trigger, trigger_args) for a stored cron configuration.

    A minute expression like '*/N' is only valid for N <= 59 because the
    minute field ranges from 0 to 59. For larger intervals:
      - exact multiples of 60 become hour-based cron expressions;
      - other intervals (e.g. 90 minutes) use an interval trigger.
    """
    minute = cron_args.get("minute")

    if not (isinstance(minute, str) and minute.startswith("*/")):
        return "cron", cron_args

    try:
        step = int(minute[2:])
    except ValueError:
        return "cron", cron_args

    if step <= 59:
        return "cron", cron_args

    if step % 60 == 0:
        hours = step // 60

        if hours <= 24:
            normalized = {
                key: value
                for key, value in cron_args.items()
                if key not in ("minute", "hour")
            }
            normalized["minute"] = 0

            if hours == 1:
                # Every hour at minute 0; hour defaults to '*' in CronTrigger
                pass
            elif hours < 24:
                normalized["hour"] = f"*/{hours}"
            else:
                # Every 24 hours: run once a day at 00:00
                normalized["hour"] = 0

            return "cron", normalized

    # Cron cannot express this interval exactly; use a fixed interval instead.
    return "interval", {"minutes": step}


# ---------------------------------------------------------------------------
# LOAD JOBS FROM DB
# ---------------------------------------------------------------------------


def update_job(job_id: str, cron: Mapping, db_path: str | Path | None = None) -> bool:
    """Replace the stored cron of a job. Returns False if the job does not exist.

    The running scheduler picks the change up on its next reload, because
    :func:`load_jobs_from_db` compares the stored script and cron with the
    signature it registered last time.
    """
    path = Path(db_path) if db_path is not None else scheduler_db_path()
    conn = sqlite3.connect(path)
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE jobs SET cron = ? WHERE id = ?",
            (json.dumps(dict(cron)), job_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# (script, cron_json) registered in the scheduler for each job id. Used by
# load_jobs_from_db to re-register jobs whose definition changed in the DB.
_JOB_SIGNATURES: dict[str, tuple[str, str]] = {}


def clear_job_signature_cache() -> None:
    """Forget the registered job signatures (used by tests and restarts)."""
    _JOB_SIGNATURES.clear()


def load_jobs_from_db(scheduler, db_path: str | Path | None = None):
    path = Path(db_path) if db_path is not None else scheduler_db_path()
    conn = sqlite3.connect(path)
    try:
        cur = conn.cursor()

        # Obtener jobs actuales del scheduler
        existing_job_ids = {job.id for job in scheduler.get_jobs()}

        # Obtener jobs de la BD
        db_jobs = cur.execute("SELECT id, script, cron FROM jobs").fetchall()
    finally:
        conn.close()

    db_job_ids = set()

    for job_id, script, cron_json in db_jobs:
        db_job_ids.add(job_id)
        signature = (script, cron_json)

        # Sin cambios y ya registrado: no tocar el job
        if job_id in existing_job_ids and _JOB_SIGNATURES.get(job_id) == signature:
            continue

        # Nuevo, o cambió script/cron en la BD: (re)registrar
        try:
            cron_args = json.loads(cron_json)
            trigger, trigger_args = _resolve_trigger(cron_args)
            scheduler.add_job(
                run_script,
                trigger,
                id=job_id,
                args=[job_id, script],
                replace_existing=True,
                max_instances=5,
                coalesce=False,
                misfire_grace_time=300,
                **trigger_args
            )
            _JOB_SIGNATURES[job_id] = signature
            action = "actualizado" if job_id in existing_job_ids else "cargado"
            print(f"Job {action}: {job_id} -> {script}")
        except Exception as e:
            print(f"Error cargando job {job_id}: {e}")

    # Eliminar jobs que ya no están en la BD
    for job_id in existing_job_ids:
        if job_id not in db_job_ids:
            scheduler.remove_job(job_id)
            _JOB_SIGNATURES.pop(job_id, None)
            print(f"Job eliminado: {job_id}")

    for job_id in list(_JOB_SIGNATURES):
        if job_id not in db_job_ids:
            _JOB_SIGNATURES.pop(job_id, None)


# ---------------------------------------------------------------------------
# AUTO-RELOADER (cada 30 segundos)
# ---------------------------------------------------------------------------


def start_auto_reloader(scheduler, interval=30):
    def reloader():
        while True:
            try:
                load_jobs_from_db(scheduler)
            except Exception as e:
                print(f"Error en auto-reloader: {e}")
            time.sleep(interval)

    t = threading.Thread(target=reloader, daemon=True)
    t.start()
    return t


# ---------------------------------------------------------------------------
# START SCHEDULER
# ---------------------------------------------------------------------------


def start_scheduler():
    init_db()

    scheduler = BackgroundScheduler()
    scheduler.start()

    # Cargar jobs existentes
    load_jobs_from_db(scheduler)

    # Activar recarga automática
    start_auto_reloader(scheduler, interval=30)

    print("Scheduler iniciado con recarga dinámica.")
    print(f"Jobs iniciales: {len(scheduler.get_jobs())}")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        scheduler.shutdown()
        print("Scheduler detenido.")


def get_automation_count(db_path: str | Path | None = None) -> int:
    path = Path(db_path) if db_path is not None else scheduler_db_path()
    if not path.exists():
        return 0

    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM jobs")
    result = cur.fetchone()[0]
    conn.close()
    return result


def main() -> None:
    start_scheduler()


if __name__ == "__main__":
    main()
