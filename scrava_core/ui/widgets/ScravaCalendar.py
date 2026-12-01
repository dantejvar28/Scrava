"""Calendario reutilizable para Streamlit, renderizado con un componente CCv2.

El componente vive en el DOM de la pagina (sin iframe). Su motor es JavaScript
vanilla (``calendar_assets/calendar.js``): dibuja los eventos que recibe de
Python y reporta gestos (movimientos, confirmaciones, clics, creaciones,
eliminaciones y cambios de rango). Python hace toda la expansion de recurrencias
y decide que guardar; el componente solo dibuja y reporta.

Contrato publico:

- ``ScravaCalendar(events, *, key, ...) -> CalendarResult``.
- ``CalendarResult.moved`` trae cada movimiento (arrastre o "Reprogramar").
  Para eventos ``kind == "once"`` se guarda de inmediato. Para series el
  componente muestra la barra de confirmacion: la pagina guarda la propuesta,
  pasa ``pending_confirmation`` en el proximo run y espera ``confirmed`` o
  ``cancelled``.
- Si la pagina no pudo aplicar un movimiento, debe incrementar
  ``revert_token``: el componente vuelve el evento a su lugar con animacion.

Las funciones puras (parseo de payloads, rangos, paleta, contraste y tema) son
de nivel de modulo para poder probarlas sin el runtime de Streamlit.
"""

from __future__ import annotations

import colorsys
import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import streamlit as st

__all__ = ["CalendarResult", "MovedEvent", "ScravaCalendar"]

DEFAULT_PRIMARY = "#ff4b4b"
DEFAULT_BACKGROUND = "#ffffff"
DEFAULT_SECONDARY_BACKGROUND = "#f0f2f6"
DEFAULT_TEXT = "#31333f"
DARK_BACKGROUND = "#0e1117"
DARK_SECONDARY_BACKGROUND = "#262730"
DARK_TEXT = "#fafafa"
LIGHT_DANGER = "#c2410c"
DARK_DANGER = "#fb923c"

MIN_CONTRAST = 4.5
MIN_CONTROL_CONTRAST = 3.0
PALETTE_SIZE = 8
EMPTY_MESSAGE = "No hay operaciones programadas en este período"

VIEWS = ("week", "month", "agenda")
_LEGACY_VIEWS = {"timeGridWeek": "week", "dayGridMonth": "month", "listWeek": "agenda", "list": "agenda"}

# Nombres de los disparadores que el componente puede emitir. Cada uno tiene su
# callback vacio para que el atributo exista en el resultado del componente.
_TRIGGERS = ("move", "confirm", "cancel", "click", "create", "delete", "range", "undo")

_ASSET_DIR = Path(__file__).resolve().parent / "calendar_assets"


def _asset(name: str) -> str:
    return (_ASSET_DIR / name).read_text(encoding="utf-8")


_CALENDAR_COMPONENT = st.components.v2.component(
    "scrava_calendar",
    html=_asset("calendar.html"),
    css=_asset("calendar.css"),
    js=_asset("calendar.js"),
)


def _noop() -> None:
    return None


@dataclass(frozen=True)
class MovedEvent:
    event_id: str
    series_id: str
    kind: str
    old_start: datetime
    new_start: datetime
    extended_props: dict


@dataclass(frozen=True)
class CalendarResult:
    view: str  # "week" | "month" | "agenda"
    range_start: datetime
    range_end: datetime
    moved: MovedEvent | None  # movimiento solicitado (once: guardar; series: proponer)
    clicked: dict | None  # keys: id, series_id, title, start
    confirmed: MovedEvent | None = None  # serie confirmada con "Aplicar a la serie"
    cancelled: bool = False  # serie cancelada con "Cancelar"
    create: datetime | None = None  # slot elegido para crear una tarea
    delete: str | None = None  # series_id a eliminar (solo source "scheduler")
    undo: bool = False  # Ctrl+Z dentro del componente


@dataclass(frozen=True)
class CalendarTheme:
    primary: str
    background: str
    secondary_background: str
    text: str
    dark: bool
    on_primary: str


# ---------------------------------------------------------------------------
# Colores
# ---------------------------------------------------------------------------


def _hex_to_rgb(color: str) -> tuple[float, float, float]:
    value = str(color).strip().lstrip("#")
    if len(value) == 3:
        value = "".join(char * 2 for char in value)
    if len(value) != 6 or any(char not in "0123456789abcdefABCDEF" for char in value):
        raise ValueError(f"Color no valido: {color!r}")
    return tuple(int(value[index:index + 2], 16) / 255 for index in (0, 2, 4))


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(min(1.0, max(0.0, channel)) * 255):02x}" for channel in rgb)


def _mix(color_a: str, color_b: str, weight_a: float) -> str:
    rgb_a = _hex_to_rgb(color_a)
    rgb_b = _hex_to_rgb(color_b)
    return _rgb_to_hex(tuple(a * weight_a + b * (1 - weight_a) for a, b in zip(rgb_a, rgb_b)))


def _brightness(color: str) -> float:
    red, green, blue = _hex_to_rgb(color)
    return 0.299 * red + 0.587 * green + 0.114 * blue


def _relative_luminance(color: str) -> float:
    def channel(value: float) -> float:
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(value) for value in _hex_to_rgb(color))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(color_a: str, color_b: str) -> float:
    """Relacion de contraste WCAG entre dos colores hex (1.0 a 21.0)."""
    lum_a, lum_b = sorted((_relative_luminance(color_a), _relative_luminance(color_b)), reverse=True)
    return (lum_a + 0.05) / (lum_b + 0.05)


def readable_text(background: str, preferred: str | None = None) -> str:
    """Devuelve ``preferred`` si cumple el contraste minimo; si no, negro o blanco.

    Negro o blanco siempre cumplen 4.5:1 sobre cualquier fondo, por lo que la
    funcion nunca devuelve un texto ilegible.
    """
    candidates = [c for c in (preferred, "#000000", "#ffffff") if c]
    for candidate in candidates:
        if contrast_ratio(candidate, background) >= MIN_CONTRAST:
            return candidate
    return max(candidates, key=lambda candidate: contrast_ratio(candidate, background))


def build_palette(primary: str, dark: bool) -> tuple[str, ...]:
    """Paleta de ``PALETTE_SIZE`` acentos repartidos por el matiz del color primario."""
    hue, _, saturation = colorsys.rgb_to_hls(*_hex_to_rgb(primary))
    saturation = max(saturation, 0.55)
    lightness = 0.62 if dark else 0.42
    return tuple(
        _rgb_to_hex(colorsys.hls_to_rgb((hue + index / PALETTE_SIZE) % 1.0, lightness, saturation))
        for index in range(PALETTE_SIZE)
    )


def group_accent(group: str | None, palette: tuple[str, ...]) -> str:
    """Color estable para un grupo. Usa md5 (no ``hash()``) para ser igual entre procesos."""
    digest = hashlib.md5(str(group or "").encode("utf-8")).hexdigest()
    return palette[int(digest, 16) % len(palette)]


def chip_colors(accent: str, theme: CalendarTheme) -> dict[str, str]:
    """Colores de un evento: fondo tintado, borde (barra de acento) y texto legible."""
    tint = 0.20 if theme.dark else 0.14
    chip_background = _mix(accent, theme.background, tint)
    return {
        "background": chip_background,
        "border": accent,
        "text": readable_text(chip_background, preferred=theme.text),
    }


def control_border(theme: CalendarTheme) -> str:
    """Borde de controles (botones, inputs): mezcla del texto con el fondo, >= 3:1."""
    return _mix(theme.text, theme.background, 0.55)


def make_theme(
    primary: str = DEFAULT_PRIMARY,
    background: str = DEFAULT_BACKGROUND,
    secondary_background: str = DEFAULT_SECONDARY_BACKGROUND,
    text: str = DEFAULT_TEXT,
    dark: bool | None = None,
) -> CalendarTheme:
    if dark is None:
        dark = _brightness(background) < 0.5
    return CalendarTheme(
        primary=primary,
        background=background,
        secondary_background=secondary_background,
        text=text,
        dark=dark,
        on_primary=readable_text(primary, preferred=background),
    )


def theme_tokens(theme: CalendarTheme) -> dict[str, Any]:
    """Tokens que el componente aplica como variables CSS en su raiz."""
    return {
        "bg": theme.background,
        "fg": theme.text,
        "raised": theme.secondary_background,
        "accent": theme.primary,
        "on_accent": theme.on_primary,
        "danger": DARK_DANGER if theme.dark else LIGHT_DANGER,
        "control": control_border(theme),
        "dark": theme.dark,
    }


def _safe_color(value: Any, fallback: str) -> str:
    if isinstance(value, str):
        try:
            _hex_to_rgb(value)
            return value.strip()
        except ValueError:
            pass
    return fallback


def read_theme() -> CalendarTheme:
    """Lee el tema activo de Streamlit con los mismos fallbacks que ``Kpicard``."""
    try:
        theme_type = getattr(getattr(st.context, "theme", None), "type", None)
    except Exception:  # pragma: no cover - st.context may be unavailable outside a run
        theme_type = None

    background_option = st.get_option("theme.backgroundColor")
    background_option_ok = isinstance(background_option, str) and bool(background_option)
    dark = theme_type == "dark" if theme_type in ("light", "dark") else None
    if dark and not background_option_ok:
        fallback_background, fallback_secondary, fallback_text = DARK_BACKGROUND, DARK_SECONDARY_BACKGROUND, DARK_TEXT
    else:
        fallback_background, fallback_secondary, fallback_text = (
            DEFAULT_BACKGROUND,
            DEFAULT_SECONDARY_BACKGROUND,
            DEFAULT_TEXT,
        )

    return make_theme(
        primary=_safe_color(st.get_option("theme.primaryColor"), DEFAULT_PRIMARY),
        background=_safe_color(background_option, fallback_background),
        secondary_background=_safe_color(
            st.get_option("theme.secondaryBackgroundColor"), fallback_secondary
        ),
        text=_safe_color(st.get_option("theme.textColor"), fallback_text),
        dark=dark,
    )


# ---------------------------------------------------------------------------
# Fechas y rangos
# ---------------------------------------------------------------------------


def parse_fc_datetime(value: Any) -> datetime:
    """Convierte un ISO a datetime naive en hora local.

    Los valores con zona (sufijo ``Z`` o offset) se convierten a la hora local
    del servidor; los naive se devuelven tal cual.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time())
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _iso(value: Any) -> str:
    """ISO naive en hora local, el formato que el componente interpreta como local."""
    try:
        return parse_fc_datetime(value).isoformat()
    except (TypeError, ValueError):
        return str(value)


def normalize_view(view: Any) -> str:
    """Acepta "week", "month", "agenda" o nombres antiguos; otro valor cae en "month"."""
    if view in VIEWS:
        return view
    return _LEGACY_VIEWS.get(view, "month")


def default_range(view: str, today: date) -> tuple[datetime, datetime]:
    """Rango aproximado del periodo que contiene ``today``, usado hasta que el cliente informa."""
    if normalize_view(view) == "month":
        first = today.replace(day=1)
        following = (first + timedelta(days=32)).replace(day=1)
        return datetime.combine(first, time()), datetime.combine(following, time())
    monday = today - timedelta(days=today.weekday())
    return datetime.combine(monday, time()), datetime.combine(monday + timedelta(days=7), time())


# ---------------------------------------------------------------------------
# Payloads del componente (disparadores)
# ---------------------------------------------------------------------------


def _props(event: dict) -> dict:
    props = event.get("extendedProps")
    return props if isinstance(props, dict) else {}


def parse_move_payload(payload: Any, *, now: datetime | None = None) -> MovedEvent | None:
    """Convierte el disparador ``move``/``confirm`` en ``MovedEvent``.

    Devuelve ``None`` si el payload no esta completo o si el nuevo inicio ya
    paso (``new_start < now``): el movimiento se ignora.
    """
    if not isinstance(payload, dict):
        return None
    event_id = payload.get("event_id")
    old_start = payload.get("old_start")
    new_start = payload.get("new_start")
    if not event_id or not old_start or not new_start:
        return None
    props = payload.get("extended_props")
    props = dict(props) if isinstance(props, dict) else {}
    moved = MovedEvent(
        event_id=str(event_id),
        series_id=str(payload.get("series_id") or props.get("series_id") or ""),
        kind=str(payload.get("kind") or props.get("kind") or ""),
        old_start=parse_fc_datetime(old_start),
        new_start=parse_fc_datetime(new_start),
        extended_props=props,
    )
    if moved.new_start < (now or datetime.now()):
        return None
    return moved


def parse_clicked_payload(payload: Any) -> dict | None:
    """Convierte el disparador ``click`` en ``{id, series_id, title, start}``."""
    if not isinstance(payload, dict) or not payload.get("id") or not payload.get("start"):
        return None
    return {
        "id": str(payload["id"]),
        "series_id": str(payload.get("series_id") or ""),
        "title": str(payload.get("title") or ""),
        "start": parse_fc_datetime(payload["start"]),
    }


def parse_create_payload(payload: Any) -> datetime | None:
    """Convierte el disparador ``create`` (``{"start": iso}``) en datetime."""
    value = payload.get("start") if isinstance(payload, dict) else payload
    if not value:
        return None
    try:
        return parse_fc_datetime(value)
    except (TypeError, ValueError):
        return None


def parse_delete_payload(payload: Any) -> str | None:
    """Devuelve el ``series_id`` del disparador ``delete``."""
    if isinstance(payload, dict):
        value = payload.get("series_id") or payload.get("event_id")
    else:
        value = payload
    return str(value) if value else None


def parse_range_payload(payload: Any) -> tuple[str, datetime, datetime] | None:
    """Extrae (view, inicio, fin) del disparador ``range``."""
    if not isinstance(payload, dict) or not payload.get("start") or not payload.get("end"):
        return None
    return normalize_view(payload.get("view")), parse_fc_datetime(payload["start"]), parse_fc_datetime(payload["end"])


def _read(raw: Any, name: str) -> Any:
    """Lee un disparador del resultado del componente (objeto o dict)."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw.get(name)
    return getattr(raw, name, None)


# ---------------------------------------------------------------------------
# Eventos
# ---------------------------------------------------------------------------


def prepare_events(events: list[dict], theme: CalendarTheme, *, editable: bool = True) -> list[dict]:
    """Copia los eventos con colores por grupo, inicio en ISO local y editabilidad. No muta la entrada."""
    palette = build_palette(theme.primary, theme.dark)
    prepared: list[dict] = []
    for event in events or []:
        props = dict(_props(event))
        colors = chip_colors(group_accent(props.get("group"), palette), theme)
        is_editable = bool(editable and event.get("editable", True))
        prepared.append(
            {
                **event,
                "start": _iso(event.get("start")),
                "editable": is_editable,
                "extendedProps": props,
                "backgroundColor": colors["background"],
                "borderColor": colors["border"],
                "textColor": colors["text"],
            }
        )
    return prepared


def _group_list(events: list[dict], theme: CalendarTheme) -> list[dict]:
    palette = build_palette(theme.primary, theme.dark)
    groups = sorted({str(_props(event).get("group") or "") for event in events or []})
    return [{"name": group, "color": group_accent(group, palette)} for group in groups]


# ---------------------------------------------------------------------------
# Componente
# ---------------------------------------------------------------------------


def ScravaCalendar(
    events: list[dict],
    *,
    key: str,
    view: str = "month",
    editable: bool = True,
    legend: bool = True,
    height: int | None = None,
    empty_message: str = EMPTY_MESSAGE,
    refresh: int = 0,  # deprecado: se acepta y se ignora
    pending_confirmation: str | None = None,
    revert_token: int = 0,
) -> CalendarResult:
    """Renderiza el calendario y devuelve gestos, clics y rango visible.

    ``view`` solo aplica la primera vez; despues se recuerda la ultima vista y
    el ultimo rango en ``st.session_state``. Cada gesto llega una sola vez: los
    disparadores de CCv2 solo viven durante el run que los produjo.

    ``pending_confirmation`` es el texto de la barra de confirmacion de una
    serie. ``revert_token`` debe cambiar cuando la pagina no pudo aplicar un
    movimiento: el componente lo anima de vuelta a su posicion.
    """
    del refresh  # compatibilidad: el componente ya no usa iframes ni keys derivadas
    if not key:
        raise ValueError("ScravaCalendar requiere un key unico")

    session = st.session_state
    view_name = normalize_view(session.get(f"{key}_view") or view)
    stored_range = session.get(f"{key}_range")
    if stored_range:
        range_start, range_end = stored_range
    else:
        range_start, range_end = default_range(view_name, date.today())

    theme = read_theme()
    prepared = prepare_events(events, theme, editable=editable)
    payload = {
        # Argumento `view` de la pagina: el componente solo lo aplica cuando cambia.
        # La vista elegida por el usuario va en known_range.view (solo al montar).
        "view": normalize_view(view),
        "known_range": {
            "view": view_name,
            "start": range_start.isoformat(),
            "end": range_end.isoformat(),
        },
        "events": prepared,
        "groups": _group_list(events, theme),
        "editable": bool(editable),
        "legend": bool(legend),
        "emptyMessage": empty_message,
        "now": datetime.now().replace(microsecond=0).isoformat(),
        "theme": theme_tokens(theme),
        "pending_confirmation": pending_confirmation,
        "revert_token": int(revert_token or 0),
    }

    callbacks = {f"on_{name}_change": _noop for name in _TRIGGERS}
    raw = _CALENDAR_COMPONENT(key=key, data=payload, height=height or "content", **callbacks)

    range_info = parse_range_payload(_read(raw, "range"))
    if range_info is not None:
        view_name, range_start, range_end = range_info
        session[f"{key}_view"] = view_name
        session[f"{key}_range"] = (range_start, range_end)

    now = datetime.now()
    moved = parse_move_payload(_read(raw, "move"), now=now)
    confirmed = parse_move_payload(_read(raw, "confirm"), now=now)
    cancel_payload = _read(raw, "cancel")

    return CalendarResult(
        view=view_name,
        range_start=range_start,
        range_end=range_end,
        moved=moved,
        clicked=parse_clicked_payload(_read(raw, "click")),
        confirmed=confirmed,
        cancelled=bool(cancel_payload),
        create=parse_create_payload(_read(raw, "create")),
        delete=parse_delete_payload(_read(raw, "delete")),
        undo=bool(_read(raw, "undo")),
    )
