import streamlit as st
import scrava_core.auth.password_operations as passOps

PAGE_CONFIG={
    "id": "core.self_user",
    "title": "Mi Usuario",
    "visible": 1,
    "MinRolAccess": 0,
    "priority": 90
}

def Show():
    
    st.title("🔒 Cambiar Contraseña")
    col1, col2 = st.columns([2,1])
    with col1:
        st.write("Cambiar Contraseña")
        email = st.text_input("Correo Electrónico")
        old_password = st.text_input("Contraseña Actual", type="password")
        new_password = st.text_input("Nueva Contraseña", type="password")
        new_password_confirm = st.text_input("Confirmar Nueva Contraseña", type="password")
        if st.button("Cambiar Contraseña"):
            if email != st.session_state.user_email:
                st.error("El correo electrónico no coincide con el usuario logueado.")
            if new_password != new_password_confirm:
                st.error("Las nuevas contraseñas no coinciden.")
            elif not email or not old_password or not new_password:
                st.error("Por favor, completa todos los campos.")
            else:
                ChangeResult= passOps.change_password(email, old_password, new_password)
                # Aquí iría la lógica para cambiar la contraseña en la base de datos
                if ChangeResult[0]:
                    st.success("Contraseña cambiada exitosamente.")
                else:
                    st.error(ChangeResult[1])
        