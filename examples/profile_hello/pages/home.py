"""Landing page for the hello profile."""

import streamlit as st

PAGE_CONFIG = {
    "id": "profile.home",
    "title": "Inicio",
    "visible": 1,
    "MinRolAccess": 0,
    "priority": 1,
}


def Show() -> None:
    st.title("Scrava Core")
    st.write(
        "Este es un perfil de ejemplo. Copiá `examples/profile_hello/` y "
        "adaptalo para tu deployment."
    )
