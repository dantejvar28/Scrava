import streamlit as st
import pandas as pd
import scrava_core.db.legacy as db
import pyarrow as pa

PAGE_CONFIG={
    "id": "core.users",
    "title": "Usuarios y Roles",
    "visible": 1,
    "MinRolAccess": 100,
    "priority": 89
}

def Show():
    
    @st.dialog("Confirmar eliminación")
    def confirmar_eliminacion(user):
        st.write(f"¿Estás seguro de que deseas eliminar el usuario {user}? Esta acción no se puede deshacer.")
        col1, col2 = st.columns(2)
        if col1.button("✅ Sí, eliminar"):
            try:
                deleted=db.query_delete("DELETE FROM Usuarios WHERE Usuario=?",(str(user,)))
                if deleted and deleted > 0:
                    st.success(f"Publicación con ID {user} eliminada exitosamente.")
                else:
                    st.warning(f"No se encontró ninguna publicación con ID {user}.")
                st.rerun()
            except Exception as e:
                st.error(f"Error al eliminar la publicación: {e}")
        if col2.button("❌ Cancelar"):
            st.rerun()  # cierra el diálogo sin hacer nada
    
    
    query="""
        SELECT 
        Usuario,
        RolUsuario,
        userMail
        FROM Usuarios
    """
    
    df=db.read_db_to_dataframe(query)
    st.title("Manejo de Roles 👤")
    
    filtercol1, filtercol2 = st.columns(2)
    with filtercol1:
        search_text = st.text_input(
            "Buscar",
            key="search_user",
            placeholder="Ingresa Nombre, Mail o Rol del Usuario"
        )
        if search_text:
            search_text = search_text.lower()
            mask = (
                df['Usuario'].str.lower().str.contains(search_text) |
                df['RolUsuario'].str.lower().str.contains(search_text) |
                df['userMail'].str.lower().str.contains(search_text) 
            )
            df = df[mask]
    for _, row in df.iterrows():
        row_expander=st.expander(f"Usuario: {row["Usuario"]} - Rol: {row["RolUsuario"]} - Mail: {row["userMail"]}")
        row_expander.write(row)
        col1, col2 =row_expander.columns(2)
        if col1.button(f"Editar ✏️",key=f"edit_{row['Usuario']}"):
            st.session_state["edit_row"] = row.to_dict()
            st.session_state['current_page'] = "Editar Usuario"
            print("Editar")

        if col2.button("🗑️ Eliminar", key=f"delete_{row['userMail']}"):
            print("Eliminar")
            confirmar_eliminacion(row['Usuario'])
    
