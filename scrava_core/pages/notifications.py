import streamlit as st
from scrava_core.notifications.email import (
    get_notifications,
    add_notification,
    delete_notification,
    edit_users_to_notify,
    edit_message,
    edit_conditions,
    get_notification_conditions,
)
from scrava_core.events.event_registry import reload_notification_listeners, get_project_notification_events
import scrava_core.db.legacy as user_db

PAGE_CONFIG={
    "id": "core.notifications",
    "title": "Notificaciones",
    "visible": 1,
    "MinRolAccess": 100,
    "priority": 4
}

def list_events():
    event_items = get_project_notification_events()
    return [item["event"] for item in event_items]


def _build_template_caption(event_meta):
    base = "Variables disponibles: {event}, {function}, {result}, {error}, {kwargs.alguna_clave}, {args.0}"
    if not event_meta:
        return base

    kwargs_candidates = event_meta.get("kwargs", [])
    accepts_any_kwargs = event_meta.get("accepts_any_kwargs", False)
    if kwargs_candidates:
        kwargs_hint = ", ".join([f"{{kwargs.{k}}}" for k in kwargs_candidates])
        extra = f" | kwargs detectados para este evento: {kwargs_hint}"
    elif accepts_any_kwargs:
        extra = " | la función acepta **kwargs (puede recibir claves dinámicas)."
    else:
        extra = " | no se detectaron kwargs específicos en la firma."

    return f"{base}{extra}"


def _get_condition_fields(event_meta):
    """Campos disponibles para construir condiciones de notificación."""
    kwargs_candidates = event_meta.get("kwargs", []) if event_meta else []
    kwargs_fields = [f"kwargs.{k}" for k in kwargs_candidates]
    return kwargs_fields + ["result", "error"]


def get_users_mails():
    return user_db.get_users_mails()

def _get_available_operators():
    """Retorna los operadores disponibles para construcción de condiciones"""
    return {
        "is_empty": "Está vacío",
        "is_not_empty": "No está vacío",
        "equals": "Es igual a",
        "not_equals": "No es igual a",
        "greater_than": "Mayor que",
        "less_than": "Menor que",
        "greater_equal": "Mayor o igual que",
        "less_equal": "Menor o igual que",
        "contains": "Contiene",
        "not_contains": "No contiene",
        "in_list": "Está en lista (valores separados por coma)",
        "not_in_list": "No está en lista (valores separados por coma)",
    }


def _operator_requires_value(operator):
    return operator not in {"is_empty", "is_not_empty"}

def _get_selectbox_index(options, value):
    """Obtiene el índice de un valor en una lista de opciones"""
    try:
        return options.index(value) if value in options else 0
    except (ValueError, TypeError):
        return 0


def _normalize_condition_field(field, available_fields):
    """Mantiene retrocompatibilidad con condiciones antiguas guardadas sin prefijo kwargs."""
    if not field:
        return field
    if field in available_fields:
        return field

    prefixed_field = f"kwargs.{field}"
    if prefixed_field in available_fields:
        return prefixed_field

    return field


def _resolve_conditions_state_key(session_key_prefix):
    """Acepta prefijo (x -> x_conditions) o key completa (x_conditions)."""
    if session_key_prefix in st.session_state:
        return session_key_prefix
    return f"{session_key_prefix}_conditions"

def _build_conditions_ui(event_meta, session_key_prefix):
    """
    Construye la UI para agregar condiciones basadas en kwargs/result/error del evento.
    Retorna una lista de condiciones.
    """
    st.divider()
    st.write("Condiciones (opcional)")
    st.caption("Las notificaciones solo se enviarán si el evento cumple TODAS las condiciones")
    
    # Inicializar lista de condiciones si no existe
    if f"{session_key_prefix}_conditions" not in st.session_state:
        st.session_state[f"{session_key_prefix}_conditions"] = []
    
    conditions = st.session_state[f"{session_key_prefix}_conditions"]
    available_fields = _get_condition_fields(event_meta)
    
    if not available_fields:
        st.info("Este evento no tiene variables disponibles para condicionar.")
        return conditions
    
    # Mostrar condiciones agregadas
    for idx, condition in enumerate(conditions):
        col1, col2, col3, col4 = st.columns([2, 2, 2, 1])
        with col1:
            current_field = _normalize_condition_field(condition.get("field"), available_fields)
            field_index = _get_selectbox_index(available_fields, current_field)
            field = st.selectbox(
                "Variable",
                options=available_fields,
                index=field_index,
                key=f"{session_key_prefix}_field_{idx}"
            )
            conditions[idx]["field"] = field
        with col2:
            operator_options = _get_available_operators()
            operator_list = list(operator_options.keys())
            operator_index = _get_selectbox_index(operator_list, condition.get("operator", "equals"))
            operator = st.selectbox(
                "Operador",
                options=operator_list,
                index=operator_index,
                format_func=lambda x: operator_options[x],
                key=f"{session_key_prefix}_operator_{idx}"
            )
            conditions[idx]["operator"] = operator
        with col3:
            if _operator_requires_value(condition.get("operator", "equals")):
                value = st.text_input(
                    "Valor",
                    value=str(condition.get("value", "")),
                    key=f"{session_key_prefix}_value_{idx}"
                )
            else:
                value = st.text_input(
                    "Valor",
                    value="",
                    disabled=True,
                    placeholder="No requiere valor",
                    key=f"{session_key_prefix}_value_{idx}"
                )
            conditions[idx]["value"] = value
        with col4:
            if st.button("❌", key=f"{session_key_prefix}_del_{idx}", help="Eliminar condición"):
                _remove_condition(session_key_prefix, idx)
    
    # Botón para agregar condición
    if st.button("Agregar condición", key=f"{session_key_prefix}_add_condition"):
        _add_condition(session_key_prefix, available_fields)
    
    return conditions

def _add_condition(session_key_prefix, available_fields):
    """Callback para agregar una condición"""
    conditions_key = _resolve_conditions_state_key(session_key_prefix)
    if conditions_key not in st.session_state:
        st.session_state[conditions_key] = []

    st.session_state[conditions_key].append({
        "field": available_fields[0] if available_fields else "",
        "operator": "equals",
        "value": ""
    })
    st.rerun()  

def _remove_condition(session_key_prefix, idx):
    """Callback para eliminar una condición"""
    conditions_key = _resolve_conditions_state_key(session_key_prefix)
    if conditions_key in st.session_state and 0 <= idx < len(st.session_state[conditions_key]):
        st.session_state[conditions_key].pop(idx)
    st.rerun()

def new_notification():

    st.subheader("Agregar nueva notificación")
    event_options = get_project_notification_events()
    if not event_options:
        st.warning("No se encontraron eventos con @notificable en el proyecto.")
        return

    event_meta_by_name = {item["event"]: item for item in event_options}
    event_to_module = {item["event"]: item["module"] for item in event_options}

    # Fuera del form para refrescar dinámicamente módulo y kwargs al cambiar evento.
    new_name = st.selectbox("Evento", options=sorted(event_to_module.keys()), key="new_notification_event")
    new_modulo = event_to_module.get(new_name, "")
    st.text_input("Módulo", value=new_modulo, disabled=True, key="new_notification_module")
    st.caption(_build_template_caption(event_meta_by_name.get(new_name)))

    # Mostrar builder de condiciones (fuera del form para actualizar dinámicamente)
    conditions = _build_conditions_ui(event_meta_by_name.get(new_name), "new_notification")

    with st.form("new_notification_form", clear_on_submit=False):
        new_mails_add = st.multiselect("Destinatarios", options=get_users_mails())
        st.caption("Opcional: podés dejar destinatarios vacíos; en ese caso se enviará solo al correo del sistema.")
        new_subject_add = st.text_input("Asunto del correo")
        new_message_add = st.text_area("Mensaje del correo")
        submitted = st.form_submit_button("Agregar notificación")

    if submitted:
        if new_name and new_modulo and new_subject_add and new_message_add:
            user_mails_csv = ",".join(new_mails_add)
            # Filtrar condiciones vacías
            filtered_conditions = [
                c for c in conditions
                if c.get("field") and (
                    not _operator_requires_value(c.get("operator", "equals")) or c.get("value")
                )
            ]
            add_notification(
                new_name, 
                new_modulo, 
                user_mails_csv, 
                new_subject_add, 
                new_message_add,
                conditions=filtered_conditions if filtered_conditions else None
            )
            reload_notification_listeners()
            st.success(f"Notificación '{new_name}' agregada y listener activado.")
            # Limpiar session state
            if f"new_notification_conditions" in st.session_state:
                del st.session_state["new_notification_conditions"]
            st.session_state.notif_changed = True
        else:
            st.warning("Completa todos los campos antes de agregar.")

def show_notifications(notifications):
    event_options = get_project_notification_events()
    event_meta_by_name = {item["event"]: item for item in event_options}

    for notif in notifications:
            id_notif, name, modulo, user_mails, subject, message, conditions_json = notif
            with st.expander(f"{name}  |  {modulo}"):
                new_mails = st.multiselect(
                    "Destinatarios",
                    options=get_users_mails(),
                    default=user_mails.split(",") if user_mails else [],
                    key=f"mails_{id_notif}",
                )
                new_subject = st.text_input("Asunto", value=subject, key=f"subject_{id_notif}")
                new_message = st.text_area("Mensaje", value=message, key=f"message_{id_notif}")
                st.caption(_build_template_caption(event_meta_by_name.get(name)))
                
                # Mostrar y editar condiciones
                st.divider()
                with st.expander("Condiciones", expanded=False):
                    # Inicializar condiciones en session state si no existen
                    if f"edit_conditions_{id_notif}" not in st.session_state:
                        st.session_state[f"edit_conditions_{id_notif}"] = get_notification_conditions(id_notif) or []
                    
                    existing_conditions = st.session_state[f"edit_conditions_{id_notif}"]
                    available_fields = _get_condition_fields(event_meta_by_name.get(name, {}))
                    
                    if not available_fields:
                        st.info("Este evento no tiene variables disponibles para condicionar.")
                    else:
                        st.caption("Las notificaciones solo se enviarán si el evento cumple TODAS las condiciones")
                        
                        # Mostrar condiciones existentes
                        for idx, condition in enumerate(existing_conditions):
                            col1, col2, col3, col4 = st.columns([2, 2, 2, 1])
                            with col1:
                                current_field = _normalize_condition_field(condition.get("field"), available_fields)
                                field_index = _get_selectbox_index(available_fields, current_field)
                                field = st.selectbox(
                                    "Variable",
                                    options=available_fields,
                                    index=field_index,
                                    key=f"edit_field_{id_notif}_{idx}"
                                )
                                existing_conditions[idx]["field"] = field
                            with col2:
                                operator_options = _get_available_operators()
                                operator_list = list(operator_options.keys())
                                operator_index = _get_selectbox_index(operator_list, condition.get("operator", "equals"))
                                operator = st.selectbox(
                                    "Operador",
                                    options=operator_list,
                                    index=operator_index,
                                    format_func=lambda x: operator_options[x],
                                    key=f"edit_operator_{id_notif}_{idx}"
                                )
                                existing_conditions[idx]["operator"] = operator
                            with col3:
                                if _operator_requires_value(condition.get("operator", "equals")):
                                    value = st.text_input(
                                        "Valor",
                                        value=str(condition.get("value", "")),
                                        key=f"edit_value_{id_notif}_{idx}"
                                    )
                                else:
                                    value = st.text_input(
                                        "Valor",
                                        value="",
                                        disabled=True,
                                        placeholder="No requiere valor",
                                        key=f"edit_value_{id_notif}_{idx}"
                                    )
                                existing_conditions[idx]["value"] = value
                            with col4:
                                if st.button("❌", key=f"edit_del_{id_notif}_{idx}", help="Eliminar condición"):
                                    _remove_condition(f"edit_conditions_{id_notif}", idx)
                        
                        # Botón para agregar condición
                        if st.button("➕ Agregar condición", key=f"edit_add_condition_{id_notif}"):
                            _add_condition(f"edit_conditions_{id_notif}", available_fields)
                        
                        # Botón para guardar condiciones
                        if st.button("💾 Guardar Condiciones", key=f"save_conditions_{id_notif}"):
                            filtered_conditions = [
                                c for c in existing_conditions
                                if c.get("field") and (
                                    not _operator_requires_value(c.get("operator", "equals")) or c.get("value")
                                )
                            ]
                            edit_conditions(id_notif, filtered_conditions if filtered_conditions else None)
                            st.success("Condiciones guardadas")
                            reload_notification_listeners()

                col1, col2 = st.columns(2)
                with col1:
                    if st.button("Guardar Notificación", key=f"save_mails_{id_notif}"):
                        formated_mails = ",".join(new_mails)
                        edit_users_to_notify(id_notif, formated_mails)
                        edit_message(id_notif, new_subject, new_message)
                        reload_notification_listeners()
                        st.success("Mensaje actualizado.")
                with col2:
                    if st.button("Eliminar Notificación", key=f"delete_{id_notif}"):
                        delete_notification(id_notif)
                        reload_notification_listeners()
                        st.success("Notificación eliminada.")
                        st.session_state.notif_changed = True
                        
def Show():
    st.title("Gestión de Notificaciones")

    # ── Notificaciones existentes ──────────────────────────────────────────────
    st.subheader("Notificaciones registradas")
    notifications = get_notifications()
    if notifications:
        show_notifications(notifications)
    else:
        st.info("No hay notificaciones registradas aún.")

    st.divider()

    # ── Nueva notificación ─────────────────────────────────────────────────────
    with st.expander("Agregar nueva notificación", expanded=False):
        new_notification()
    
    # Rerun si se eliminó una notificación
    if "notif_changed" in st.session_state and st.session_state.notif_changed:
        st.session_state.notif_changed = False
        st.rerun()