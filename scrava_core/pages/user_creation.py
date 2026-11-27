import streamlit as st
import scrava_core.auth.password_operations as passOps
from scrava_core.config import load_config


def _role_options():
    config = load_config()
    roles = list(config.roles) or ["User"]
    default_role = config.auth.default_role
    if default_role not in roles:
        default_role = "User" if "User" in roles else roles[-1]
    return roles, default_role


def Show():
    st.title("👤 Crear Nuevo Usuario")
    roles, default_role = _role_options()
    col1, col2 = st.columns([2,1])
    with col1:
        email=st.text_input("E-Mail")
        Nombre=st.text_input("Nombre Completo")
        password=st.text_input("Contraseña",type='password')
        password_confirm=st.text_input("Confirmar Contraseña",type='password')
        user_role=st.selectbox("Rol de Usuario", options=roles, index=roles.index(default_role))
        if st.button("Crear Usuario"):
            if password != password_confirm:
                st.error("Las contraseñas no coinciden.")
            elif not email or not password or not Nombre:
                st.error("Por favor, completa todos los campos.")
            else:
                creationResult= passOps.create_user(email, password, Nombre, user_role)
                if creationResult[0]:
                    st.success("Usuario creado exitosamente.")
                else:
                    st.error(creationResult[1])
