import streamlit as st

class Kpicard:
    def __init__(self, title, value, delta=None, delta_color="normal", help_text=None, badge=None, badge_color="neutral"):
        self.title = title
        self.value = value
        self.delta = delta
        self.delta_color = delta_color
        self.help_text = help_text
        self.badge = badge
        self.badge_color = badge_color

        self._inject_styles()
        self.show()

    @classmethod
    def _inject_styles(cls):
        theme_colors = {
            "primary": st.get_option("theme.primaryColor") or "#ff4b4b",
            "background": st.get_option("theme.backgroundColor") or "#ffffff",
            "secondary_background": st.get_option("theme.secondaryBackgroundColor") or "#f5f5f5",
            "text": st.get_option("theme.textColor") or "#31333f",
        }

        styles = """
            <style>
            /* Streamlit stacks columns as flex items but doesn't stretch their content by
               default; force it so every kpi-card in a row shares the same height even when
               only some cards have a delta/help_text. Covers both old and new Streamlit DOM. */
            div[data-testid="stHorizontalBlock"] {
                align-items: stretch;
            }
            div[data-testid="stHorizontalBlock"] div[data-testid="column"],
            div[data-testid="stHorizontalBlock"] div[data-testid="stColumn"] {
                display: flex;
            }
            div[data-testid="stHorizontalBlock"] div[data-testid="column"] > div,
            div[data-testid="stHorizontalBlock"] div[data-testid="stColumn"] > div {
                display: flex;
                flex: 1;
            }
            .kpi-card {
                box-sizing: border-box;
                min-height: 100px;
                height: 100%;
                overflow: hidden;

                display: flex;
                flex-direction: column;

                background-color: var(--kpi-secondary-background);
                background: linear-gradient(
                    120deg,
                    color-mix(in srgb, var(--kpi-primary) 16%, var(--kpi-secondary-background)),
                    color-mix(in srgb, var(--kpi-background) 78%, var(--kpi-primary)),
                    color-mix(in srgb, var(--kpi-primary) 11%, var(--kpi-secondary-background))
                );

                background-size: 300% 300%;
                background-position: 0% 50%;

                backdrop-filter: blur(10px);

                border: 1px solid color-mix(in srgb, var(--kpi-primary) 42%, transparent);
                border-radius: 16px;

                padding: 10px 12px;

                box-shadow: 0 4px 16px color-mix(in srgb, var(--kpi-text) 12%, transparent);

                transition: transform 0.15s ease, box-shadow 0.15s ease;

                animation: kpi-gradient-shift 8s ease infinite;
                
                margin: 10px;
            }
            .kpi-card:hover {
                transform: translateY(-2px);
                box-shadow: 0 8px 24px color-mix(in srgb, var(--kpi-primary) 22%, transparent);
                animation-duration: 3s;
            }
            .kpi-header {
                width: 100%;
                display: flex;
                align-items: center;
                justify-content: center;
                position: relative;

                /* Reserva siempre el mismo espacio */
                height: 2.5rem;
                min-height: 2.5rem;
            }
            .kpi-title {
                width: 100%;
                max-width: 100%;
                /* Fixed type scale (only reacts to viewport width, not to card/column width or
                   text length) so every kpi-card shows the same title size, no matter its content. */
                font-size: clamp(0.72rem, 0.95vw, 0.82rem);
                font-weight: 600;
                color: var(--kpi-primary);
                text-transform: uppercase;
                letter-spacing: 0.04em;

                margin: 0;

                line-height: clamp(1rem, 1.3vw, 1.2rem);

                display: flex;
                align-items: center;
                justify-content: center;
                text-align: center;
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
                overflow-wrap: normal;
                word-break: normal;
            }
            .kpi-badge {
                position: absolute;
                right: 0;
                top: 50%;
                transform: translateY(-50%);

                font-size: 1.5rem;
                font-weight: 700;
                padding: 2px 10px;
                border-radius: 999px;
                white-space: nowrap;
            }
            .kpi-badge.positive {
                color: var(--kpi-primary);
                background: color-mix(in srgb, var(--kpi-primary) 18%, transparent);
            }
            .kpi-badge.negative {
                color: var(--kpi-text);
                background: color-mix(in srgb, var(--kpi-text) 16%, transparent);
            }
            .kpi-badge.neutral {
                color: color-mix(in srgb, var(--kpi-text) 90%, transparent);
                background: color-mix(in srgb, var(--kpi-text) 25%, transparent);
            }
            .kpi-card .kpi-value {
                display: block;

                width: 100%;
                max-width: 100%;
                /* Fixed type scale, same as .kpi-title: identical size across every card,
                   long values are truncated with an ellipsis instead of shrinking the font. */
                font-size: clamp(1.7rem, 2.1vw, 2.1rem) !important;
                font-weight: 800;

                color: var(--kpi-text);

                margin: 0;

                line-height: clamp(2rem, 2.5vw, 2.5rem);
                min-height: 2.75rem;
                text-align: center;

                font-variant-numeric: tabular-nums;
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
            }
            .kpi-delta {
                display: inline-flex;
                align-items: center;
                gap: 4px;
                font-size: 0.85rem;
                font-weight: 600;
                margin-top: 8px;
                padding: 2px 8px;
                border-radius: 999px;
            }
            .kpi-delta.positive {
                color: var(--kpi-primary);
                background: color-mix(in srgb, var(--kpi-primary) 14%, transparent);
            }
            .kpi-delta.negative {
                color: var(--kpi-text);
                background: color-mix(in srgb, var(--kpi-text) 16%, transparent);
            }
            .kpi-delta.neutral {
                color: color-mix(in srgb, var(--kpi-text) 62%, transparent);
                background: color-mix(in srgb, var(--kpi-text) 10%, transparent);
            }
            .kpi-help {
                display: block;
                margin-top: 8px;
                font-size: 0.75rem;
                color: color-mix(in srgb, var(--kpi-text) 55%, var(--kpi-secondary-background));
            }
            @keyframes kpi-gradient-shift {
                0% { background-position: 0% 50%; }
                50% { background-position: 100% 50%; }
                100% { background-position: 0% 50%; }
            }
            </style>
            """
        styles = styles.replace("<style>", f"""<style>
            :root {{
                --kpi-primary: {theme_colors['primary']};
                --kpi-background: {theme_colors['background']};
                --kpi-secondary-background: {theme_colors['secondary_background']};
                --kpi-text: {theme_colors['text']};
            }}""", 1)
        st.markdown(styles, unsafe_allow_html=True)

    def _delta_class(self):
        if self.delta is None:
            return "neutral"
        delta_str = str(self.delta).strip()
        if delta_str.startswith("-"):
            return "negative"
        if delta_str.startswith("+") or delta_str[0].isdigit():
            return "positive"
        return "neutral"

    def _delta_arrow(self, css_class):
        return {"positive": "▲", "negative": "▼", "neutral": "•"}[css_class]

    def show(self):
        delta_html = ""
        if self.delta is not None:
            css_class = self._delta_class()
            arrow = self._delta_arrow(css_class)
            delta_html = f'<span class="kpi-delta {css_class}">{arrow} {self.delta}</span>'

        help_html = f'<small class="kpi-help">{self.help_text}</small>' if self.help_text else ""

        badge_html = f'<span class="kpi-badge {self.badge_color}">{self.badge}</span>' if self.badge is not None else ""

        # single-line HTML: indented multi-line blocks with blank placeholder lines get
        # misread by Streamlit's markdown parser as a code block when a slot (badge/delta/help) is empty
        card_html = (
            '<div class="kpi-card">'
            f'<div class="kpi-header"><p class="kpi-title">{self.title}</p>{badge_html}</div>'
            f'<p class="kpi-value">{self.value}</p>'
            f'{delta_html}{help_html}'
            '</div>'
        )
        st.markdown(card_html, unsafe_allow_html=True)