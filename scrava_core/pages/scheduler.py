import streamlit as st
import sqlite3
import shutil
import uuid
import json
from dataclasses import dataclass
from datetime import date, datetime

from scrava_core.config import load_config
from scrava_core.profile import ProfileError, load_profile
from scrava_core.registry.operations import (
    OperationRegistryError,
    discover_operation_specs,
)
from scrava_core.runtime import resolve_runtime
from scrava_core.scheduler.calendar_events import (
    MoveNotAllowed,
    apply_move,
    build_events,
    classify_kind,
    describe_move,
    is_series,
)
from scrava_core.scheduler.service import update_job
from scrava_core.ui.widgets import ScravaCalendar
from scrava_core.ui.widgets.ScravaCalendar import CalendarResult, default_range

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

CALENDAR_KEY = "scheduler_calendar"
RANGE_KEY = "scheduler_calendar_range"
PENDING_MOVE_KEY = "scheduler_pending_move"
LAST_CHANGE_KEY = "scheduler_last_change"
FLASH_KEY = "scheduler_flash"
REVERT_KEY = "scheduler_revert_token"
FORM_OPEN_KEY = "scheduler_form_open"
PREFILL_KEY = "scheduler_form_prefill"
FORM_FREQ_KEY = "scheduler_form_frequency"
FORM_DATE_KEY = "scheduler_form_date"
FORM_TIME_KEY = "scheduler_form_time"

FREQ_ONCE = "Una vez"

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
def ensure_storage():
    """Create the scheduler DB folder, migrate the legacy DB and create tables.

    Runs on every page render (idempotent) instead of at import time, so
    importing this module has no filesystem side effects.
    """
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    # Migrar la base vieja la primera vez, para no perder las tareas existentes.
    if not DB_PATH.exists() and LEGACY_DB_PATH.exists():
        shutil.copy2(LEGACY_DB_PATH, DB_PATH)

    ensure_db()


def ensure_db(db_path=None):
    conn = sqlite3.connect(db_path or DB_PATH)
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


def add_job(script, cron_dict, db_path=None):
    job_id = str(uuid.uuid4())
    conn = sqlite3.connect(db_path or DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO jobs (id, script, cron) VALUES (?, ?, ?)",
        (job_id, script, json.dumps(cron_dict))
    )
    conn.commit()
    conn.close()
    return job_id


def remove_job(job_id, db_path=None):
    conn = sqlite3.connect(db_path or DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    conn.commit()
    conn.close()


def list_jobs(db_path=None):
    conn = sqlite3.connect(db_path or DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, script, cron FROM jobs")
    rows = cur.fetchall()
    conn.close()
    return rows


def get_job(job_id, db_path=None):
    """Return the (id, script, cron_json) row of a job, or None if it is gone."""
    conn = sqlite3.connect(db_path or DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, script, cron FROM jobs WHERE id = ?", (job_id,))
        return cur.fetchone()
    finally:
        conn.close()


def cron_from_row(row):
    """Parse the cron dict of a (id, script, cron_json) row."""
    return json.loads(row[2])

# -------------------------
# EVENTOS Y MOVIMIENTOS (puros, probables sin Streamlit)
# -------------------------
def build_page_events(jobs, start, end, specs=None):
    """Expand job rows into calendar events for ``[start, end]``."""
    specs = specs or {}
    return build_events(
        jobs,
        start,
        end,
        label_for=lambda script: display_name(script, specs),
    )


@dataclass(frozen=True)
class MovePlan:
    """A validated move: what to save, and what the user will be asked."""

    job_id: str
    label: str
    kind: str
    before_json: str
    after_json: str
    needs_confirm: bool
    description: str


def plan_move(moved, db_path=None, *, now=None):
    """Validate a calendar move against the stored job. Saves nothing.

    Raises MoveNotAllowed if the job is gone, its schedule changed since the
    calendar was drawn, or the move is not valid for the schedule kind.
    """
    row = get_job(moved.series_id, db_path)
    if row is None:
        raise MoveNotAllowed("La tarea ya no existe.")

    before = cron_from_row(row)
    current_kind = classify_kind(before)
    if current_kind != moved.kind:
        raise MoveNotAllowed("La programación cambió. Recargá el calendario e intentá de nuevo.")

    after = apply_move(before, moved.kind, moved.old_start, moved.new_start, now=now)
    label = str(moved.extended_props.get("group") or row[1])

    return MovePlan(
        job_id=row[0],
        label=label,
        kind=moved.kind,
        before_json=row[2],
        after_json=json.dumps(after),
        needs_confirm=is_series(moved.kind),
        description=describe_move(moved.kind, before, after, label),
    )


def apply_plan(plan, db_path=None):
    """Save a planned move. Raises MoveNotAllowed if the job no longer exists."""
    if not update_job(plan.job_id, json.loads(plan.after_json), db_path or DB_PATH):
        raise MoveNotAllowed("La tarea ya no existe.")


def restore_cron(job_id, cron_json, db_path=None):
    """Put back the cron a job had before a move (undo)."""
    if not update_job(job_id, json.loads(cron_json), db_path or DB_PATH):
        raise MoveNotAllowed("La tarea ya no existe.")


def handle_move(moved, db_path=None, *, now=None):
    """Plan a move and save it when no confirmation is needed.

    Returns the plan. Single occurrences (``once``) are saved immediately; a
    series is returned with ``needs_confirm=True`` and is not saved.
    """
    plan = plan_move(moved, db_path, now=now)
    if not plan.needs_confirm:
        apply_plan(plan, db_path)
    return plan


def form_prefill(when):
    """Widget values of "Programar tarea" for a slot clicked in the calendar.

    Keys are the session_state keys of the form widgets. The frequency is
    "Una vez" because a calendar slot is a single occurrence.
    """
    return {
        FORM_FREQ_KEY: FREQ_ONCE,
        FORM_DATE_KEY: when.date(),
        FORM_TIME_KEY: when.time().replace(second=0, microsecond=0),
    }

# -------------------------
# UI HELPERS
# -------------------------
def _flash(message, level="toast"):
    st.session_state[FLASH_KEY] = (level, message)


def _show_flash():
    flash = st.session_state.pop(FLASH_KEY, None)
    if not flash:
        return
    level, message = flash
    if level == "error":
        st.error(message)
    else:
        st.toast(message)


def _bump_revert():
    """Pide al componente que devuelva el evento a su lugar en el proximo run.

    El componente conserva la posicion arrastrada hasta que cambie el token.
    """
    session = st.session_state
    session[REVERT_KEY] = session.get(REVERT_KEY, 0) + 1


def _reject_move(message):
    """Un movimiento no se aplico: revierte en el cliente, avisa y redibuja."""
    _bump_revert()
    _flash(message, level="error")
    st.rerun()


def _current_range():
    stored = st.session_state.get(RANGE_KEY)
    if stored:
        return stored
    return default_range("month", date.today())


def _range_changed(result: CalendarResult, built: tuple) -> bool:
    """True si el rango visible no es el que se uso para armar los eventos.

    Se compara contra ``built`` y no contra session_state: ScravaCalendar ya
    guardo el rango nuevo con la misma clave (``<key>_range``) durante la
    corrida, asi que comparar contra el estado daba "sin cambio" y los eventos
    quedaban del rango anterior hasta el siguiente gesto.
    """
    return (result.range_start, result.range_end) != tuple(built)


def _on_moved(moved):
    """Guarda un movimiento de una ocurrencia, o propone el de una serie."""
    session = st.session_state
    try:
        plan = handle_move(moved, DB_PATH, now=datetime.now())
    except (MoveNotAllowed, sqlite3.Error) as exc:
        _reject_move(f"No se pudo mover la tarea: {exc}")

    if plan.needs_confirm:
        # La serie queda en su nueva posicion hasta que el usuario responda
        # con la barra del componente (pending_confirmation en el proximo run).
        previous = session.get(PENDING_MOVE_KEY)
        session[PENDING_MOVE_KEY] = plan
        if previous is not None:
            _bump_revert()  # la propuesta anterior vuelve a su lugar
        st.rerun()

    session[LAST_CHANGE_KEY] = plan
    _flash("Tarea movida ✔️")
    st.rerun()


def _on_confirmed(moved):
    """El usuario confirmo "Aplicar a la serie": guarda la propuesta."""
    session = st.session_state
    plan = session.get(PENDING_MOVE_KEY)
    if plan is None or plan.job_id != moved.series_id:
        _reject_move("La propuesta ya no está disponible.")

    session.pop(PENDING_MOVE_KEY, None)
    try:
        apply_plan(plan, DB_PATH)
    except (MoveNotAllowed, sqlite3.Error) as exc:
        _reject_move(f"No se pudo mover la programación: {exc}")

    session[LAST_CHANGE_KEY] = plan
    _flash("Programación movida ✔️")
    st.rerun()


def _on_cancelled():
    """El usuario cancelo la propuesta de una serie: descartarla y revertir."""
    st.session_state.pop(PENDING_MOVE_KEY, None)
    _bump_revert()
    st.rerun()


def _on_create(when):
    """Precarga "Programar tarea" con el slot elegido y la abre.

    El formulario se dibuja antes que el calendario, asi que sus widgets ya
    existen en este run y Streamlit no admite cambiar sus claves aca. El
    prefill queda pendiente y se aplica al inicio del proximo run.
    """
    session = st.session_state
    session[PREFILL_KEY] = form_prefill(when)
    session[FORM_OPEN_KEY] = True
    st.rerun()


def _apply_form_prefill():
    """Aplica el prefill pendiente. Debe correr antes de dibujar el formulario."""
    prefill = st.session_state.pop(PREFILL_KEY, None)
    if prefill:
        st.session_state.update(prefill)


def _on_delete(series_id):
    """Elimina una tarea. El componente ya pidio la confirmacion."""
    session = st.session_state
    try:
        remove_job(series_id, DB_PATH)
    except sqlite3.Error as exc:
        _flash(f"No se pudo eliminar la tarea: {exc}", level="error")
        st.rerun()

    pending = session.get(PENDING_MOVE_KEY)
    if pending is not None and pending.job_id == series_id:
        session.pop(PENDING_MOVE_KEY, None)
    last = session.get(LAST_CHANGE_KEY)
    if last is not None and last.job_id == series_id:
        session.pop(LAST_CHANGE_KEY, None)
    _flash("Tarea eliminada ✔️")
    st.rerun()


def _undo_last_change():
    """Deshace el ultimo cambio guardado (boton Deshacer o Ctrl+Z)."""
    session = st.session_state
    plan = session.get(LAST_CHANGE_KEY)
    if plan is None:
        return
    try:
        restore_cron(plan.job_id, plan.before_json, DB_PATH)
    except (MoveNotAllowed, sqlite3.Error) as exc:
        _flash(f"No se pudo deshacer: {exc}", level="error")
        st.rerun()
    session.pop(LAST_CHANGE_KEY, None)
    _flash("Cambio deshecho ✔️")
    st.rerun()


def _render_undo():
    plan = st.session_state.get(LAST_CHANGE_KEY)
    if plan is None:
        return
    if st.button("↶ Deshacer último cambio", key="scheduler_undo_btn"):
        _undo_last_change()


def _handle_gestures(result: CalendarResult):
    """Atiende los disparadores del run. Cada uno llega una sola vez."""
    if result.moved is not None:
        _on_moved(result.moved)
    if result.confirmed is not None:
        _on_confirmed(result.confirmed)
    if result.cancelled:
        _on_cancelled()
    if result.create is not None:
        _on_create(result.create)
    if result.delete:
        _on_delete(result.delete)
    if result.undo:
        _undo_last_change()


def _render_form_body(specs):
    session = st.session_state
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
            [FREQ_ONCE, "Todos los días", "Lunes a viernes",
             "Día específico del mes", "Días de la semana",
             "Cada N minutos/horas"],
            key=FORM_FREQ_KEY,
        )

    with col_date:
        if frecuencia == FREQ_ONCE:
            fecha = st.date_input("Fecha", key=FORM_DATE_KEY)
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

    if FORM_TIME_KEY not in session:
        session[FORM_TIME_KEY] = datetime.now().replace(minute=0, second=0, microsecond=0).time()

    with col_time:
        hora = st.time_input("Hora", key=FORM_TIME_KEY)

    cron = {}

    if frecuencia != "Cada N minutos/horas":
        cron["hour"] = hora.hour
        cron["minute"] = hora.minute

    if frecuencia == FREQ_ONCE:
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
        session.pop(FORM_OPEN_KEY, None)
        _flash("Tarea programada ✔️")
        st.rerun()


# -------------------------
# UI
# -------------------------
def Show():
    ensure_storage()
    _show_flash()

    st.title("📅 Programador de Operaciones")

    # operaciones
    specs, registry_error = load_operation_registry()
    if registry_error:
        st.warning(
            "No se pudieron descubrir las operaciones: "
            f"{registry_error}"
        )

    session = st.session_state
    jobs = list_jobs(DB_PATH)

    # El formulario va primero; el calendario (y sus gestos) despues.
    _apply_form_prefill()
    form_open = bool(session.get(FORM_OPEN_KEY))
    with st.expander("Programar tarea", expanded=(not jobs) or form_open):
        _render_form_body(specs)

    start, end = _current_range()
    events = build_page_events(jobs, start, end, specs)
    pending = session.get(PENDING_MOVE_KEY)

    result = ScravaCalendar(
        events,
        key=CALENDAR_KEY,
        view="month",
        editable=True,
        pending_confirmation=pending.description if pending is not None else None,
        revert_token=session.get(REVERT_KEY, 0),
    )

    # El rango se guarda antes de atender los gestos; si cambio, se redibuja
    # al final para cargar los eventos del periodo nuevo.
    range_changed = _range_changed(result, (start, end))
    _handle_gestures(result)
    if range_changed:
        st.rerun()

    _render_undo()
