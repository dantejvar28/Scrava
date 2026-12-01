"""Seccion "Calendario de actualizaciones" del Scheduler de ScravaLink.

Parte pura (nivel de modulo, sin Streamlit en la logica): filas desde el
DataFrame de ``QueryCorrespondence``, aplicacion de movimientos, validacion,
guardado con deshacer y calculo de la proxima ejecucion. Todas reciben sus
dependencias como argumentos para poder probarlas sin el runtime.

``render_schedule_calendar`` es la capa de UI. El componente ``ScravaCalendar``
dibuja las ejecuciones, el popover de detalle y la barra de confirmacion de las
series. Aqui se procesa un gesto por corrida: un movimiento de ejecucion unica
se guarda; una serie queda como propuesta en session_state hasta que el usuario
confirma o cancela; si un movimiento no se puede aplicar se incrementa
``revert_token`` para que el componente lo devuelva a su sitio.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, Callable

import pandas as pd
import streamlit as st

from scrava_core.events.registry import notificable
from scrava_core.integrations.netsuite.schedule_calendar import (
    MoveNotAllowed,
    apply_move,
    build_events,
    describe_move,
    is_series,
)
from scrava_core.ui.widgets.ScravaCalendar import CalendarResult, MovedEvent, ScravaCalendar, default_range

__all__ = [
    "MoveOutcome",
    "commit_change",
    "handle_move",
    "next_run",
    "persist_schedule_behavior",
    "prepare_move",
    "render_schedule_calendar",
    "rows_from_dataframe",
    "undo_change",
]

CALENDAR_KEY = "scravalink_schedule_calendar"
EMPTY_MESSAGE = "No hay actualizaciones programadas en este período"
DEFAULT_VIEW = "month"

_NULL_TEXT = frozenset({"", "null", "none", "nan", "nat", "undefined", "{}", "[]"})


@dataclass(frozen=True)
class MoveOutcome:
    """Resultado de procesar un movimiento o una accion de deshacer.

    status: ``ready`` (validado, sin guardar), ``confirm`` (serie pendiente de
    confirmacion), ``saved``, ``undone``, ``rejected`` (movimiento no permitido),
    ``invalid`` (validacion fallida) o ``error`` (fallo al guardar).
    """

    status: str
    message: str = ""
    table: str | None = None
    kind: str | None = None
    previous_text: str | None = None
    new_text: str | None = None
    description: str = ""


# ---------------------------------------------------------------------------
# Datos
# ---------------------------------------------------------------------------

def _scalar(value: Any) -> Any:
    if value is None or isinstance(value, (str, dict, list)):
        return value
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def _behavior_text(raw: Any) -> str | None:
    """Texto JSON de UpdateBehavior, o None si no hay programacion."""
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False, indent=2)
    raw = _scalar(raw)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    return None if text.lower() in _NULL_TEXT else text


def _normalized(text: str | None) -> str | None:
    if text is None:
        return None
    try:
        return json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        return text


def rows_from_dataframe(df: Any) -> list[dict]:
    """Convierte ``QueryCorrespondence`` (DataFrame) en filas ``{TableName, UpdateBehavior}``."""
    if not isinstance(df, pd.DataFrame) or "TableName" not in df.columns:
        return []
    rows: list[dict] = []
    for record in df.to_dict("records"):
        table = str(_scalar(record.get("TableName")) or "").strip()
        if not table:
            continue
        rows.append({"TableName": table, "UpdateBehavior": _scalar(record.get("UpdateBehavior"))})
    return rows


def find_row(rows: list[dict], table: str | None) -> dict | None:
    for row in rows:
        if row.get("TableName") == table:
            return row
    return None


def next_run(row: dict, now: datetime | None = None) -> datetime | None:
    """Proxima ejecucion de la programacion de ``row`` a partir de ``now`` (en 366 dias)."""
    moment = now or datetime.now()
    events = build_events([row], moment, moment + timedelta(days=366))
    starts = sorted(
        start for start in (datetime.fromisoformat(event["start"]) for event in events) if start >= moment
    )
    return starts[0] if starts else None


def attach_next_run(events: list[dict], rows: list[dict], now: datetime | None = None) -> list[dict]:
    """Agrega extendedProps['next_run'] (dd/mm/aaaa hh:mm) a los eventos de cada serie."""
    upcoming: dict[str, str] = {}
    for row in rows:
        moment = next_run(row, now)
        if moment is not None:
            upcoming[row["TableName"]] = moment.strftime("%d/%m/%Y %H:%M")
    attached: list[dict] = []
    for event in events:
        props = event.get("extendedProps", {})
        text = upcoming.get(props.get("series_id"))
        if text is None:
            attached.append(event)
        else:
            attached.append({**event, "extendedProps": {**props, "next_run": text}})
    return attached


# ---------------------------------------------------------------------------
# Movimientos, guardado y deshacer
# ---------------------------------------------------------------------------

def _default_validate(text: str) -> Any:
    # Import diferido: updater arrastra APScheduler y no debe cargarse al importar la UI.
    from scrava_core.integrations.netsuite.updater import validate_job_config

    return validate_job_config(text)


def prepare_move(rows: list[dict], moved: MovedEvent, *, validate: Callable[[str], Any] | None = None) -> MoveOutcome:
    """Calcula la nueva programacion y la valida. No guarda nada."""
    table = str(moved.series_id or "").strip() or None
    row = find_row(rows, table)
    if row is None:
        return MoveOutcome("rejected", "No se encontró la programación. Recarga la página.", table=table, kind=moved.kind)

    previous_text = _behavior_text(row.get("UpdateBehavior"))
    if previous_text is None:
        return MoveOutcome("rejected", f"«{table}» no tiene programación.", table=table, kind=moved.kind)
    try:
        behavior = json.loads(previous_text)
    except ValueError:
        behavior = None
    if not isinstance(behavior, dict):
        return MoveOutcome("rejected", "La programación guardada no es un JSON válido.", table=table, kind=moved.kind)

    try:
        new_behavior = apply_move(behavior, moved.kind, moved.old_start, moved.new_start)
    except MoveNotAllowed as exc:
        return MoveOutcome("rejected", str(exc), table=table, kind=moved.kind)

    new_text = json.dumps(new_behavior, ensure_ascii=False, indent=2)
    try:
        (validate or _default_validate)(new_text)
    except Exception as exc:  # noqa: BLE001 - cualquier fallo de validacion bloquea el guardado
        return MoveOutcome("invalid", f"La nueva programación no es válida: {exc}", table=table, kind=moved.kind)

    return MoveOutcome(
        "ready",
        table=table,
        kind=moved.kind,
        previous_text=previous_text,
        new_text=new_text,
        description=describe_move(moved.kind, behavior, new_behavior, table or ""),
    )


def _save_failure(result: Any) -> str | None:
    # nsl.change_update_behavior devuelve texto en vez de lanzar excepciones.
    if isinstance(result, str) and result.strip().lower().startswith("error"):
        return result.strip()
    return None


def commit_change(outcome: MoveOutcome, save_behavior: Callable[[str, str], Any]) -> MoveOutcome:
    """Guarda ``outcome.new_text`` para ``outcome.table``. Nunca lanza excepciones."""
    if not outcome.table or outcome.new_text is None:
        return replace(outcome, status="error", message="No hay cambio que guardar.")
    try:
        result = save_behavior(outcome.table, outcome.new_text)
    except Exception as exc:  # noqa: BLE001
        return replace(outcome, status="error", message=f"No se pudo guardar «{outcome.table}»: {exc}")
    failure = _save_failure(result)
    if failure:
        return replace(outcome, status="error", message=f"No se pudo guardar «{outcome.table}»: {failure}")
    return replace(outcome, status="saved", message=f"Programación de «{outcome.table}» actualizada.")


def handle_move(
    rows: list[dict],
    moved: MovedEvent,
    save_behavior: Callable[[str, str], Any],
    *,
    validate: Callable[[str], Any] | None = None,
) -> MoveOutcome:
    """Un movimiento de ejecucion unica se guarda; una serie queda en ``confirm``."""
    prepared = prepare_move(rows, moved, validate=validate)
    if prepared.status != "ready":
        return prepared
    if is_series(prepared.kind or ""):
        return replace(prepared, status="confirm")
    return commit_change(prepared, save_behavior)


def undo_record(outcome: MoveOutcome) -> dict:
    """Datos necesarios para deshacer un guardado exitoso."""
    return {"table": outcome.table, "previous_text": outcome.previous_text, "new_text": outcome.new_text}


def undo_change(
    undo: dict,
    save_behavior: Callable[[str, str], Any],
    *,
    current_text: str | None = None,
) -> MoveOutcome:
    """Restaura el texto anterior. No pisa cambios hechos despues por otro proceso."""
    table = undo.get("table")
    previous = undo.get("previous_text")
    if not table or not previous:
        return MoveOutcome("error", "No hay un cambio que deshacer.", table=table)
    if current_text is not None and _normalized(current_text) != _normalized(undo.get("new_text")):
        return MoveOutcome(
            "error",
            f"«{table}» cambió después de este movimiento; no se deshizo para no pisar la modificación.",
            table=table,
        )
    restored = commit_change(
        MoveOutcome("ready", table=table, previous_text=undo.get("new_text"), new_text=previous),
        save_behavior,
    )
    if restored.status == "saved":
        return replace(restored, status="undone", message=f"Se restauró la programación de «{table}».")
    return restored


@notificable("scravalink_schedule_updated")
def persist_schedule_behavior(table_name: str, behavior_text: str):
    """Guarda UpdateBehavior con el mismo modulo que el formulario de ScravaLink."""
    from scrava_core.integrations.netsuite import mirror as nsl

    return nsl.change_update_behavior(table_name, behavior_text)


# ---------------------------------------------------------------------------
# Capa de UI
# ---------------------------------------------------------------------------

def _state(key: str, name: str) -> str:
    """Clave de session_state propia de un calendario."""
    return f"{key}_{name}"


def _default_window(today: date | None = None) -> tuple[str, datetime, datetime]:
    start, end = default_range(DEFAULT_VIEW, today or date.today())
    return (DEFAULT_VIEW, start, end)


def _flash(key: str, level: str, message: str) -> None:
    """Guarda un aviso para mostrarlo en el run siguiente (tras el redibujado)."""
    st.session_state[_state(key, "flash")] = (level, message)


def _show_flash(key: str) -> None:
    flash = st.session_state.pop(_state(key, "flash"), None)
    if not flash:
        return
    level, message = flash
    if level == "error":
        st.error(message)
    elif level == "undone":
        st.toast(message, icon=":material/undo:")
    elif level == "info":
        st.toast(message, icon=":material/info:")
    else:
        st.toast(message, icon=":material/check_circle:")


def _refresh_after_save() -> None:
    from scrava_core.integrations.netsuite import mirror as nsl

    try:
        st.session_state.correspondence_data = nsl.get_correspondence_table_data()
    except Exception as exc:  # noqa: BLE001
        st.warning(f"No se pudo actualizar la lista de programaciones: {exc}")
    st.cache_data.clear()
    st.cache_resource.clear()


def _bump_revert(key: str) -> None:
    """Pide al componente que devuelva el evento arrastrado a su posicion original."""
    name = _state(key, "revert")
    st.session_state[name] = int(st.session_state.get(name, 0)) + 1


def _report(key: str, outcome: MoveOutcome) -> None:
    """Registra el resultado de un guardado o de un deshacer; el llamador redibuja."""
    session = st.session_state
    if outcome.status == "saved":
        session[_state(key, "undo")] = undo_record(outcome)
        _refresh_after_save()
        _flash(key, "saved", f"{outcome.message} Puedes deshacerlo con «Deshacer último cambio».")
    elif outcome.status == "undone":
        session.pop(_state(key, "undo"), None)
        _refresh_after_save()
        _flash(key, "undone", outcome.message)
    else:
        _flash(key, "error", outcome.message)


def _handle_moved(key: str, rows: list[dict], moved: MovedEvent, save_behavior: Callable[[str, str], Any]) -> None:
    outcome = handle_move(rows, moved, save_behavior)
    if outcome.status == "confirm":
        # Serie: queda como propuesta; la barra del componente la pide en el run siguiente.
        st.session_state[_state(key, "proposal")] = outcome
        return
    _report(key, outcome)
    if outcome.status != "saved":
        _bump_revert(key)


def _handle_confirmed(key: str, save_behavior: Callable[[str, str], Any]) -> None:
    proposal = st.session_state.pop(_state(key, "proposal"), None)
    if proposal is None:
        _flash(key, "error", "No hay un cambio pendiente de confirmar. Vuelve a moverlo.")
        _bump_revert(key)
        return
    outcome = commit_change(proposal, save_behavior)
    _report(key, outcome)
    if outcome.status != "saved":
        _bump_revert(key)


def _handle_cancelled(key: str) -> bool:
    if st.session_state.pop(_state(key, "proposal"), None) is None:
        return False
    _flash(key, "info", "Cambio cancelado. La programación no se modificó.")
    _bump_revert(key)
    return True


def _handle_undo(key: str, rows: list[dict], save_behavior: Callable[[str, str], Any]) -> bool:
    undo = st.session_state.pop(_state(key, "undo"), None)
    if undo is None:
        return False
    current = find_row(rows, undo.get("table"))
    current_text = _behavior_text(current.get("UpdateBehavior")) if current else None
    _report(key, undo_change(undo, save_behavior, current_text=current_text))
    return True


def _handle_gesture(
    key: str,
    rows: list[dict],
    result: CalendarResult,
    save_behavior: Callable[[str, str], Any],
) -> bool:
    """Procesa el gesto de esta corrida. Devuelve True si hay que redibujar.

    Los disparadores del componente viven solo durante la corrida que los
    produjo, asi que cada uno se lee una sola vez.
    """
    if result.moved is not None:
        _handle_moved(key, rows, result.moved, save_behavior)
        return True
    if result.confirmed is not None:
        _handle_confirmed(key, save_behavior)
        return True
    if result.cancelled:
        return _handle_cancelled(key)
    if result.undo:
        return _handle_undo(key, rows, save_behavior)
    return False


def render_schedule_calendar(
    rows: list[dict],
    save_behavior: Callable[[str, str], Any],
    key: str = CALENDAR_KEY,
) -> None:
    """Dibuja "Calendario de actualizaciones" y procesa sus gestos (mover, confirmar, cancelar, deshacer)."""
    session = st.session_state
    st.subheader("Calendario de actualizaciones")
    st.caption(
        "Arrastra una ejecución para cambiar su día u hora. Las ejecuciones únicas se guardan al soltarla; "
        "las series piden confirmación en la barra del calendario. Haz clic en una ejecución para ver su detalle."
    )
    _show_flash(key)

    built_name = _state(key, "built")
    if session.get(built_name) is None:
        session[built_name] = _default_window()
    built = session[built_name]
    _, range_start, range_end = built
    events = attach_next_run(build_events(rows, range_start, range_end), rows)

    pending = session.get(_state(key, "proposal"))
    result = ScravaCalendar(
        events,
        key=key,
        view=DEFAULT_VIEW,
        editable=True,
        legend=True,
        empty_message=EMPTY_MESSAGE,
        pending_confirmation=pending.description if pending is not None else None,
        revert_token=int(session.get(_state(key, "revert"), 0)),
    )

    # Vista o rango cambiados: los eventos se recalculan en el run siguiente.
    window = (result.view, result.range_start, result.range_end)
    range_changed = window != built
    if range_changed:
        session[built_name] = window

    undo_clicked = session.get(_state(key, "undo")) is not None and st.button(
        "Deshacer último cambio", key=f"{key}_undo_button"
    )
    acted = _handle_gesture(key, rows, result, save_behavior)
    if undo_clicked:
        acted = _handle_undo(key, rows, save_behavior) or acted
    if range_changed or acted:
        st.rerun()
