import streamlit as st
import bcrypt
import scrava_core.db.legacy as db
import os
from dotenv import load_dotenv
from pathlib import Path
import warnings
from scrava_core.events.registry import notificable
warnings.filterwarnings(
    "ignore",
    message="pandas only supports SQLAlchemy connectable"
)
import scrava_core.pages.user_creation as UserCreation
from scrava_core.ui.widgets.LoadingSpinner import LoadingSpinner
import scrava_core.navigation as nav
from scrava_core.config import DEFAULT_ROLES, load_config
from scrava_core.profile import load_profile, profile_package_dir
from scrava_core.registry import resolve_page_id
from scrava_core.release_check import available_update
from scrava_core.runtime import ensure_directories, resolve_runtime
from scrava_core.ui.theme import apply_theme, logo_data_uri

ADMIN_LEVEL = 100

dotenv_path = Path(__file__).resolve().parents[0] / "LoginDB" / "ThisServer.env"
load_dotenv(dotenv_path=dotenv_path, override=True)
this_server=os.getenv("THIS_SERVER")

config = load_config()
profile = load_profile(config)
branding = config.branding
roles = config.roles or DEFAULT_ROLES
roles_ponder = {
    role: {"LevelAccess": level} for role, level in roles.items()
}

logo_path = Path(branding.logo or "assets/LogoScrava.png").expanduser()
if not logo_path.is_absolute():
    profile_logo = profile_package_dir(config.profile_package) / logo_path
    if profile_logo.is_file():
        logo_path = profile_logo
    else:
        logo_path = resolve_runtime().app_root / logo_path
logo_uri = logo_data_uri(logo_path)

# 🔹 Configuración de página
st.set_page_config(
    page_title=branding.page_title,
    page_icon=str(logo_path) if logo_path.is_file() else None,
    layout="wide"  # permite que los contenedores ocupen todo el ancho
)

#-------------------------------------Pages imports---------------------------------------
from scrava_core.registry.loader import discover_pages

PAGE_PACKAGES = (
    "scrava_core.pages",
    "scrava_core.integrations.netsuite.pages",
    *profile.page_packages,
)

#------------------------------------------------------------------------------------------

def _first_allowed_page():
    level = st.session_state.get("levelAccess") or 0
    for page_id, config in st.session_state.pages.items():
        if config["visible"] == 1 and level >= config["MinRolAccess"]:
            return page_id
    return None


def _ensure_current_page():
    pages = st.session_state.pages
    current_page_id = st.session_state.get("current_page_id")
    legacy_page = st.session_state.get("current_page")

    if current_page_id in pages:
        if legacy_page and legacy_page != current_page_id:
            resolved = resolve_page_id(pages, legacy_page)
            if resolved and resolved != current_page_id:
                st.session_state.current_page_id = resolved
                return resolved
        return current_page_id

    for candidate in (current_page_id, legacy_page):
        if not candidate:
            continue
        resolved = resolve_page_id(pages, candidate)
        if resolved is not None:
            nav.set_page(resolved)
            return resolved

    fallback = _first_allowed_page()
    if fallback is not None:
        nav.set_page(fallback)
    return fallback

from scrava_core.events.event_registry import register_notification_listeners

#--------------------------------------------------------------------------------------------
# El registro es idempotente en EventRegistry; no usar session_state para protegerlo
# porque el event_bus puede reiniciarse antes que la sesión de Streamlit.
ensure_directories(resolve_runtime())
register_notification_listeners()

nav.initialize_session()

if "pages" not in st.session_state:
    st.session_state.pages = discover_pages(PAGE_PACKAGES)
if not st.session_state.hidden_pages:
    #Filters pages with visible set to 0
    st.session_state.hidden_pages = {k:v for k,v in st.session_state.pages.items() if v["visible"] == 0}
if "edit_row" not in st.session_state:
    st.session_state.edit_row = None
if "table_data" not in st.session_state:
    st.session_state.table_data=None
if "show_uploader_SingleSource" not in st.session_state:
    st.session_state.show_uploader_SingleSource=None
if _ensure_current_page() != "core.source_check":
    st.session_state.show_uploader_SingleSource=False
if "pk_index" not in st.session_state:
    st.session_state.pk_index = None 

          
if this_server != "local":
    # Ojo: NO ocultar header.stAppHeader entero ni [data-testid="stSidebarCollapseButton"].
    # El botón nativo para re-expandir un sidebar colapsado (stExpandSidebarButton) vive
    # DENTRO del header; ocultar el header entero lo destruye y no hay forma de recuperarlo
    # con CSS/JS (el ancho/posición del sidebar lo maneja React internamente). Solo se ocultan
    # los íconos de developer tools (menú hamburguesa y botón Deploy).
    st.markdown("""
        <style>
        [data-testid="stMainMenu"] {
            display: none !important;
        }
        [data-testid="stAppDeployButton"] {
            display: none !important;
        }
        </style>
    """, unsafe_allow_html=True)
apply_theme(branding)

# --- Función para cambiar página ---
def login_page():
    
    logincol1, logincol2=st.columns(2)
    with logincol1:
        st.markdown(f"""
            <style>
            @keyframes pulseGlow {{
                0% {{
                    filter: drop-shadow(0 0 20px #FDEFC1);
                    transform: scale(1);
                }}

                50% {{
                    filter: drop-shadow(0 0 25px #FDEFC1)
                            drop-shadow(0 0 40px #FDEFC1);
                    transform: scale(1.03);
                }}

                100% {{
                    filter: drop-shadow(0 0 20px #FDEFC1);
                    transform: scale(1);
                }}
            }}

            .glow-img {{
                width: 350px;
                margin-bottom: 20px;
                animation: pulseGlow 7s infinite ease-in-out;
            }}
            </style>

            <div style="
                display: flex;
                justify-content: center;
                align-items: center;
                height: 100%;
                min-height: 300px;
            ">
                <img src="{logo_uri or ''}"
                    class="glow-img">
            </div>
            """, unsafe_allow_html=True)
        
    with logincol2:
        st.title("Iniciar Sesión")
        with st.form("login_form",border=False):
            username=st.text_input("Mail")
            password=st.text_input("Contraseña",type='password')  
            login_submitted = st.form_submit_button("Iniciar Sesión")

        if login_submitted:
            username = username.strip()
            st.session_state.logged_in = False
            st.session_state.user_email = None
            st.session_state.user_role = None
            st.session_state.levelAccess = None
            nav.consume_login_transition()
            with LoadingSpinner("Iniciando sesión...", overlay=True):
                if not check_login(username,password):
                    st.error("Mail o contraseña incorrectos.")
                    return

                query = "SELECT RolUsuario FROM Usuarios WHERE userMail=?"
                role_rows = db.query_select(query, (username,))
                if role_rows is None:
                    st.error("No se pudo consultar el rol del usuario. Intentá nuevamente.")
                    return

                rolUsuario = role_rows[0][0] if role_rows else None
                role_config = roles_ponder.get(rolUsuario)
                if role_config is None:
                    st.error("Tu usuario no tiene un rol válido asignado. Contactá al administrador.")
                    return

                st.session_state.user_email = username
                st.session_state.user_role = rolUsuario
                st.session_state.levelAccess = role_config["LevelAccess"]
                st.session_state.logged_in = True
                nav.mark_login_transition()
                st.success("Sesión iniciada correctamente.")
            st.rerun()
            
            
        if st.button("¡Registrate!"):
            st.session_state.user_creation = True
            st.rerun()
                
    
def user_creation_page():
    UserCreation.Show()
    if st.button("Volver al Login"):
        st.session_state.user_creation = False
        st.rerun()

@notificable("user_login_error")
def check_login(username,password):
    try:
        # User and password verification
        passwordBytes = password.encode('utf-8')
        password_hash = db.get_user_data(username)
        if not password_hash:
            return False
        result = bcrypt.checkpw(passwordBytes, password_hash)
        if result:
            return True
        return False
    except Exception as e:
        print(e)
        return False
def ShowSideBar():

    st.sidebar.title("Menú")

    pages_map = st.session_state.pages
    pages_map.update(st.session_state.hidden_pages)
    
    # Menú como lista de botones
    for page_id, config in pages_map.items():
        if config["visible"] == 1 and st.session_state.levelAccess>=config["MinRolAccess"]:
            st.sidebar.button(
                config["title"],
                key=f"btn_{page_id}",
                on_click=nav.set_page,
                args=(page_id,),
            )

    st.sidebar.markdown("---")
    if st.sidebar.button("Cerrar sesión", key="logout_btn"):
        st.session_state.logged_in = False
        default_page = _first_allowed_page()
        if default_page is not None:
            nav.set_page(default_page)
        nav.set_last_rendered_page(None)
        st.rerun()

    userName=st.session_state.user_email.split("@")[0]
    st.sidebar.markdown(f"**Usuario:** {userName}")
    st.sidebar.markdown(f"**Rol:** {st.session_state.user_role}")
    # Aviso de nueva versión del core: solo para administradores (nivel 100).
    if (st.session_state.get("levelAccess") or 0) >= ADMIN_LEVEL:
        _release = available_update()
        if _release is not None:
            st.sidebar.info(
                f"Nueva versión disponible: [{_release.tag}]({_release.url})"
            )

    # Mostrar página actual
    current = _ensure_current_page()
    page_config = pages_map.get(current)
    if current is None:
        st.error("No hay páginas disponibles para tu rol. Contactá al administrador.")
    elif page_config:
        try:
            if st.session_state.levelAccess>=page_config["MinRolAccess"]:
                if nav.get_last_rendered_page() != current:
                    st.cache_data.clear()
                    st.cache_resource.clear()
                st.cache_resource.clear()
                page_config["module"].Show()
            else:
                st.error(f"No tenes acceso a este modulo, Por favor contacta al Administrador")
        except Exception as e:
            st.error(f"Error loading page {page_config['title']}: {e}")
    else:
        st.write("Página no encontrada")

def get_available_pages():
    pages_map = discover_pages(PAGE_PACKAGES)
    
    # filtrar las páginas habilitadas
    allowed = []
    level = st.session_state.levelAccess or 0

    for page_id, cfg in pages_map.items():
        if cfg["visible"] == 1 and level >= cfg["MinRolAccess"]:
            allowed.append(page_id)

    return allowed

if __name__=="__main__":
    if not st.session_state.logged_in:
        st.markdown("""
            <style>
            [data-testid="stSidebar"] {display: none;}
            [data-testid="collapsedControl"] {display: none;}
            </style>
        """, unsafe_allow_html=True)

        if st.session_state.user_creation:
            user_creation_page()
        else:
            login_page()
            
    else:
        current_page = _ensure_current_page()
        if current_page is None:
            st.error("No hay páginas disponibles para tu rol. Contactá al administrador.")
        else:
            previous_page = nav.get_last_rendered_page()
            login_transition = nav.consume_login_transition()
            page_changed = previous_page != current_page

            page_loading = None
            if page_changed or login_transition:
                page_title = st.session_state.pages.get(current_page, {}).get("title", current_page)
                loading_text = "Iniciando sesión..." if login_transition else f"Cargando {page_title}..."
                page_loading = LoadingSpinner(loading_text, overlay=True)

            try:
                ShowSideBar()
            finally:
                if page_loading is not None:
                    page_loading.empty()
                nav.set_last_rendered_page(current_page)
        
# This is a hidden message for you developer, this proyect is a work in progress, every help is welcome, 
# Scrava is made with ❤️ only by me. If you want to contribute to make this proyect better, i'm receiving pull requests on github
