"""Dialogo de confirmacion Si/No reutilizable para las paginas de Streamlit."""

import html
import re

import streamlit as st


class ConfirmDialog:
    """
    Muestra un dialogo modal Si/No con los colores del tema de la aplicacion.

    El dialogo devuelve un condicional: `show()` retorna `True` solo cuando el
    usuario presiona el boton de confirmacion. Cualquier otra salida (No,
    cerrar con la X, Escape o clic fuera del dialogo) devuelve `False`.

    Ejemplo
    -------
    ```python
    from scrava_core.ui.widgets import ConfirmDialog

    if ConfirmDialog(
        "Eliminar publicacion",
        "Esta accion no se puede deshacer.",
        key="delete-publication",
        yes_text="Sí, eliminar",
        trigger_label="Eliminar",
    ).show():
        eliminar_publicacion()
    ```

    Tambien se puede abrir de forma programatica antes de llamar a `show()`:

    ```python
    confirm = ConfirmDialog(
        "Actualizar stock",
        "Se van a sobrescribir los valores actuales.",
        key="refresh-stock",
    )

    if st.button("Actualizar stock"):
        confirm.open()

    if confirm.show():
        actualizar_stock()
    ```
    """

    def __init__(
        self,
        title,
        message="",
        key=None,
        yes_text="Sí",
        no_text="No",
        icon=":material/help:",
        width="small",
        dismissible=True,
        trigger_label=None,
        trigger_type="secondary",
        trigger_use_container_width=False,
    ):
        self.title = title
        self.message = message
        self.key = key or self._slug(title)
        self.yes_text = yes_text
        self.no_text = no_text
        self.icon = icon
        self.width = width
        self.dismissible = dismissible
        self.trigger_label = trigger_label
        self.trigger_type = trigger_type
        self.trigger_use_container_width = trigger_use_container_width

        self._open_key = f"_scrava_confirm_open_{self.key}"
        self._answer_key = f"_scrava_confirm_answer_{self.key}"
        self._result = None

        self._inject_styles()

    @staticmethod
    def _slug(text):
        slug = re.sub(r"[^a-z0-9]+", "-", str(text).strip().lower()).strip("-")
        return slug or "confirm"

    @staticmethod
    def _theme_colors():
        return {
            "primary": st.get_option("theme.primaryColor") or "#3b82f6",
            "secondary": st.get_option("theme.secondaryBackgroundColor") or "#16376C",
            "text": st.get_option("theme.textColor") or "#FDEFC1",
            "background": st.get_option("theme.backgroundColor") or "#00010D",
        }

    @classmethod
    def _inject_styles(cls):
        colors = cls._theme_colors()
        st.markdown(
            f"""
            <style>
            :root {{
                --scrava-confirm-primary: {html.escape(colors['primary'])};
                --scrava-confirm-secondary: {html.escape(colors['secondary'])};
                --scrava-confirm-text: {html.escape(colors['text'])};
                --scrava-confirm-background: {html.escape(colors['background'])};
            }}

            div[data-testid="stDialog"],
            div.react-aria-ModalOverlay {{
                align-items: center !important;
                align-items: safe center !important;
                background-color: color-mix(in srgb, var(--scrava-confirm-background) 78%, transparent) !important;
                backdrop-filter: blur(9px) saturate(120%);
                -webkit-backdrop-filter: blur(9px) saturate(120%);
                animation: scrava-confirm-fade-in 0.15s ease-out;
            }}

            div[data-testid="stDialog"] > div,
            div.react-aria-Modal {{
                position: relative;
                isolation: isolate;
                overflow: hidden;
                background: linear-gradient(
                    135deg,
                    color-mix(in srgb, var(--scrava-confirm-secondary) 94%, var(--scrava-confirm-primary)),
                    var(--scrava-confirm-secondary)
                ) !important;
                border: 1px solid color-mix(in srgb, var(--scrava-confirm-primary) 36%, transparent) !important;
                border-radius: 16px !important;
                color: var(--scrava-confirm-text) !important;
                box-shadow:
                    0 24px 80px color-mix(in srgb, var(--scrava-confirm-background) 72%, transparent),
                    0 0 45px color-mix(in srgb, var(--scrava-confirm-primary) 12%, transparent),
                    inset 0 1px 0 color-mix(in srgb, var(--scrava-confirm-text) 12%, transparent) !important;
                animation: scrava-confirm-card-in 0.22s cubic-bezier(0.2, 0.8, 0.2, 1) both;
            }}

            div[data-testid="stDialog"] > div::before,
            div.react-aria-Modal::before {{
                content: "";
                position: absolute;
                top: 0;
                left: 0;
                right: 0;
                height: 3px;
                background: linear-gradient(
                    90deg,
                    transparent,
                    color-mix(in srgb, var(--scrava-confirm-primary) 85%, transparent),
                    transparent
                );
                pointer-events: none;
            }}

            div[data-testid="stDialog"] > div::after,
            div.react-aria-Modal::after {{
                content: "";
                position: absolute;
                z-index: -1;
                width: 160px;
                height: 160px;
                right: -70px;
                top: -90px;
                border-radius: 50%;
                background: color-mix(in srgb, var(--scrava-confirm-primary) 20%, transparent);
                filter: blur(26px);
                pointer-events: none;
            }}

            div[data-testid="stDialog"] .scrava-confirm__body {{
                display: flex;
                flex-direction: column;
                gap: 8px;
                margin: 4px 0 10px;
            }}

            div[data-testid="stDialog"] .scrava-confirm__eyebrow {{
                display: flex;
                align-items: center;
                gap: 7px;
                color: color-mix(in srgb, var(--scrava-confirm-primary) 82%, var(--scrava-confirm-text));
                font-size: 0.67rem;
                font-weight: 700;
                letter-spacing: 0.13em;
                text-transform: uppercase;
            }}

            div[data-testid="stDialog"] .scrava-confirm__eyebrow::before {{
                content: "";
                width: 6px;
                height: 6px;
                border-radius: 50%;
                background: var(--scrava-confirm-primary);
                box-shadow: 0 0 8px color-mix(in srgb, var(--scrava-confirm-primary) 90%, transparent);
            }}

            div[data-testid="stDialog"] .scrava-confirm__message {{
                margin: 0;
                font-size: 0.98rem;
                font-weight: 500;
                line-height: 1.45;
                color: color-mix(in srgb, var(--scrava-confirm-text) 88%, transparent);
                overflow-wrap: anywhere;
            }}

            div[data-testid="stDialog"] button[kind="secondary"],
            div[data-testid="stDialog"] button[kind="primary"] {{
                border-radius: 999px !important;
                font-weight: 600;
                letter-spacing: 0.02em;
                transition:
                    transform 0.15s ease,
                    box-shadow 0.15s ease,
                    background-color 0.15s ease,
                    border-color 0.15s ease;
            }}

            div[data-testid="stDialog"] button[kind="secondary"] {{
                border: 1px solid color-mix(in srgb, var(--scrava-confirm-text) 22%, transparent) !important;
                background-color: color-mix(in srgb, var(--scrava-confirm-text) 8%, transparent) !important;
                color: var(--scrava-confirm-text) !important;
            }}

            div[data-testid="stDialog"] button[kind="secondary"]:hover {{
                border-color: color-mix(in srgb, var(--scrava-confirm-text) 40%, transparent) !important;
                background-color: color-mix(in srgb, var(--scrava-confirm-text) 14%, transparent) !important;
                transform: translateY(-1px);
            }}

            div[data-testid="stDialog"] button[kind="primary"] {{
                border: 1px solid color-mix(in srgb, var(--scrava-confirm-primary) 72%, transparent) !important;
                box-shadow:
                    0 8px 22px color-mix(in srgb, var(--scrava-confirm-primary) 38%, transparent),
                    inset 0 1px 0 color-mix(in srgb, var(--scrava-confirm-text) 22%, transparent);
            }}

            div[data-testid="stDialog"] button[kind="primary"]:hover {{
                box-shadow:
                    0 10px 28px color-mix(in srgb, var(--scrava-confirm-primary) 48%, transparent),
                    inset 0 1px 0 color-mix(in srgb, var(--scrava-confirm-text) 28%, transparent);
                transform: translateY(-1px);
            }}

            div[data-testid="stDialog"] button:focus-visible {{
                outline: 2px solid color-mix(in srgb, var(--scrava-confirm-primary) 55%, transparent) !important;
                outline-offset: 2px;
            }}

            div[data-testid="stDialog"] button[aria-label="Close"],
            div[data-testid="stDialog"] section[role="dialog"] > button {{
                color: color-mix(in srgb, var(--scrava-confirm-text) 70%, transparent) !important;
                background-color: color-mix(in srgb, var(--scrava-confirm-text) 8%, transparent) !important;
                border-radius: 999px !important;
            }}

            @keyframes scrava-confirm-fade-in {{
                from {{ opacity: 0; }}
                to {{ opacity: 1; }}
            }}

            @keyframes scrava-confirm-card-in {{
                from {{ opacity: 0; transform: translateY(8px) scale(0.98); }}
                to {{ opacity: 1; transform: translateY(0) scale(1); }}
            }}

            @media (prefers-reduced-motion: reduce) {{
                div[data-testid="stDialog"],
                div.react-aria-ModalOverlay,
                div[data-testid="stDialog"] > div,
                div.react-aria-Modal {{
                    animation-duration: 0.01s;
                }}
            }}
            </style>
            """,
            unsafe_allow_html=True,
        )

    @property
    def is_open(self):
        """Indica si el dialogo quedo pendiente de mostrarse."""
        return bool(st.session_state.get(self._open_key, False))

    @property
    def answer(self):
        """Ultima respuesta obtenida en el run actual: True, False o None."""
        return self._result

    def open(self):
        """Deja el dialogo listo para mostrarse en la proxima llamada a `show()`."""
        st.session_state[self._open_key] = True
        return self

    def close(self):
        """Cancela un dialogo pendiente y descarta cualquier respuesta."""
        st.session_state[self._open_key] = False
        st.session_state.pop(self._answer_key, None)
        self._result = None
        return self

    def _render_dialog(self):
        @st.dialog(
            self.title,
            width=self.width,
            icon=self.icon,
            dismissible=self.dismissible,
        )
        def _dialog():
            message = html.escape(str(self.message)).replace("\n", "<br>")
            if message:
                st.markdown(
                    '<div class="scrava-confirm__body">'
                    '<span class="scrava-confirm__eyebrow">Confirmación</span>'
                    f'<p class="scrava-confirm__message">{message}</p>'
                    "</div>",
                    unsafe_allow_html=True,
                )

            col_no, col_yes = st.columns(2, gap="small")
            if col_no.button(
                self.no_text,
                key=f"{self.key}__no",
                width="stretch",
            ):
                st.session_state[self._answer_key] = False
                st.rerun()
            if col_yes.button(
                self.yes_text,
                key=f"{self.key}__yes",
                type="primary",
                width="stretch",
            ):
                st.session_state[self._answer_key] = True
                st.rerun()

        _dialog()

    def show(self):
        """
        Renderiza el dialogo (y el boton disparador, si se definio) y devuelve
        `True` cuando el usuario confirmo la accion.

        La respuesta se consume una sola vez: el run siguiente a la confirmacion
        recibe `True` y los posteriores reciben `False`.
        """
        if self.trigger_label:
            if st.button(
                self.trigger_label,
                key=f"{self.key}__trigger",
                type=self.trigger_type,
                width="stretch" if self.trigger_use_container_width else "content",
            ):
                self.open()

        answer = st.session_state.pop(self._answer_key, None)
        self._result = answer

        if st.session_state.pop(self._open_key, False):
            self._render_dialog()

        return answer is True

    def __call__(self):
        return self.show()
