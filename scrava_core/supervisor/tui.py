import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence

from rich.segment import Segment
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.selection import Selection
from textual.strip import Strip
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    OptionList,
    RichLog,
    SelectionList,
    Static,
)
from textual.widgets.option_list import Option

from scrava_core import updates
from scrava_core.supervisor import process_supervisor as supervisor


ACCENT = "#58a6ff"
MUTED = "#6e7681"
TEXT = "#c9d1d9"
OK = "#3fb950"
BAD = "#f85149"

LOG_POLL_INTERVAL = 0.5
MIN_REFRESH = 0.5
MAX_REFRESH = 20.0
MAX_LOG_LINES = 4000

STATUS_STYLES = {"RUNNING": f"bold {OK}", "STOPPED": f"bold {BAD}"}


class SelectableRichLog(RichLog):
    """RichLog con seleccion de texto con el mouse."""

    ALLOW_SELECT = True

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        text = "\n".join(line.text for line in self.lines)
        return selection.extract(text), "\n"

    def selection_updated(self, selection: Selection | None) -> None:
        self._line_cache.clear()
        self.refresh()

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        scroll_x, scroll_y = self.scroll_offset
        selection = self.text_selection

        if selection is not None:
            span = selection.get_span(scroll_y + y)
            if span is not None:
                start, end = span
                if end == -1:
                    end = strip.cell_length
                start = max(0, start - scroll_x)
                end = max(0, end - scroll_x)
                if start < end and start < strip.cell_length:
                    end = min(end, strip.cell_length)
                    selection_style = self.screen.get_component_rich_style(
                        "screen--selection", partial=True
                    )
                    selected = strip.crop(start, end)
                    selected = Strip(
                        Segment.apply_style(
                            selected._segments, post_style=selection_style
                        ),
                        selected.cell_length,
                    )
                    strip = Strip.join(
                        [strip.crop(0, start), selected, strip.crop(end)]
                    )

        return strip.apply_meta({"offset": (scroll_x, scroll_y + y)})


def _copy_with_command(command: list[str], text: str) -> bool:
    try:
        completed = subprocess.run(
            command,
            input=text,
            text=True,
            timeout=5,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _copy_windows_clipboard(text: str) -> bool:
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:  # noqa: BLE001
        return False

    cf_unicodetext = 13
    gmem_moveable = 0x0002

    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL

    for _ in range(5):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(gmem_moveable, len(data))
        if not handle:
            return False
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            return False
        try:
            ctypes.memmove(pointer, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(cf_unicodetext, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _copy_to_native_clipboard(text: str) -> bool:
    """Copia al portapapeles del sistema sin depender de OSC 52."""
    if os.name == "nt":
        return _copy_windows_clipboard(text)
    if sys.platform == "darwin":
        return _copy_with_command(["pbcopy"], text)

    for command in (
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
    ):
        if shutil.which(command[0]) and _copy_with_command(command, text):
            return True
    return False


def _health_style(health: str, status: str) -> str:
    if status != "RUNNING" or health == "DOWN":
        return BAD
    if health.startswith("HTTP FAIL"):
        return BAD
    if health.startswith("HTTP"):
        return OK
    return "#7ee787"


def _format_uptime(started_at: str) -> str:
    try:
        started = time.mktime(time.strptime(str(started_at), "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError):
        return "-"

    seconds = max(0, int(time.time() - started))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(self, message: str, confirm_label: str = "Confirmar") -> None:
        super().__init__()
        self.message = message
        self.confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self.message, id="confirm-message")
            with Horizontal(id="confirm-buttons"):
                yield Button("Cancelar", id="cancel")
                yield Button(self.confirm_label, id="confirm", variant="error")
        yield Footer()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm")

    def action_cancel(self) -> None:
        self.dismiss(False)


HELP_TEXT = """[b #58a6ff]Navegacion[/]
flechas       mover seleccion entre servicios
enter / l     abrir logs del servicio seleccionado
/             ir al prompt de comandos
esc           volver a la tabla
?             esta ayuda

[b #58a6ff]Acciones[/]
s             iniciar servicio seleccionado
x             detener servicio seleccionado
r             reiniciar servicio seleccionado
l             ver logs del servicio seleccionado
f             alternar seguir logs (follow)
c             copiar logs (o la selección) al portapapeles
u             actualizar componentes seleccionados
shift+r       refrescar estado ahora
+ / -         ajustar intervalo de refresco

[b #58a6ff]Salida[/]
q             salir (los servicios siguen corriendo)
shift+q       detener todos los servicios y salir

[b #58a6ff]Comandos del prompt[/]
start|stop|restart <servicio|indice|all>
logs <servicio|indice> [lineas]
follow <servicio|indice>
select <servicio|indice>
updates | update | u
status | refresh | config | watch <segundos> | quit
"""


class HelpScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,enter,q,question_mark", "close", "Cerrar")]

    def compose(self) -> ComposeResult:
        with Vertical(id="help-dialog"):
            yield Static(HELP_TEXT, id="help-text")
            yield Static("esc / enter para cerrar", id="help-hint")
        yield Footer()

    def action_close(self) -> None:
        self.dismiss(None)


class UpdateScreen(ModalScreen[list[str] | None]):
    """Select which deployment components to update."""

    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(self, components: tuple[updates.UpdateComponent, ...]) -> None:
        super().__init__()
        self.components = components

    def compose(self) -> ComposeResult:
        options = [("Todo", "all", False)]
        options.extend(
            (component.label, component.id, False)
            for component in self.components
        )
        with Vertical(id="update-dialog"):
            yield Static("Actualizaciones disponibles", id="update-title")
            yield Static(
                "Seleccioná los componentes a actualizar. 'Todo' ejecuta todos "
                "los comandos declarados en [updates].",
                id="update-hint",
            )
            yield SelectionList(*options, id="update-list")
            with Horizontal(id="update-buttons"):
                yield Button("Actualizar", id="update-run", variant="primary")
                yield Button("Cancelar", id="update-cancel")
            yield Static(
                "Los comandos se ejecutan en el deployment. Podés revisarlos en "
                "config/scrava.toml.",
                id="update-note",
            )
        yield Footer()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "update-run":
            selected = list(self.query_one("#update-list", SelectionList).selected)
            if not selected:
                self.notify("Seleccioná al menos un componente.", severity="warning")
                return
            self.dismiss(selected)
            return
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


def _build_ref_plan(
    components: Sequence[updates.UpdateComponent],
    available: Mapping[str, Sequence[str]] | None = None,
) -> tuple[list[tuple[updates.UpdateComponent, list[str]]], dict[str, str]]:
    """Split components into ref pickers and refs chosen without asking.

    A component with selectable refs needs the picker. A component without refs
    falls back to its ``default_ref`` when declared and is skipped otherwise.
    """
    listed = available or {}
    pickers: list[tuple[updates.UpdateComponent, list[str]]] = []
    preset: dict[str, str] = {}
    for component in components:
        refs: list[str] = []
        for ref in listed.get(component.id) or ():
            try:
                ref = updates.validate_ref(ref)
            except updates.UpdateError:
                continue
            if ref not in refs:
                refs.append(ref)
        if refs:
            pickers.append((component, refs))
            continue
        if component.default_ref:
            preset[component.id] = component.default_ref
    return pickers, preset


class RefScreen(ModalScreen[str | None]):
    """Choose the branch or tag used to update one component."""

    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(
        self, component: updates.UpdateComponent, refs: Sequence[str]
    ) -> None:
        super().__init__()
        self.component = component
        self.refs = list(refs)

    def compose(self) -> ComposeResult:
        with Vertical(id="ref-dialog"):
            yield Static(
                f"Rama / tag para {self.component.label}", id="ref-title"
            )
            if self.component.description:
                yield Static(self.component.description, id="ref-hint")
            yield OptionList(
                *(
                    Option(ref, id=f"ref-{index}")
                    for index, ref in enumerate(self.refs)
                ),
                id="ref-list",
            )
            with Horizontal(id="ref-buttons"):
                yield Button("Continuar", id="ref-continue", variant="primary")
                yield Button("Cancelar", id="ref-cancel")
            yield Static(
                "Se actualiza con la rama o tag elegido. Escape cancela toda la "
                "actualización.",
                id="ref-note",
            )
        yield Footer()

    def on_mount(self) -> None:
        options = self.query_one("#ref-list", OptionList)
        default = self.component.default_ref
        options.highlighted = self.refs.index(default) if default in self.refs else 0
        options.focus()

    def selected_ref(self) -> str | None:
        options = self.query_one("#ref-list", OptionList)
        index = options.highlighted
        if index is None or not 0 <= index < len(self.refs):
            return None
        return self.refs[index]

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        event.stop()
        self.dismiss(self.refs[event.option_index])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ref-continue":
            ref = self.selected_ref()
            if ref is None:
                self.notify("Elegí una rama o tag.", severity="warning")
                return
            self.dismiss(ref)
            return
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class AdminTUI(App):
    CSS_PATH = "tui.tcss"
    TITLE = "Scrava Admin"
    SUB_TITLE = "supervisor de procesos"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS = [
        Binding("s", "start_service", "Iniciar"),
        Binding("x", "stop_service", "Detener"),
        Binding("r", "restart_service", "Reiniciar"),
        Binding("l", "show_logs", "Logs"),
        Binding("f", "toggle_follow", "Follow"),
        Binding("c", "copy_logs", "Copiar logs"),
        Binding(
            "slash",
            "focus_prompt",
            "Comando",
            key_display="/",
            priority=True,
        ),
        Binding(
            "divide",
            "focus_prompt",
            "Comando",
            show=False,
            priority=True,
        ),
        Binding("question_mark", "help", "Ayuda"),
        Binding("u", "show_updates", "Actualizar"),
        Binding("shift+r", "refresh_now", "Refrescar", show=False),
        Binding("q", "quit_app", "Salir"),
        Binding("Q", "shutdown_all", "Detener todo"),
        Binding("+", "faster", "Mas rapido", show=False),
        Binding("-", "slower", "Mas lento", show=False),
        Binding("escape", "focus_table", "Tabla", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.config = supervisor.load_config()
        self.state = supervisor.load_state()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._log_cancel = threading.Event()
        self._log_service: str | None = None
        self._log_following = False
        self._log_lines: list[str] = []
        self._service_order: list[str] = []
        self._rows: list[dict] = []
        self._columns: list = []
        self._refresh_interval = 2.0
        self._updates_running = False
        self._update_catalog: dict[str, updates.UpdateComponent] = {}
        self._update_selection: list[str] = []
        self._pending_ref_components: list[updates.UpdateComponent] = []
        self._pending_ref_options: dict[str, list[str]] = {}
        self._available_refs: dict[str, list[str]] = {}
        self._chosen_refs: dict[str, str] = {}

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            with Vertical(id="main"):
                yield DataTable(id="services", cursor_type="row", zebra_stripes=True)
                with Vertical(id="logs-frame"):
                    yield SelectableRichLog(id="logs", max_lines=MAX_LOG_LINES, wrap=True, markup=False, min_width=1)
            with Vertical(id="side"):
                yield Static(id="detail")
                with Vertical(id="activity-frame"):
                    yield SelectableRichLog(
                        id="activity", max_lines=500, wrap=True, markup=False, highlight=False, min_width=1
                    )
        yield Input(
            placeholder="start | stop | restart | logs | follow <servicio|indice|all>",
            id="prompt",
        )
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#services", DataTable)
        self._columns = [
            table.add_column("SERVICIO", width=18),
            table.add_column("ESTADO", width=8),
            table.add_column("SALUD", width=11),
            table.add_column("PID", width=7),
            table.add_column("UPTIME", width=9),
        ]
        table.focus()
        self._activity("Monitor iniciado. ? para ayuda.", MUTED)
        self._activity(f"Refresco cada {self._refresh_interval:.1f}s", MUTED)
        self._render_detail([])
        threading.Thread(target=self._status_loop, daemon=True).start()

    def on_unmount(self) -> None:
        self._stop_event.set()
        self._log_cancel.set()

    def _ui(self, callback, *args) -> None:
        try:
            self.call_from_thread(callback, *args)
        except RuntimeError:
            pass

    def _status_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                with self._lock:
                    rows = supervisor.list_service_status(self.config, self.state, persist_fix=True)
                    supervisor.save_state(self.state)
                self._ui(self._apply_rows, rows)
            except Exception as exc:
                self._ui(self._activity, f"Error de refresco: {exc}", BAD)
            self._stop_event.wait(self._refresh_interval)

    def _activity(self, message: str, style: str = TEXT) -> None:
        self.query_one("#activity", SelectableRichLog).write(Text(str(message), style=style))

    def _apply_rows(self, rows: list[dict]) -> None:
        table = self.query_one("#services", DataTable)
        previous = self.selected_service()
        desired = [row["service"] for row in rows]
        present = {key.value: key for key in table.rows}

        for name, key in present.items():
            if name not in desired:
                table.remove_row(key)

        for row in rows:
            values = self._row_cells(row)
            key = present.get(row["service"])
            if key is None:
                table.add_row(*values, key=row["service"])
            else:
                for column_key, value in zip(self._columns, values):
                    table.update_cell(key, column_key, value)

        self._service_order = desired
        self._rows = rows

        if previous in desired:
            table.move_cursor(row=desired.index(previous), scroll=False)

        self._render_detail(rows)

    def _row_cells(self, row: dict) -> list[Text]:
        status = str(row.get("status", "-"))
        health = str(row.get("health", "-"))
        pid = row.get("pid")
        return [
            Text(str(row["service"]), style=f"bold {TEXT}"),
            Text(status, style=STATUS_STYLES.get(status, TEXT)),
            Text(health, style=_health_style(health, status)),
            Text(str(pid) if pid is not None else "-", style=MUTED),
            Text(_format_uptime(row.get("started_at", "-")), style=MUTED),
        ]

    def _render_detail(self, rows: list[dict]) -> None:
        detail = self.query_one("#detail", Static)
        service = self.selected_service()
        row = next((item for item in rows if item["service"] == service), None)

        text = Text()
        if row is None:
            text.append("Sin servicio seleccionado", style=f"italic {MUTED}")
            detail.update(text)
            return

        status = str(row.get("status", "-"))
        health = str(row.get("health", "-"))
        text.append(f"{row['service']}\n", style=f"bold {ACCENT}")
        for label, value, style in (
            ("Estado ", status, STATUS_STYLES.get(status, TEXT)),
            ("Salud  ", health, _health_style(health, status)),
            ("PID    ", str(row["pid"]) if row.get("pid") is not None else "-", TEXT),
            ("Inicio ", str(row.get("started_at", "-")), TEXT),
            ("Uptime ", _format_uptime(row.get("started_at", "-")), TEXT),
        ):
            text.append(label, style=MUTED)
            text.append(f"{value}\n", style=style)
        text.append("Log    ", style=MUTED)
        log_path = supervisor.get_log_path(row["service"])
        try:
            log_path = log_path.relative_to(supervisor.BASE_DIR)
        except ValueError:
            pass
        text.append(str(log_path), style=f"dim {MUTED}")
        detail.update(text)

    def selected_service(self) -> str | None:
        table = self.query_one("#services", DataTable)
        index = table.cursor_row
        if 0 <= index < len(self._service_order):
            return self._service_order[index]
        return None

    def _resolve_target(self, selector: str) -> str:
        raw = (selector or "").strip()
        if raw.lower() == "all":
            return "all"
        if raw.isdigit():
            index = int(raw) - 1
            if 0 <= index < len(self._service_order):
                return self._service_order[index]
        if raw in self._service_order:
            return raw
        raise ValueError("Servicio invalido. Usa nombre, indice o 'all'.")

    def _run_service_action(
        self, action: str, target: str | None = None, quit_after: bool = False
    ) -> None:
        resolved = target or self.selected_service() or "all"
        self._activity(f"{action} {resolved}...", MUTED)
        threading.Thread(
            target=self._action_loop,
            args=(action, resolved, quit_after),
            daemon=True,
        ).start()

    def _action_loop(self, action: str, target: str, quit_after: bool) -> None:
        try:
            with self._lock:
                messages = supervisor.run_action(action, target, self.config, self.state)
                supervisor.save_state(self.state)
        except Exception as exc:
            self._ui(self._activity, f"Error: {exc}", BAD)
            self._ui(self.notify, str(exc), severity="error")
            return

        for message in messages:
            self._ui(self._activity, message, TEXT)
        if quit_after:
            self._ui(self.exit)
            return
        self._ui(self._refresh_now)

    def _refresh_now(self) -> None:
        threading.Thread(target=self._refresh_once, daemon=True).start()

    def _refresh_once(self) -> None:
        try:
            with self._lock:
                rows = supervisor.list_service_status(self.config, self.state, persist_fix=True)
                supervisor.save_state(self.state)
        except Exception as exc:
            self._ui(self._activity, f"Error de refresco: {exc}", BAD)
            return
        self._ui(self._apply_rows, rows)

    def action_start_service(self) -> None:
        self._run_service_action("start")

    def action_stop_service(self) -> None:
        self._run_service_action("stop")

    def action_restart_service(self) -> None:
        self._run_service_action("restart")

    def action_refresh_now(self) -> None:
        self._refresh_now()

    def action_show_logs(self) -> None:
        service = self.selected_service()
        if not service:
            self.notify("No hay servicio seleccionado", severity="warning")
            return
        self._open_logs(service)

    def action_toggle_follow(self) -> None:
        if self._log_service is None:
            self.action_show_logs()
            return
        self._log_following = not self._log_following
        if self._log_following:
            self._start_log_follow()
            self._activity(f"Follow activo en {self._log_service}", MUTED)
        else:
            self._log_cancel.set()
            self._activity(f"Follow detenido en {self._log_service}", MUTED)

    def _open_logs(self, service: str, lines: int = 200) -> None:
        self._log_cancel.set()
        self._log_cancel = threading.Event()
        self._log_service = service

        log = self.query_one("#logs", SelectableRichLog)
        log.clear()
        header = f"LOGS {service}"
        log.write(Text(header, style=f"bold {ACCENT}"))

        tail = [line.rstrip("\r\n") for line in supervisor.read_log_tail(service, lines)]
        for line in tail:
            log.write(line)

        self._log_lines = ([header] + tail)[-MAX_LOG_LINES:]
        self._log_following = True
        self._start_log_follow()

    def _start_log_follow(self) -> None:
        service = self._log_service
        if service is None:
            return
        self._log_cancel.set()
        self._log_cancel = threading.Event()
        threading.Thread(
            target=self._follow_loop,
            args=(service, self._log_cancel),
            daemon=True,
        ).start()

    def _follow_loop(self, service: str, cancel: threading.Event) -> None:
        path = supervisor.get_log_path(service)
        try:
            position = path.stat().st_size
        except OSError:
            position = 0

        buffer = ""
        while not cancel.is_set() and not self._stop_event.is_set():
            if cancel.wait(LOG_POLL_INTERVAL):
                break
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size < position:
                position = 0
                buffer = ""
            if size <= position:
                continue
            try:
                with path.open("rb") as file_handle:
                    file_handle.seek(position)
                    chunk = file_handle.read(65536)
                    position = file_handle.tell()
            except OSError:
                continue

            text = buffer + chunk.decode("utf-8", errors="replace")
            parts = text.split("\n")
            buffer = parts.pop()
            if parts:
                self._ui(self._append_log, [part.rstrip("\r") for part in parts])

    def _append_log(self, lines: list[str]) -> None:
        log = self.query_one("#logs", SelectableRichLog)
        for line in lines:
            log.write(line)
        if lines:
            self._log_lines = (self._log_lines + lines)[-MAX_LOG_LINES:]

    def copy_to_clipboard(self, text: str) -> None:
        """Copia usando el portapapeles nativo y cae a OSC 52 si falla."""
        self._clipboard = text
        if _copy_to_native_clipboard(text):
            return
        super().copy_to_clipboard(text)

    def action_copy_logs(self) -> None:
        selection = self.screen.get_selected_text()
        if selection:
            text = selection
            label = "selección"
        else:
            text = "\n".join(self._log_lines).strip("\n")
            label = "logs"

        if not text:
            self.notify("No hay logs para copiar", severity="warning")
            return

        self.copy_to_clipboard(text)
        line_count = len(text.splitlines())
        self.notify(f"Copiado al portapapeles ({label}, {line_count} líneas)")

    def action_focus_prompt(self) -> None:
        prompt = self.query_one("#prompt", Input)
        if prompt.has_focus:
            prompt.insert_text_at_cursor("/")
            return
        prompt.focus()
        prompt.cursor_position = len(prompt.value)
        prompt.scroll_visible()

    def action_focus_table(self) -> None:
        self.query_one("#services", DataTable).focus()

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_show_updates(self) -> None:
        if self._updates_running:
            self.notify("Ya hay una actualización en curso.", severity="warning")
            return
        try:
            config = updates.load_update_config()
        except updates.UpdateError as exc:
            self.notify(str(exc), severity="error")
            return
        if not config.enabled:
            self.notify(
                "Las actualizaciones están deshabilitadas en [updates].",
                severity="warning",
            )
            return
        if not config.components:
            self.notify("No hay componentes de actualización configurados.", severity="warning")
            return
        self._update_catalog = {
            component.id: component for component in config.components
        }
        self.push_screen(UpdateScreen(config.components), self._handle_updates)

    def _handle_updates(self, selected: list[str] | None) -> None:
        if not selected:
            self._reset_update_flow()
            return
        if self._updates_running:
            self.notify("Ya hay una actualización en curso.", severity="warning")
            return
        components = self._selected_update_components(selected)
        if not components:
            self.notify(
                "No hay componentes válidos para actualizar.", severity="warning"
            )
            return

        self._updates_running = True
        self._update_selection = [component.id for component in components]
        self._chosen_refs = {}
        self._pending_ref_components = []
        self._pending_ref_options = {}
        self._activity(
            "Buscando ramas y tags de los componentes seleccionados...", MUTED
        )
        threading.Thread(
            target=self._list_refs_worker,
            args=(list(components),),
            daemon=True,
        ).start()

    def _selected_update_components(
        self, selected: Sequence[str]
    ) -> list[updates.UpdateComponent]:
        if "all" in selected:
            return list(self._update_catalog.values())
        components: list[updates.UpdateComponent] = []
        for component_id in selected:
            component = self._update_catalog.get(component_id)
            if component is not None and component not in components:
                components.append(component)
        return components

    def _list_refs_worker(
        self, components: Sequence[updates.UpdateComponent]
    ) -> None:
        available: dict[str, list[str]] = {}
        for component in components:
            try:
                available[component.id] = list(
                    updates.list_component_refs(component)
                )
            except Exception:  # noqa: BLE001 - listing must never block the update
                available[component.id] = []
        self._ui(self._begin_ref_screens, available)

    def _begin_ref_screens(self, available: Mapping[str, Sequence[str]]) -> None:
        """Ask for a ref for every selected component, then start the update."""
        self._available_refs = dict(available)
        pickers, preset = _build_ref_plan(
            self._current_update_components(), available
        )
        self._chosen_refs.update(preset)
        self._pending_ref_components = [component for component, _ in pickers]
        self._pending_ref_options = {
            component.id: list(refs) for component, refs in pickers
        }
        self._next_ref_screen()

    def _next_ref_screen(self) -> None:
        while self._pending_ref_components:
            component = self._pending_ref_components.pop(0)
            refs = self._pending_ref_options.get(component.id) or []
            if not refs:
                if component.default_ref:
                    self._chosen_refs[component.id] = component.default_ref
                continue
            self.push_screen(
                RefScreen(component, refs),
                lambda ref, component=component: self._handle_ref_choice(
                    component, ref
                ),
            )
            return
        self._start_updates()

    def _handle_ref_choice(
        self, component: updates.UpdateComponent, ref: str | None
    ) -> None:
        if ref is None:
            self._cancel_updates()
            return
        self._chosen_refs[component.id] = ref
        self._next_ref_screen()

    def _current_update_components(self) -> list[updates.UpdateComponent]:
        return [
            component
            for component_id in self._update_selection
            if (component := self._update_catalog.get(component_id)) is not None
        ]

    def _cancel_updates(self) -> None:
        self._reset_update_flow()
        self._activity("Actualización cancelada.", MUTED)
        self.notify("Actualización cancelada.", severity="warning")

    def _reset_update_flow(self) -> None:
        self._updates_running = False
        self._update_selection = []
        self._pending_ref_components = []
        self._pending_ref_options = {}
        self._available_refs = {}
        self._chosen_refs = {}

    def _start_updates(self) -> None:
        selected = list(self._update_selection)
        refs = dict(self._chosen_refs)
        self._pending_ref_components = []
        self._pending_ref_options = {}
        self._available_refs = {}

        if not selected:
            self._reset_update_flow()
            return

        summary = ", ".join(
            f"{component_id} ({refs[component_id]})"
            if component_id in refs
            else component_id
            for component_id in selected
        )
        self._activity(f"Actualizando: {summary}", ACCENT)
        threading.Thread(
            target=self._updates_worker,
            args=(selected, refs),
            daemon=True,
        ).start()

    def _updates_worker(self, selected: list[str], refs: Mapping[str, str]) -> None:
        try:
            results = updates.run_updates(selected, refs=refs)
        except Exception as exc:  # noqa: BLE001 - report to the UI
            self._ui(self._finish_updates_error, str(exc))
            return
        self._ui(self._apply_update_results, results)

    def _finish_updates_error(self, message: str) -> None:
        self._reset_update_flow()
        self._activity(f"Error de actualización: {message}", BAD)
        self.notify(f"Error de actualización: {message}", severity="error")

    def _apply_update_results(self, results: list[updates.UpdateResult]) -> None:
        self._reset_update_flow()
        ok_count = 0
        for result in results:
            if result.ok:
                ok_count += 1
            status = "OK" if result.ok else "ERROR"
            suffix = f" ({result.ref})" if result.ref else ""
            self._activity(f"{status} {result.label}{suffix}", OK if result.ok else BAD)
            if result.output:
                for line in result.output.splitlines()[:20]:
                    self._activity(f"  {line}", MUTED)

        total = len(results)
        if ok_count == total:
            self.notify(f"Actualización completada ({ok_count}/{total}).")
        else:
            self.notify(
                f"Actualización con errores ({ok_count}/{total}); revisá Actividad.",
                severity="error",
            )
        self._activity(
            "Reiniciá la aplicación y los servicios para usar la nueva versión.",
            MUTED,
        )
        self._refresh_now()

    def action_faster(self) -> None:
        self._set_interval(max(MIN_REFRESH, self._refresh_interval - 0.5))

    def action_slower(self) -> None:
        self._set_interval(min(MAX_REFRESH, self._refresh_interval + 0.5))

    def _set_interval(self, seconds: float) -> None:
        self._refresh_interval = seconds
        self.notify(f"Refresco cada {seconds:.1f}s")
        self._activity(f"Refresco cada {seconds:.1f}s", MUTED)

    def action_quit_app(self) -> None:
        self.exit()

    def action_shutdown_all(self) -> None:
        def _confirmed(result: bool | None) -> None:
            if result:
                self._run_service_action("stop", "all", quit_after=True)

        self.push_screen(
            ConfirmScreen("Detener todos los servicios y salir?", "Detener y salir"),
            _confirmed,
        )

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if isinstance(self.screen, ModalScreen):
            return action in {"focus_prompt", "focus_table"}
        return True

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._render_detail(self._rows)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self._open_logs(str(event.row_key.value))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        command_line = event.value.strip()
        self.query_one("#prompt", Input).value = ""
        self.action_focus_table()
        if command_line:
            self._dispatch_command(command_line)

    def _dispatch_command(self, command_line: str) -> None:
        tokens = command_line.split()
        command = tokens[0].lower()

        try:
            if command in {"q", "quit", "exit"}:
                self.action_quit_app()
                return
            if command in {"help", "?"}:
                self.action_help()
                return
            if command in {"updates", "update", "u"}:
                self.action_show_updates()
                return
            if command in {"refresh", "r"}:
                self.action_refresh_now()
                self._activity("Monitor actualizado.", MUTED)
                return
            if command == "config":
                self._activity(f"Config: {supervisor.CONFIG_PATH}", MUTED)
                self._activity(f"State:  {supervisor.STATE_PATH}", MUTED)
                self._activity(f"Logs:   {supervisor.LOGS_DIR}", MUTED)
                return
            if command == "status":
                for row in self._rows:
                    pid = row["pid"] if row.get("pid") is not None else "-"
                    self._activity(
                        f"{row['service']}: {row['status']} health={row.get('health', '-')} pid={pid}",
                        TEXT,
                    )
                return
            if command == "select":
                if len(tokens) < 2:
                    raise ValueError("Falta el servicio objetivo.")
                target = self._resolve_target(tokens[1])
                if target == "all":
                    raise ValueError("select requiere un servicio concreto.")
                self.query_one("#services", DataTable).move_cursor(
                    row=self._service_order.index(target)
                )
                return
            if command == "watch":
                seconds = 2.0
                if len(tokens) > 1:
                    try:
                        seconds = float(tokens[1])
                    except ValueError as exc:
                        raise ValueError("watch requiere un numero de segundos.") from exc
                self._set_interval(min(MAX_REFRESH, max(MIN_REFRESH, seconds)))
                return
            if command == "follow":
                if len(tokens) < 2:
                    raise ValueError("Falta el servicio objetivo.")
                self._open_logs(self._resolve_target(tokens[1]))
                return
            if command in {"start", "stop", "restart"}:
                if len(tokens) < 2:
                    raise ValueError("Falta el servicio objetivo.")
                self._run_service_action(command, self._resolve_target(tokens[1]))
                return
            if command == "logs":
                if len(tokens) < 2:
                    raise ValueError("Falta el servicio objetivo.")
                target = self._resolve_target(tokens[1])
                line_count = int(tokens[2]) if len(tokens) > 2 and tokens[2].isdigit() else 200
                self._open_logs(target, line_count)
                return
            raise ValueError("Comando desconocido.")
        except ValueError as exc:
            self.notify(str(exc), severity="error")
            self._activity(f"Error: {exc}", BAD)


def run_tui() -> int:
    AdminTUI().run()
    return 0
