"""Indicador de carga reutilizable para las paginas de Streamlit."""

import html

import streamlit as st


class LoadingSpinner:
    """
    Muestra un mensaje de carga con un spinner animado usando los colores del tema.

    El widget se renderiza al instanciarse. Devuelve una instancia que permite
    actualizar el texto, cambiar de estado o limpiar el indicador cuando termina
    la operacion.

    Ejemplo
    -------
    ```python
    from scrava_core.ui.widgets import LoadingSpinner

    loading = LoadingSpinner("Actualizando datos...")
    try:
        datos = actualizar_datos()
    except Exception:
        loading.empty()
        raise
    loading.empty()
    ```

    Tambien se puede usar como context manager:

    ```python
    with LoadingSpinner("Guardando..."):
        guardar_datos()
    ```

    Para procesos con etapas se pueden definir estados:

    ```python
    loading = LoadingSpinner(
        "Buscando informacion...",
        overlay=True,
        states=["Buscando", "Combinando", "Subiendo a base"],
    )
    try:
        datos = buscar_datos()
        loading.set_state("Combinando", "Combinando la informacion...")
        datos = combinar_datos(datos)
        loading.set_state("Subiendo a base", "Subiendo a la base...")
        subir_datos(datos)
    finally:
        loading.empty()
    ```
    """

    _SIZES = ("sm", "md", "lg")

    def __init__(self, text="Cargando...", size="md", overlay=False, states=None):
        if size not in self._SIZES:
            raise ValueError(
                f"Tamaño inválido: {size}. Valores permitidos: {', '.join(self._SIZES)}"
            )
        if isinstance(states, str):
            raise ValueError(
                "El parametro 'states' debe ser una lista de estados, por ejemplo "
                "['Buscando', 'Combinando', 'Subiendo a base']."
            )

        self.text = text
        self.size = size
        self.overlay = overlay
        self.states = [str(state) for state in states] if states else []
        self.step = 0
        self._placeholder = st.empty()

        self._inject_styles()
        self.show()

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
        st.markdown(
            """
            <style>
            .scrava-loading {
                display: flex;
                align-items: center;
                gap: 14px;
                padding: 16px 20px;
                margin-top: 10px;
                border: 1px solid color-mix(in srgb, var(--scrava-loading-primary) 36%, transparent);
                border-radius: 16px;
                background: linear-gradient(
                    135deg,
                    color-mix(in srgb, var(--scrava-loading-secondary) 94%, var(--scrava-loading-primary)),
                    var(--scrava-loading-secondary)
                );
                color: var(--scrava-loading-text);
                font-weight: 500;
                line-height: 1.25;
                box-shadow:
                    0 18px 55px color-mix(in srgb, var(--scrava-loading-background) 48%, transparent),
                    inset 0 1px 0 color-mix(in srgb, var(--scrava-loading-text) 10%, transparent);
                position: relative;
                overflow: hidden;
                isolation: isolate;
            }

            .scrava-loading::after {
                content: "";
                position: absolute;
                z-index: -1;
                width: 140px;
                height: 140px;
                right: -68px;
                top: -86px;
                border-radius: 50%;
                background: color-mix(in srgb, var(--scrava-loading-primary) 20%, transparent);
                filter: blur(22px);
                pointer-events: none;
            }

            .scrava-loading__spinner {
                width: 38px;
                height: 38px;
                flex: 0 0 38px;
                box-sizing: border-box;
                border: 3px solid color-mix(in srgb, var(--scrava-loading-primary) 17%, transparent);
                border-top-color: var(--scrava-loading-primary);
                border-right-color: color-mix(in srgb, var(--scrava-loading-primary) 58%, transparent);
                border-radius: 50%;
                position: relative;
                filter: drop-shadow(0 0 8px color-mix(in srgb, var(--scrava-loading-primary) 62%, transparent));
                animation: scrava-loading-spin 0.9s cubic-bezier(0.6, 0.1, 0.4, 0.9) infinite;
            }

            .scrava-loading__spinner::after {
                content: "";
                position: absolute;
                width: 7px;
                height: 7px;
                left: 50%;
                top: 50%;
                border-radius: 50%;
                background: var(--scrava-loading-primary);
                box-shadow: 0 0 12px color-mix(in srgb, var(--scrava-loading-primary) 85%, transparent);
                transform: translate(-50%, -50%);
                animation: scrava-loading-pulse 1.4s ease-in-out infinite;
            }

            .scrava-loading__content {
                display: flex;
                flex-direction: column;
                gap: 5px;
                min-width: 0;
            }

            .scrava-loading__eyebrow {
                display: flex;
                align-items: center;
                gap: 7px;
                color: color-mix(in srgb, var(--scrava-loading-primary) 82%, var(--scrava-loading-text));
                font-size: 0.67rem;
                font-weight: 700;
                letter-spacing: 0.13em;
                text-transform: uppercase;
            }

            .scrava-loading__status-dot {
                width: 6px;
                height: 6px;
                border-radius: 50%;
                background: var(--scrava-loading-primary);
                box-shadow: 0 0 8px color-mix(in srgb, var(--scrava-loading-primary) 90%, transparent);
                animation: scrava-loading-pulse 1.4s ease-in-out infinite;
            }

            .scrava-loading__text {
                font-size: 0.98rem;
                font-weight: 550;
                letter-spacing: 0.005em;
                overflow-wrap: anywhere;
            }

            .scrava-loading__steps {
                display: flex;
                flex-wrap: wrap;
                gap: 6px;
                margin-top: 3px;
            }

            .scrava-loading__step {
                display: inline-flex;
                align-items: center;
                gap: 4px;
                padding: 3px 9px;
                border: 1px solid transparent;
                border-radius: 999px;
                background: color-mix(in srgb, var(--scrava-loading-text) 8%, transparent);
                color: color-mix(in srgb, var(--scrava-loading-text) 55%, transparent);
                font-size: 0.68rem;
                font-weight: 600;
                letter-spacing: 0.02em;
                white-space: nowrap;
            }

            .scrava-loading__step--active {
                border-color: color-mix(in srgb, var(--scrava-loading-primary) 48%, transparent);
                background: color-mix(in srgb, var(--scrava-loading-primary) 16%, transparent);
                color: var(--scrava-loading-primary);
            }

            .scrava-loading__step--done {
                background: color-mix(in srgb, var(--scrava-loading-primary) 9%, transparent);
                color: color-mix(in srgb, var(--scrava-loading-primary) 82%, var(--scrava-loading-text));
            }

            .scrava-loading__step-check {
                font-size: 0.72rem;
                line-height: 1;
            }

            .scrava-loading__progress {
                position: absolute;
                left: 0;
                bottom: 0;
                height: 3px;
                max-width: 100%;
                border-radius: 999px;
                background: linear-gradient(
                    90deg,
                    color-mix(in srgb, var(--scrava-loading-primary) 70%, transparent),
                    var(--scrava-loading-primary)
                );
                box-shadow: 0 0 12px color-mix(in srgb, var(--scrava-loading-primary) 85%, transparent);
                transition: width 0.35s ease;
            }

            .scrava-loading--sm .scrava-loading__step {
                padding: 2px 7px;
                font-size: 0.62rem;
            }

            .scrava-loading--sm .scrava-loading__steps {
                gap: 4px;
            }

            .scrava-loading--sm {
                gap: 10px;
                padding: 10px 14px;
                font-size: 0.8rem;
            }

            .scrava-loading--sm .scrava-loading__spinner {
                width: 24px;
                height: 24px;
                flex-basis: 24px;
                border-width: 2px;
            }

            .scrava-loading--sm .scrava-loading__text {
                font-size: 0.85rem;
            }

            .scrava-loading--lg {
                gap: 18px;
                padding: 20px 24px;
                font-size: 1.05rem;
            }

            .scrava-loading--lg .scrava-loading__spinner {
                width: 48px;
                height: 48px;
                flex-basis: 48px;
                border-width: 4px;
            }

            .scrava-loading--lg .scrava-loading__text {
                font-size: 1.08rem;
            }

            @keyframes scrava-loading-spin {
                to { transform: rotate(360deg); }
            }

            @keyframes scrava-loading-pulse {
                0%, 100% { opacity: 0.55; transform: translate(-50%, -50%) scale(0.82); }
                50% { opacity: 1; transform: translate(-50%, -50%) scale(1.12); }
            }

            .scrava-loading-overlay {
                position: fixed;
                inset: 0;
                z-index: 2147483000;
                display: flex;
                align-items: center;
                justify-content: center;
                padding: 24px;
                background-color: color-mix(in srgb, var(--scrava-loading-background) 78%, transparent);
                backdrop-filter: blur(9px) saturate(120%);
                -webkit-backdrop-filter: blur(9px) saturate(120%);
                cursor: progress;
                animation: scrava-loading-fade-in 0.15s ease-out;
            }

            .scrava-loading-overlay .scrava-loading {
                margin-top: 0;
                width: min(500px, 90vw);
                min-height: 94px;
                box-shadow:
                    0 24px 80px color-mix(in srgb, var(--scrava-loading-background) 72%, transparent),
                    0 0 45px color-mix(in srgb, var(--scrava-loading-primary) 12%, transparent),
                    inset 0 1px 0 color-mix(in srgb, var(--scrava-loading-text) 12%, transparent);
                animation: scrava-loading-card-in 0.22s cubic-bezier(0.2, 0.8, 0.2, 1) both;
            }

            @keyframes scrava-loading-card-in {
                from { opacity: 0; transform: translateY(8px) scale(0.98); }
                to { opacity: 1; transform: translateY(0) scale(1); }
            }

            @keyframes scrava-loading-fade-in {
                from { opacity: 0; }
                to { opacity: 1; }
            }

            @media (prefers-reduced-motion: reduce) {
                .scrava-loading__spinner,
                .scrava-loading__spinner::after,
                .scrava-loading__status-dot,
                .scrava-loading-overlay,
                .scrava-loading-overlay .scrava-loading {
                    animation-duration: 2.5s;
                }
            }
            </style>
            """,
            unsafe_allow_html=True,
        )

    def _build_html(self):
        colors = self._theme_colors()
        style = (
            f"--scrava-loading-primary: {html.escape(colors['primary'])};"
            f"--scrava-loading-secondary: {html.escape(colors['secondary'])};"
            f"--scrava-loading-text: {html.escape(colors['text'])};"
            f"--scrava-loading-background: {html.escape(colors['background'])};"
        )
        size_class = "" if self.size == "md" else f" scrava-loading--{self.size}"

        eyebrow_text = "En proceso"
        steps_html = ""
        progress_html = ""

        if self.states:
            total_states = len(self.states)
            eyebrow_text = f"Paso {self.step + 1} de {total_states}"

            step_pills = []
            for index, state_label in enumerate(self.states):
                if index < self.step:
                    step_class = " scrava-loading__step--done"
                    check_html = '<span class="scrava-loading__step-check">✓</span>'
                elif index == self.step:
                    step_class = " scrava-loading__step--active"
                    check_html = ""
                else:
                    step_class = ""
                    check_html = ""
                step_pills.append(
                    f'<span class="scrava-loading__step{step_class}">'
                    f"{check_html}{html.escape(state_label)}"
                    "</span>"
                )
            steps_html = f'<span class="scrava-loading__steps">{"".join(step_pills)}</span>'

            progress_percent = round((self.step + 1) / total_states * 100, 2)
            progress_html = (
                f'<span class="scrava-loading__progress" style="width: {progress_percent}%;"></span>'
            )

        card_html = (
            f'<div class="scrava-loading{size_class}" style="{style}" role="status" aria-live="polite">'
            '<span class="scrava-loading__spinner" aria-hidden="true"></span>'
            '<span class="scrava-loading__content">'
            f'<span class="scrava-loading__eyebrow"><span class="scrava-loading__status-dot"></span>{eyebrow_text}</span>'
            f'<span class="scrava-loading__text">{html.escape(str(self.text))}</span>'
            f"{steps_html}"
            "</span>"
            f"{progress_html}"
            "</div>"
        )
        if not self.overlay:
            return card_html
        return (
            f'<div class="scrava-loading-overlay" style="{style}">'
            f"{card_html}"
            "</div>"
        )

    def _resolve_state_index(self, state):
        if isinstance(state, int) and not isinstance(state, bool):
            index = state
        else:
            target = str(state).strip().casefold()
            matches = [
                index
                for index, state_label in enumerate(self.states)
                if state_label.strip().casefold() == target
            ]
            index = matches[0] if matches else None

        if index is None or index < 0 or index >= len(self.states):
            available = ", ".join(self.states)
            raise ValueError(
                f"Estado inválido: {state}. Estados disponibles: {available}"
            )
        return index

    def set_state(self, state, text=None):
        """
        Cambia el estado actual del proceso y, opcionalmente, el mensaje.

        `state` puede ser el indice (0-based) o el nombre de uno de los estados
        definidos en `states`.
        """
        if not self.states:
            raise ValueError(
                "El spinner no fue creado con estados. "
                "Usa states=['Buscando', 'Combinando', 'Subiendo a base']."
            )
        self.step = self._resolve_state_index(state)
        if text is not None:
            self.text = text
        return self.show()

    def show(self, text=None):
        """Renderiza o actualiza el mensaje de carga."""
        if text is not None:
            self.text = text
        self._placeholder.markdown(self._build_html(), unsafe_allow_html=True)
        return self

    def update(self, text):
        """Alias de `show` para cambiar el texto mientras se muestra."""
        return self.show(text)

    def empty(self):
        """Oculta el indicador de carga."""
        self._placeholder.empty()
        return self

    def __call__(self, text=None):
        return self.show(text)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.empty()
        return False
