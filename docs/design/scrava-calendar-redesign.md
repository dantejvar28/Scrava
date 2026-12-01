# Rediseño de ScravaCalendar — instrucciones

Estado: implementado (componente CCv2 con motor JS propio; ver la desviación en la sección 2). Rama: `feature/scrava-calendar-widget`.
Este documento es el brief para quien implemente (persona o agente). No cambia
la lógica de negocio ya hecha: `scheduler/calendar_events.py`,
`netsuite/schedule_calendar.py`, `service.update_job` y los helpers puros de
las páginas se mantienen.

## 1. Por qué el diseño actual no funciona

El problema principal es técnico y no de colores. `streamlit-calendar` dibuja
FullCalendar dentro de un **iframe** y solo acepta opciones JSON, así que:

- No se puede renderizar el contenido de cada evento (`eventContent`): todos
  los chips son texto plano con el mismo formato.
- No hay toolbar propia: se usa la de FullCalendar con CSS encima.
- El iframe no hereda la tipografía ni el tema de Streamlit; los colores se
  copian a mano y el resultado se ve "pegado".
- No hay `aria-label` por evento, ni cambio automático a lista en pantallas
  angostas, ni revertir visualmente un movimiento inválido.
- El alto del iframe se mide una sola vez (bug de 0 px en tabs, parcheado con
  CSS).
- Los jobs por intervalo generan una banda por día: ruido visual en todas
  las celdas.

Conclusión: retocar CSS no alcanza. El rediseño cambia el motor de render.

## 2. Decisión técnica

> **Desviación de implementación:** el render no usa FullCalendar. El componente
> trae su propio motor en JavaScript vanilla (`scrava_core/ui/widgets/calendar_assets/`:
> `calendar.html`, `calendar.css`, `calendar.js`), sin dependencias de terceros.
> Se mantienen el componente CCv2, la ausencia de iframe, los assets declarados
> en `pyproject.toml` y el contrato Python. Las vistas quedaron como Semana, Mes
> y Agenda. Se eliminó `streamlit-calendar`. Las secciones 2 a 4 describen la
> intención original; el código es la referencia.

Reescribir el render de `ScravaCalendar` como **componente Streamlit v2**
(`st.components.v2.component`, disponible en la versión instalada; confirmar
que también existe en 1.57, el mínimo del proyecto) con **FullCalendar
estándar (MIT)** empaquetado localmente.

- **Sin iframe:** el componente vive en el DOM de la página, hereda la fuente
  y el tema (variables CSS de tema de Streamlit; verificar sus nombres
  exactos en la versión instalada) y se ajusta al alto de su contenido.
- **FullCalendar vendorizado** como asset del paquete (`asset_dir` declarado
  en `pyproject.toml`), sin CDN: las instalaciones pueden no tener internet.
  Solo plugins MIT: `daygrid`, `timegrid`, `list`, `interaction`. No usar
  plugins premium ni license key.
- `headerToolbar: false`: la toolbar es HTML propio.
- `eventContent`, `eventDidMount`, `eventAllow`, `dayCellContent` y
  `nowIndicatorContent` se implementan en JS para controlar el diseño.
- **Contrato Python intacto:** `ScravaCalendar(...) -> CalendarResult` con
  `moved`, `clicked`, `view`, `range_start`, `range_end`. Las páginas no
  deberían cambiar salvo lo indicado en la sección 6.
- Eliminar `streamlit-calendar` de `pyproject.toml` y `requirements.txt` al
  terminar, junto con `frame_style` y `component_key` si ya no hacen falta.

Usar la skill `developing-with-streamlit` para la API exacta de CCv2
(`data`, `setStateValue`, `setTriggerValue` y la forma del resultado) antes
de escribir código.

## 3. Dirección visual

Referencias: Notion Calendar (ex Cron), Linear, Google Calendar en modo
compacto. Calendario sobrio, con aire, donde el color lo ponen los eventos y
no la grilla.

### Tokens

Todos derivan del tema de Streamlit; nada de hex fijos salvo fallback.

| Token | Valor |
|---|---|
| `--cal-surface` | fondo de la página |
| `--cal-surface-raised` | `secondaryBackgroundColor` |
| `--cal-line` | texto al 8% sobre el fondo |
| `--cal-line-strong` | texto al 14% |
| `--cal-muted` | texto al 60% |
| `--cal-accent` | `primaryColor` |
| `--cal-today` | `primaryColor` |
| `--cal-weekend` | texto al 2.5% |
| Radios | contenedor 12px, eventos 6px, botones 8px, pills 999px |
| Espaciado | escala de 4px (4, 8, 12, 16, 24) |
| Tipografía | fuente heredada de Streamlit. Título 20/600; encabezados de día 12/500 en mayúsculas con tracking 0.04em; evento 12.5/600 con hora 11.5/400 en `--cal-muted`; números tabulares |
| Sombras | solo en estados: hover de evento, drag, popover. El contenedor no lleva sombra, solo borde `--cal-line` |

La paleta por grupo se mantiene (hash estable a partir de `primaryColor`) y
se mantiene la validación de contraste de 4.5:1 en claro y oscuro. Tope de 8
colores; desde el noveno grupo se repite el color con distinto patrón de
borde.

## 4. Especificación por pieza

### 4.1 Toolbar (HTML propio, una sola fila)

- **Izquierda:** título del período, "Diciembre 2026" o "1 – 7 dic 2026".
  Al lado, el chip "Hoy" (deshabilitado si ya se ve hoy) y las flechas ‹ ›
  como icon buttons de 32px con `aria-label`.
- **Derecha:** un control segmentado `Semana | Mes | Agenda` con indicador
  deslizante animado en 150ms. A su lado, un filtro de grupos (popover con
  checkboxes y colores), que reemplaza el multiselect externo de ScravaLink.
- **Debajo, opcional:** una línea con el resumen del período en
  `--cal-muted`: "14 ejecuciones · 5 operaciones".

### 4.2 Franja de "continuas"

Los jobs de tipo intervalo no se dibujan dentro de la grilla. Van en una
franja fija arriba de la grilla, con un chip por job: punto de color,
nombre, "cada 30 min" y el ícono de repetir. Hacer click en el chip abre el
detalle. Esto elimina las bandas repetidas por día.

### 4.3 Vista Semana

- Columna de horas de 48px con etiquetas cada hora; las líneas de media hora
  van punteadas al 50% de `--cal-line`.
- Encabezado de día con el nombre abreviado y un número grande. Hoy lleva
  número en círculo relleno `--cal-today` con texto contrastado.
- Fines de semana con fondo `--cal-weekend`.
- Indicador de "ahora": línea de 2px `--cal-accent` con punto de 8px en el
  borde izquierdo, solo en la columna de hoy.
- Rango visible por defecto de 06:00 a 22:00 (`slotMinTime` y
  `slotMaxTime`), con scroll inicial a la hora actual menos 1h. Si hay
  eventos fuera del rango, se amplía automáticamente.
- **Bloque de evento:** fondo con el color del grupo al 14%, barra
  izquierda de 3px del color sólido y padding de 4px 6px. La primera línea
  es el nombre en 12.5/600 con ellipsis. La segunda línea es la hora más
  un ícono de repetir si es serie, o un candado si está bloqueado.
- Alto mínimo de 22px: si el bloque es más chico, nombre y hora van en una
  sola línea.

### 4.4 Vista Mes

- Las celdas no muestran chips llenos. Cada evento es una línea compacta
  estilo Google: punto de color de 6px, la hora en `--cal-muted` y el nombre.
- Máximo 3 líneas por celda. Si hay más, aparece "+N más" como link que
  abre un popover con la lista del día.
- Los días de otros meses van al 40% de opacidad.
- Hoy lleva el número en círculo como en la vista Semana.
- Doble click en una celda vacía emite `create` con la fecha (ver 4.8).

### 4.5 Vista Agenda (reemplaza a "Lista")

- Agrupada por día, con encabezado fijo tipo "Hoy · martes 1 dic" y luego
  los días siguientes.
- Cada fila tiene la hora (columna de 56px), una barra de color, el nombre
  y el tipo ("Semanal · lun, mié").
- Es la vista automática cuando el ancho del contenedor es menor a 720px.
  Se detecta con `ResizeObserver` y no con el viewport, porque Streamlit
  usa columnas.

### 4.6 Popover de detalle (reemplaza el panel debajo del calendario)

- Se ancla al evento clickeado, tiene 320px de ancho y se cierra con Esc o
  con un click afuera.
- Contenido: nombre con punto de color, fecha y hora, frecuencia en lenguaje
  natural ("Todos los lunes y miércoles a las 09:00"), la próxima
  ejecución, el origen (Scheduler o ScravaLink) y, si es ScravaLink, el JSON
  de `frecuencia` plegado.
- Acciones: "Reprogramar…", que abre inputs de fecha y hora dentro del
  popover y es la alternativa al arrastre por teclado, y "Eliminar", solo
  en el Scheduler.
- Las acciones emiten eventos a Python. Python sigue siendo quien valida,
  guarda y confirma.

### 4.7 Arrastre

- **Al pasar el mouse:** el cursor muestra `grab` y el evento se eleva con
  sombra suave y `translateY(-1px)`.
- **Mientras se arrastra:** el original queda al 40% de opacidad. El clon
  lleva sombra marcada y una etiqueta flotante con la hora destino
  ("Mié 3 · 09:30"). La franja destino se resalta con `--cal-accent` al 8%.
  El snap es de 15 minutos.
- **Restricciones (`eventAllow`):** no se puede soltar en el pasado ni
  arrastrar los bloqueados. Al intentarlo, el cursor muestra `not-allowed` y
  un tooltip explica por qué.
- **Al soltar una serie:** el evento queda en la nueva posición con un borde
  punteado y estado "pendiente". Aparece una barra de confirmación dentro
  del componente, arriba de la grilla: "Mover todos los lunes de 09:00 a
  los martes 10:00 · [Cancelar] [Aplicar a la serie]". Reemplaza el
  `st.dialog`, que se cierra con los reruns y obligó a hacer parches.
  Python manda el texto con `describe_move`.
- **Cancelar o error:** el evento vuelve animado a su lugar original
  (`info.revert()` en JS), sin remontar el componente. Esto permite
  eliminar el patrón de refresh token.
- **Guardado:** toast de Streamlit con la acción "Deshacer" (se mantiene).

### 4.8 Crear desde el calendario

Al hacer click o arrastrar sobre una franja vacía de la vista Semana, o
doble click en un día de la vista Mes, el componente emite `create` con
fecha y hora. El Scheduler abre el formulario de "Programar tarea" con esos
valores precargados. En ScravaLink este evento queda deshabilitado en v1.

### 4.9 Estados

- **Vacío:** ilustración lineal mínima (un SVG inline de calendario), el
  texto "No hay operaciones programadas en este período" y un botón
  "Programar tarea" que emite `create`.
- **Cargando:** skeleton de la grilla con shimmer suave, nunca un spinner
  sobre el calendario.
- **Error al guardar:** el evento vuelve a su lugar, el borde parpadea una
  vez en rojo y aparece un toast con el mensaje.

## 5. Accesibilidad

- `aria-label` por evento con nombre, fecha, hora y tipo. Los eventos
  tienen `role="button"` y `tabindex="0"`.
- **Teclado:** flechas para moverse entre días; Enter abre el popover; las
  teclas `T`, `W`, `M`, `A`, `←` y `→` funcionan cuando el foco está dentro
  del componente, no a nivel global.
- La reprogramación por teclado va desde el popover (4.6).
- Foco visible con un ring de 2px en `--cal-accent` y offset de 2px.
- Se respeta `prefers-reduced-motion`: sin animaciones de deslizamiento ni
  de revert.
- Contraste de 4.5:1 en texto de eventos y de 3:1 en bordes de controles,
  validado en tests en claro y oscuro.

## 6. Cambios en las páginas

- `scrava_core/pages/scheduler.py`:
  - Quitar el panel de detalle inferior y el `ConfirmDialog` de series:
    ahora viven en el componente.
  - Quitar el refresh token.
  - Escuchar el evento `create` para precargar el formulario.
  - Mantener intactos el botón Deshacer y los helpers puros.
- `scrava_core/integrations/netsuite/schedule_calendar_ui.py`:
  - Mismos cambios que en el Scheduler.
  - Quitar el multiselect de tablas, porque el filtro va en la toolbar.
- **Nuevo contrato de salida, compatible hacia atrás:** `CalendarResult`
  suma `confirmed: MovedEvent | None`, `cancelled: bool`, `create:
  datetime | None` y `delete: str | None`. Agregar estos campos con
  default `None` o `False`, sin cambiar los existentes.
- **Nueva entrada:** `pending_confirmation: str | None`. Python manda el
  texto de confirmación y el componente muestra la barra de 4.7.

## 7. Plan de ejecución (para agentes)

Dependencias: A → (B, C en paralelo) → D → E.

| # | Tarea | Archivos | Criterio de aceptación |
|---|---|---|---|
| A | Mockup estático HTML con datos falsos de las 3 vistas, el popover, el drag pendiente y el estado vacío, en claro y oscuro. **Se aprueba con el usuario antes de seguir.** | artifact fuera del repo | el usuario lo aprueba |
| B | Componente CCv2, FullCalendar vendorizado, toolbar, vistas, `eventContent`, franja de continuas, popover, drag con barra de confirmación y revert | `scrava_core/ui/widgets/ScravaCalendar.py`, `scrava_core/ui/widgets/calendar_assets/` (js, css, vendor) y `pyproject.toml` (asset_dir y package data) | el contrato de 6 se cumple y no hay iframe en el DOM |
| C | Tests puros: palette y contraste (claro y oscuro, bordes 3:1), serialización de eventos al componente, parseo de payloads nuevos (`confirmed`, `cancelled`, `create`, `delete`) | `tests/core/test_scrava_calendar_widget.py` | `pytest tests/core -q` en verde |
| D | Adaptar las dos páginas a 6 y quitar `streamlit-calendar` | `pages/scheduler.py`, `netsuite/schedule_calendar_ui.py`, `requirements.txt`, `pyproject.toml` | tests verdes y `grep streamlit_calendar` vacío |
| E | Verificación en navegador con los harnesses del scratchpad (SCRAVA_HOME aislado) en Streamlit 1.63 y 1.57: checklist de 8 | — | todos los ítems en PASS o reportados |
| F | Docs y skills (`docs/architecture.md`, `scrava-apppages`, `scrava-scravalink`, CHANGELOG) con espejos byte a byte | docs y skills | `cmp` sin diferencias |

## 8. Checklist de verificación visual

1. Toolbar en una sola fila a 1280px. A menos de 720px pasa a Agenda sin
   scroll horizontal.
2. La vista Semana muestra hoy marcado, la línea de ahora, los fines de
   semana sombreados y la franja de continuas arriba sin bandas por día.
3. La vista Mes muestra líneas con punto de color, "+N más" con popover y
   los días de otros meses atenuados.
4. Arrastrar un evento único lo guarda y muestra toast con Deshacer.
   Arrastrar una serie muestra la barra de confirmación: Cancelar revierte
   con animación y Aplicar guarda.
5. Soltar en el pasado y arrastrar un bloqueado se impiden con feedback
   visible.
6. El popover se abre con click y con Enter, se cierra con Esc, y desde ahí
   se puede reprogramar por teclado.
7. Claro y oscuro con contraste correcto, incluida la leyenda y el filtro.
8. No hay iframe ni alto de 0 px dentro del tab de ScravaLink, y no hay
   doble scroll.

## 9. Fuera de alcance

- Mover una sola ocurrencia de una serie: requiere guardar excepciones y
  cambiar el esquema.
- Vista de recursos o timeline por operación: son plugins premium de
  FullCalendar.
- Arreglar `nsl._get_query_correspondence_data()`: va en un cambio aparte.
