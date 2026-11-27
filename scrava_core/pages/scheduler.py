import streamlit as st
from streamlit_calendar import calendar as st_calendar
import sqlite3
import shutil
import uuid
import json
from datetime import datetime, timedelta
import calendar as pycal
from dateutil.relativedelta import relativedelta

from scrava_core.config import load_config
from scrava_core.profile import ProfileError, load_profile
from scrava_core.registry.operations import (
    OperationRegistryError,
    discover_operation_specs,
)
from scrava_core.runtime import resolve_runtime

PAGE_CONFIG={
    "id": "core.scheduler",
    "title": "Programador de Tareas",
    "visible": 1,
    "MinRolAccess": 100,
    "priority": 3
}

# -------------------------
# RUTAS
# -------------------------
BASE_DIR = resolve_runtime().app_root
DB_PATH = resolve_runtime().data_dir / "scheduler.db"
LEGACY_DB_PATH = BASE_DIR / "SchedulingOperations" / "scheduler.db"

DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# Migrar la base vieja la primera vez, para no perder las tareas existentes.
if not DB_PATH.exists() and LEGACY_DB_PATH.exists():
    shutil.copy2(LEGACY_DB_PATH, DB_PATH)

# -------------------------
# OPERACIONES
# -------------------------
def operation_packages():
    """Return the operation packages declared by the deployment profile."""
    return load_profile(load_config()).operation_packages


def load_operation_registry():
    """Return (specs_by_id, error) without importing the operation modules."""
    try:
        return discover_operation_specs(operation_packages()), None
    except (OperationRegistryError, ProfileError) as exc:
        return {}, str(exc)


def resolve_spec(script, specs):
    """Resolve a stored job value (id, module or legacy .py) to a spec."""
    if not script:
        return None

    spec = specs.get(script)
    if spec is not None:
        return spec

    for candidate in specs.values():
        if candidate.module_name == script:
            return candidate

    key = _normalize_script_key(script)

    for candidate in specs.values():
        names = (
            candidate.id,
            candidate.module_name,
            candidate.module_name.rsplit(".", 1)[-1],
        )
        if any(_normalize_script_key(name) == key for name in names):
            return candidate

    return None


def _normalize_script_key(value):
    text = str(value).strip()
    if text.casefold().endswith(".py"):
        text = text[:-3]
    if text.casefold().startswith("operations."):
        text = text.split(".", 1)[1]
    return "".join(char for char in text.casefold() if char.isalnum())


def display_name(script, specs):
    spec = resolve_spec(script, specs)
    if spec is not None:
        return spec.name
    return script

# -------------------------
# DB
# -------------------------
def ensure_db():
    conn = sqlite3.connect(DB_PATH)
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

ensure_db()

def add_job(script, cron_dict):
    job_id = str(uuid.uuid4())
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO jobs (id, script, cron) VALUES (?, ?, ?)",
        (job_id, script, json.dumps(cron_dict))
    )
    conn.commit()
    conn.close()
    return job_id

def remove_job(job_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    conn.commit()
    conn.close()

def list_jobs():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, script, cron FROM jobs")
    rows = cur.fetchall()
    conn.close()
    return rows

# -------------------------
# EVENTOS
# -------------------------
def get_events_for_range(first_date: datetime, last_date: datetime, specs=None):
    specs = specs or {}
    rows = list_jobs()
    events = []

    for job_id, script, cron_json in rows:
        cron = json.loads(cron_json)
        label = display_name(script, specs)

        # ---------------------------------
        # 0) CADA N MINUTOS U HORAS (PRIMERO)
        # ---------------------------------
        minute_cfg = cron.get("minute")
        hour_cfg = cron.get("hour")
        interval_label = None

        if isinstance(minute_cfg, str) and minute_cfg.startswith("*/"):
            interval_label = f"cada {int(minute_cfg.replace('*/', ''))} min"
        elif (
            minute_cfg in (0, "0")
            and isinstance(hour_cfg, str)
            and hour_cfg.startswith("*")
        ):
            step_hours = 1 if hour_cfg == "*" else int(hour_cfg.replace("*/", ""))
            interval_label = f"cada {step_hours} h"

        if interval_label:
            d = first_date.replace(hour=0, minute=0, second=0, microsecond=0)

            while d <= last_date:
                events.append({
                    "id": f"{job_id}_{d.date().isoformat()}",
                    "title": f"{label} ({interval_label})",
                    "start": d.isoformat(),
                    "allDay": True,
                    "extendedProps": {
                        "job_id": job_id,
                        "type": "minute_recurrent"
                    }
                })
                d += timedelta(days=1)

            continue

        # A partir de acá es cron "normal"
        hour = int(cron.get("hour", 0))
        minute = int(cron.get("minute", 0))

        # 1) UNA VEZ
        if "year" in cron and "month" in cron and "day" in cron:
            try:
                dt = datetime(
                    int(cron["year"]),
                    int(cron["month"]),
                    int(cron["day"]),
                    hour,
                    minute
                )
            except:
                continue

            if first_date <= dt <= last_date:
                events.append({
                    "id": f"{job_id}_{dt.isoformat()}",
                    "title": label,
                    "start": dt.isoformat(),
                    "extendedProps": {"job_id": job_id}
                })
            continue

        # 2) DÍA DEL MES
        if "day" in cron and "day_of_week" not in cron:
            day_of_month = int(cron["day"])
            cur = first_date.replace(day=1)

            while cur <= last_date:
                _, last_day = pycal.monthrange(cur.year, cur.month)
                if 1 <= day_of_month <= last_day:
                    dt = datetime(cur.year, cur.month, day_of_month, hour, minute)
                    if first_date <= dt <= last_date:
                        events.append({
                            "id": f"{job_id}_{dt.isoformat()}",
                            "title": label,
                            "start": dt.isoformat(),
                            "extendedProps": {"job_id": job_id}
                        })
                cur = (cur + timedelta(days=32)).replace(day=1)
            continue

        # 3) DÍAS DE SEMANA
        if "day_of_week" in cron:
            dow = cron["day_of_week"]

            if dow == "mon-fri":
                target_set = {"mon", "tue", "wed", "thu", "fri"}
            else:
                target_set = {p.strip() for p in dow.split(",")}

            map_weekday = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
            d = first_date

            while d <= last_date:
                if map_weekday[d.weekday()] in target_set:
                    dt = datetime(d.year, d.month, d.day, hour, minute)
                    events.append({
                        "id": f"{job_id}_{dt.isoformat()}",
                        "title": label,
                        "start": dt.isoformat(),
                        "extendedProps": {"job_id": job_id}
                    })
                d += timedelta(days=1)
            continue

        # 4) TODOS LOS DÍAS
        d = first_date
        while d <= last_date:
            dt = datetime(d.year, d.month, d.day, hour, minute)
            events.append({
                "id": f"{job_id}_{dt.isoformat()}",
                "title": label,
                "start": dt.isoformat(),
                "extendedProps": {"job_id": job_id}
            })
            d += timedelta(days=1)

    return events


# -------------------------
# UI
# -------------------------
def Show():
    st.title("📅 Programador de Operaciones")

    # operaciones
    specs, registry_error = load_operation_registry()
    if registry_error:
        st.warning(
            "No se pudieron descubrir las operaciones: "
            f"{registry_error}"
        )

    options = sorted(
        specs,
        key=lambda operation_id: (specs[operation_id].name.lower(), operation_id),
    )

    if not options:
        st.info("No hay operaciones disponibles para programar.")
        return

    selected = st.selectbox(
        "Elegí un script para programar",
        options,
        format_func=lambda operation_id: specs[operation_id].name,
    )
    selected_script = specs[selected].id

    col_freq, col_date, col_time = st.columns(3)

    with col_freq:
        frecuencia = st.selectbox(
            "Frecuencia",
            ["Una vez", "Todos los días", "Lunes a viernes",
             "Día específico del mes", "Días de la semana",
             "Cada N minutos/horas"]
        )

    with col_date:
        if frecuencia == "Una vez":
            fecha = st.date_input("Fecha")
        elif frecuencia == "Día específico del mes":
            dia_mes = st.number_input("Día del mes", 1, 28, 1)
        elif frecuencia == "Días de la semana":
            dias_semana = st.multiselect(
                "Días",
                ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                default=["mon"]
            )
        elif frecuencia == "Cada N minutos/horas":
            unidad = st.selectbox(
                "Unidad",
                ["Minutos", "Horas"],
                key="scheduler_interval_unit"
            )

            if unidad == "Minutos":
                cada_n = st.number_input(
                    "Cada cuántos minutos",
                    min_value=1,
                    max_value=59,
                    value=5,
                    step=1,
                    key="scheduler_interval_minutes"
                )
            else:
                cada_n = st.number_input(
                    "Cada cuántas horas",
                    min_value=1,
                    max_value=23,
                    value=1,
                    step=1,
                    key="scheduler_interval_hours"
                )
        else:
            st.write("—")

    if "hora_default" not in st.session_state:
        st.session_state.hora_default = datetime.now().replace(minute=0, second=0).time()

    with col_time:
        hora = st.time_input("Hora", value=st.session_state.hora_default)

    cron = {}

    if frecuencia != "Cada N minutos/horas":
        cron["hour"] = hora.hour
        cron["minute"] = hora.minute

    if frecuencia == "Una vez":
        cron.update({"year": fecha.year, "month": fecha.month, "day": fecha.day})
    elif frecuencia == "Lunes a viernes":
        cron["day_of_week"] = "mon-fri"
    elif frecuencia == "Día específico del mes":
        cron["day"] = int(dia_mes)
    elif frecuencia == "Días de la semana":
        cron["day_of_week"] = ",".join(dias_semana)
    elif frecuencia == "Cada N minutos/horas":
        interval = int(cada_n)

        if unidad == "Minutos":
            # Exact minute steps: 00, N, 2N, ...
            cron["minute"] = f"*/{interval}"
        else:
            # Exact hours: always at minute 00
            cron["minute"] = 0
            cron["hour"] = "*" if interval == 1 else f"*/{interval}"

    st.write("---")

    if st.button("📌 Programar tarea"):
        add_job(selected_script, cron)
        st.success("Tarea programada ✔️")
        st.rerun()

    st.write("### 🗓 Tareas programadas")

    # Estado inicial
    if "calendar_start" not in st.session_state:
        today = datetime.now()
        _, last = pycal.monthrange(today.year, today.month)
        st.session_state.calendar_start = datetime(today.year, today.month, 1)
        st.session_state.calendar_end = datetime(today.year, today.month, last)

    now = datetime.now()
    visible_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    # Fecha dentro de 6 meses
    six_months_later = visible_start + relativedelta(months=6)

    # Último día del mes 6 meses después
    last_day = pycal.monthrange(six_months_later.year, six_months_later.month)[1]
    visible_end = six_months_later.replace(day=last_day, hour=23, minute=59, second=59)
    events = get_events_for_range(visible_start, visible_end, specs)

    returned_data = st_calendar(
        events=events,
        options={
            "initialView": "dayGridMonth",
            "editable": False,
            "selectable": False,
            "headerToolbar": {
                "left": "prev,next today",
                "center": "title",
                "right": "dayGridMonth"
            },
            "customCallbacks": {
                "viewDidMount": True,
                "viewDidUpdate": True,
                "eventClick": True
            }
        }
    )

    # -------------------------
    # FIX: Detectar cambio de mes
    # -------------------------
    if returned_data and isinstance(returned_data, dict):

        view_info = None

        if "viewDidMount" in returned_data:
            view_info = returned_data["viewDidMount"]["view"]

        if "viewDidUpdate" in returned_data:
            view_info = returned_data["viewDidUpdate"]["view"]

        if view_info:
            try:
                new_start = datetime.fromisoformat(view_info["currentStart"])
                new_end = datetime.fromisoformat(view_info["currentEnd"]) - timedelta(days=1)

                if new_start != visible_start or new_end != visible_end:
                    st.session_state.calendar_start = new_start
                    st.session_state.calendar_end = new_end
                    st.rerun()
            except:
                pass
    if returned_data and "eventClick" in returned_data:

        ev = returned_data["eventClick"]["event"]

        job_id = ev["extendedProps"]["job_id"]
        title = ev["title"]
        start = ev["start"]

        st.warning(f"🗑 ¿Eliminar la tarea?\n\n**{title}**\nFecha: {start}")

        if st.button("Eliminar tarea definitivamente"):
            remove_job(job_id)
            st.success("Tarea eliminada ✔️")
            st.rerun()
    
