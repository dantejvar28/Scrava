import streamlit as st
import pandas as pd
import scrava_core.db.legacy as db
import pyarrow as pa
import time
from scrava_core.config import load_config

PAGE_CONFIG={
    "id": "core.user_edit",
    "title": "Editar Usuario",
    "visible": 0,
    "MinRolAccess": 100
}

user_roles_types=list(load_config().roles)

def Show():
    print("Editar")
    st.title("Editar Usuario")
    if st.session_state["edit_row"] is None:
        st.warning("No se seleccionó ningun Usuario para editar.")
        if st.button("Volver a la lista de Usuarios"):
            st.session_state['current_page'] = "Usuarios y Roles"
            del st.session_state["edit_row"]
            st.rerun()
        return
    row = st.session_state["edit_row"]
    st.subheader(f"Editando Usuario: {row['Usuario']}")
    
    with st.form("edit_form", clear_on_submit=False):
        usuario=st.text_input("Nombre de Usuario", row["Usuario"],disabled=True)
        mail_usuario=st.text_input("Mail", row["userMail"],disabled=True)
        preselect_index = user_roles_types.index(row["RolUsuario"]) if row["RolUsuario"] in user_roles_types else 0
        rol_usuario=st.selectbox("Rol de Usuario",options=list(user_roles_types),index=preselect_index)
        
        col1, col2 = st.columns(2)
        with col1:
            guardar = st.form_submit_button("💾 Guardar cambios")
        with col2:
            volver = st.form_submit_button("⬅️ Volver sin guardar")
    
    if 'guardar' in locals() and guardar:
        query="""
                UPDATE Usuarios
                SET RolUsuario = ?
                WHERE Usuario = ? 
        """
        params=(rol_usuario,row['Usuario'])
        
        queryResult=db.query_update(query,params)
        
        if not queryResult: 
            st.error("❌ Ocurrió un error al guardar los cambios. Intenta nuevamente.")
            return
        st.success("✅ Cambios guardados con éxito")
        st.session_state["current_page"] = "Usuarios y Roles"
        time.sleep(1)
        st.rerun()
    
    elif 'volver' in locals() and volver:
        st.session_state["current_page"] = "Usuarios y Roles"
        st.rerun()