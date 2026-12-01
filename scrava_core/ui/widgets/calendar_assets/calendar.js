/* Motor del calendario de Scrava (Streamlit CCv2, sin iframe).
 *
 * Dibuja los eventos que manda Python (la recurrencia ya viene expandida) y
 * reporta gestos con setTriggerValue: move, confirm, cancel, click, create,
 * delete, range y undo. Las reglas de negocio y el guardado viven en Python.
 */

const H_MIN = 6;
const H_MAX = 22;
const PX = 44;
const SNAP = 15;
const VIEWS = ["week", "month", "agenda"];
const DN = ["dom", "lun", "mar", "mié", "jue", "vie", "sáb"];
const DNL = ["domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado"];
const MN = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
const MNL = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"];
const KIND_LABEL = {
  once: "Una vez",
  daily: "Todos los días",
  weekdays: "Lunes a viernes",
  weekly: "Semanal",
  monthly: "Mensual",
  interval: "Continua",
};
const ICON_REP = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M3 6a5 5 0 0 1 9-2l1 1M13 10a5 5 0 0 1-9 2l-1-1"/><path d="M13 2v3h-3M3 14v-3h3"/></svg>';
const ICON_LOCK = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3.5" y="7" width="9" height="6.5" rx="1.5"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2"/></svg>';
const EMPTY_ICON = '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="6" y="10" width="36" height="32" rx="5"/><path d="M6 19h36M16 6v8M32 6v8M19 29h10"/></svg>';

const states = new WeakMap();

/* ---------- helpers ---------- */

const pad = (n) => String(n).padStart(2, "0");
const hm = (d) => pad(d.getHours()) + ":" + pad(d.getMinutes());
const sod = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const addD = (d, n) => {
  const x = new Date(d);
  x.setDate(x.getDate() + n);
  return x;
};
const monday = (d) => {
  const x = sod(d);
  return addD(x, -((x.getDay() + 6) % 7));
};
const same = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
const isoLocal = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
const isoDate = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const capital = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const fmtDay = (d) => `${DN[d.getDay()]} ${d.getDate()} ${MN[d.getMonth()]}`;
const reduceMotion = () => Boolean(window.matchMedia) && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const inRange = (t, s, e) => t >= s && t < e;
const occKey = (id, start) => `${id}|${start.getTime()}`;

function effView(st) {
  return st.auto ? "agenda" : st.chosen;
}

function rangeOf(st) {
  const v = effView(st);
  if (v === "month") {
    const f = new Date(st.anchor.getFullYear(), st.anchor.getMonth(), 1);
    return [f, new Date(f.getFullYear(), f.getMonth() + 1, 1)];
  }
  const s = v === "week" ? monday(st.anchor) : sod(st.anchor);
  return [s, addD(s, 7)];
}

function titleOf(s, e, view) {
  if (view === "month") return `${MNL[s.getMonth()]} ${s.getFullYear()}`;
  const l = addD(e, -1);
  if (s.getMonth() === l.getMonth()) return `${s.getDate()} – ${l.getDate()} ${MN[l.getMonth()]} ${l.getFullYear()}`;
  return `${s.getDate()} ${MN[s.getMonth()]} – ${l.getDate()} ${MN[l.getMonth()]} ${l.getFullYear()}`;
}

function effStart(st, e) {
  const o = st.overrides.get(e.k);
  return o ? o.to : e.start;
}

function isLocked(st, e) {
  return !e.editable || e.start < st.now;
}

function kindText(e) {
  return e.props.frequency || KIND_LABEL[e.kind] || "";
}

function everyText(e) {
  return e.props.every || e.props.frequency || "";
}

function nowRounded(st) {
  const d = new Date(st.now);
  d.setSeconds(0, 0);
  d.setMinutes(Math.ceil(d.getMinutes() / SNAP) * SNAP);
  return d;
}

function posFor(t, ci, k, n, h0) {
  const top = ((t.getHours() - h0) * 60 + t.getMinutes()) * PX / 60;
  return {
    top,
    left: `calc(${ci}*100%/7 + ${k}*(100%/7 - 6px)/${n} + 3px)`,
    width: `calc((100%/7 - 6px)/${n} - 2px)`,
  };
}

function weekTarget(st, from) {
  if (st.h0 === undefined) return null;
  const [s] = rangeOf(st);
  const ci = Math.round((sod(from) - sod(s)) / 864e5);
  if (ci < 0 || ci > 6) return null;
  return posFor(from, ci, 0, 1, st.h0);
}

function movePayload(e, from, to) {
  return {
    event_id: e.id,
    series_id: e.seriesId,
    kind: e.kind,
    source: e.source,
    title: e.title,
    group: e.group,
    old_start: isoLocal(from),
    new_start: isoLocal(to),
    extended_props: e.props,
  };
}

/* ---------- entry point (CCv2 default export) ---------- */

export default function (component) {
  const { data, parentElement, setTriggerValue } = component;
  let st = states.get(parentElement);
  if (!st) {
    st = createState(parentElement);
    states.set(parentElement, st);
  }
  st.send = (name, value) => setTriggerValue(name, value);
  applyData(st, data || {});
  return () => teardown(st);
}

/* ---------- state and wiring ---------- */

function createState(parent) {
  const root = parent.querySelector(".cal");
  const st = {
    root,
    $: (sel) => root.querySelector(sel),
    data: null,
    send: () => {},
    chosen: "week",
    anchor: new Date(),
    auto: false,
    lastWidth: -1,
    now: new Date(),
    editable: true,
    legend: true,
    events: [],
    groups: [],
    byKey: new Map(),
    hidden: new Set(),
    pending: null,
    overrides: new Map(),
    dataSig: "",
    pop: null,
    drag: null,
    h0: undefined,
    h1: undefined,
    lastRange: null,
    lastRevert: 0,
    ro: null,
  };
  wire(st);
  return st;
}

function wire(st) {
  const root = st.root;
  st.$("#today").addEventListener("click", () => go(st, 0));
  st.$("#prev").addEventListener("click", () => go(st, -1));
  st.$("#next").addEventListener("click", () => go(st, 1));
  root.querySelectorAll("#seg button").forEach((b) => b.addEventListener("click", () => setView(st, b.dataset.v)));
  st.$("#filterBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    if (st.pop && st.pop.dataset.kind === "filter") closePop(st);
    else openFilter(st);
  });
  root.addEventListener("click", (e) => onClick(st, e));
  root.addEventListener("dblclick", (e) => onDblClick(st, e));
  root.addEventListener("keydown", (e) => onKey(st, e));
  root.addEventListener("pointerdown", (e) => onPointerDown(st, e));
  st.onMove = (e) => onPointerMove(st, e);
  st.onUp = (e) => onPointerUp(st, e);
  st.onDoc = (e) => {
    if (st.pop && !e.composedPath().includes(st.pop)) closePop(st);
  };
  window.addEventListener("pointermove", st.onMove);
  window.addEventListener("pointerup", st.onUp);
  document.addEventListener("pointerdown", st.onDoc, true);
  st.ro = new ResizeObserver((entries) => onResize(st, entries[0]));
  st.ro.observe(root);
}

function teardown(st) {
  window.removeEventListener("pointermove", st.onMove);
  window.removeEventListener("pointerup", st.onUp);
  document.removeEventListener("pointerdown", st.onDoc, true);
  if (st.ro) st.ro.disconnect();
}

/* ---------- data from Python ---------- */

function normalizeEvent(st, ev) {
  const p = ev.extendedProps || {};
  const kind = p.kind || "";
  const start = new Date(ev.start);
  const interval = kind === "interval";
  const e = {
    id: String(ev.id),
    title: ev.title || "",
    start,
    kind,
    interval,
    series: Boolean(kind) && kind !== "once" && !interval,
    seriesId: String(p.series_id || ev.id),
    source: p.source || "",
    group: p.group || "",
    editable: ev.editable !== false && st.editable,
    props: p,
    bg: ev.backgroundColor || "",
    border: ev.borderColor || "",
    text: ev.textColor || "",
  };
  e.k = occKey(e.id, start);
  return e;
}

function applyTheme(st, t) {
  const s = st.root.style;
  const set = (name, value) => {
    if (value !== undefined && value !== null && value !== "") s.setProperty(name, String(value));
  };
  set("--cal-bg", t.bg);
  set("--cal-fg", t.fg);
  set("--cal-raised", t.raised);
  set("--cal-accent", t.accent);
  set("--cal-on-accent", t.on_accent);
  set("--cal-danger", t.danger);
  set("--cal-control", t.control);
  set("color-scheme", t.dark ? "dark" : "light");
}

function applyData(st, data) {
  const first = st.data === null;
  const prevView = st.data ? st.data.view : null;
  st.data = data;
  st.now = data.now ? new Date(data.now) : new Date();
  st.editable = data.editable !== false;
  st.legend = data.legend !== false;
  st.groups = data.groups || [];
  st.events = (data.events || []).map((ev) => normalizeEvent(st, ev));

  const sig = JSON.stringify(data.events || []);
  // Un movimiento optimista dura hasta que los eventos cambian (la pagina lo guardo).
  for (const [k, o] of st.overrides) {
    if (o.sig !== sig) st.overrides.delete(k);
  }
  st.dataSig = sig;

  applyTheme(st, data.theme || {});

  const kr = data.known_range;
  // La vista elegida por el usuario vive en el cliente. Python la recuerda con un
  // desfase de un run, asi que solo se toma de Python al montar o cuando el
  // argumento `view` de la pagina cambia (data.view cambia, no known_range).
  if (first) {
    const fromSession = kr && VIEWS.includes(kr.view) ? kr.view : null;
    st.chosen = fromSession || (VIEWS.includes(data.view) ? data.view : "month");
    st.anchor = kr && kr.start ? new Date(kr.start) : new Date(st.now);
    st.lastRange = kr ? `${kr.view}|${kr.start}|${kr.end}` : null;
    st.lastRevert = data.revert_token ?? 0;
  } else {
    if (data.view !== prevView && VIEWS.includes(data.view)) st.chosen = data.view;
    const rev = data.revert_token ?? 0;
    if (rev !== st.lastRevert) {
      st.lastRevert = rev;
      revertGesture(st);
      return;
    }
  }
  render(st);
}

/* ---------- render ---------- */

function render(st) {
  if (!st.data) return;
  const $ = st.$;
  const view = effView(st);
  const [s, e] = rangeOf(st);
  const visible = st.events.filter((x) => !st.hidden.has(x.group));
  st.byKey = new Map(st.events.map((x) => [x.k, x]));

  const period = visible.filter((x) => !x.interval && inRange(effStart(st, x), s, e));
  const conts = [...new Map(visible.filter((x) => x.interval).map((x) => [x.seriesId, x])).values()];

  $("#title").textContent = titleOf(s, e, view);
  $("#today").disabled = st.now >= s && st.now < e;

  const ops = new Set([...period, ...conts].map((x) => x.seriesId)).size;
  let summary = st.events.length
    ? `${period.length} ejecuciones · ${ops} operaciones`
    : "Sin operaciones en este período";
  if (st.events.length && conts.length) summary += ` · ${conts.length} continuas`;
  if (st.auto) summary += " · vista Agenda por ancho reducido";
  $("#sum").textContent = summary;

  $("#legend").innerHTML = st.legend && st.groups.length
    ? `<div class="legend" aria-label="Grupos">${st.groups
        .map((g) => `<span class="lg"><i style="--c:${esc(g.color)}"></i>${esc(g.name || "Sin grupo")}</span>`)
        .join("")}</div>`
    : "";

  $("#strip").innerHTML = conts.length
    ? `<div class="strip"><span class="strip-label">Continuas</span>${conts
        .map((x) => `<button type="button" class="chip" data-k="${esc(x.k)}" style="--c:${esc(x.border)};--bgc:${esc(x.bg)}" aria-label="${esc(x.title)}, ${esc(everyText(x))}, se edita desde el formulario"><span class="dot"></span>${esc(x.title)} <span class="every">${esc(everyText(x))}</span>${ICON_REP}</button>`)
        .join("")}</div>`
    : "";

  renderConfirm(st);

  const v = $("#view");
  if (!period.length && !conts.length) {
    v.innerHTML = emptyHTML(st);
  } else if (view === "week") {
    renderWeek(st, s, period);
  } else if (view === "month") {
    renderMonth(st, s, period);
  } else {
    renderAgenda(st, s, period);
  }

  segUI(st);
  emitRange(st);
}

function renderConfirm(st) {
  const p = st.pending;
  if (!p) {
    st.$("#confirm").innerHTML = "";
    return;
  }
  const text = st.data.pending_confirmation ||
    `Mover la serie «${p.title}»: de ${fmtDay(p.from)} ${hm(p.from)} a ${fmtDay(p.to)} ${hm(p.to)}. Afecta todas las ejecuciones de la serie.`;
  st.$("#confirm").innerHTML = `<div class="confirm" role="alertdialog" aria-label="Confirmar cambio de serie"><p>${esc(text)}</p><button type="button" class="btn" data-act="cancel">Cancelar</button><button type="button" class="btn primary" data-act="confirm">Aplicar a la serie</button></div>`;
}

function segUI(st) {
  const btns = [...st.root.querySelectorAll("#seg button")];
  btns.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === st.chosen)));
  const b = btns.find((x) => x.dataset.v === st.chosen);
  const th = st.$("#thumb");
  if (b) {
    th.style.width = b.offsetWidth + "px";
    th.style.transform = `translateX(${b.offsetLeft - 3}px)`;
  }
}

function emptyHTML(st) {
  const button = st.editable ? `<button type="button" class="btn primary" id="emptyCreate">Programar tarea</button>` : "";
  return `<div class="empty">${EMPTY_ICON}<strong>${esc(st.data.emptyMessage || "")}</strong><p>Programá la primera desde aquí o desde el formulario.</p>${button}</div>`;
}

function renderWeek(st, s, list) {
  const now = st.now;
  const days = [...Array(7)].map((_, i) => addD(s, i));
  const end = addD(s, 7);
  const items = list
    .map((e) => ({ e, t: effStart(st, e) }))
    .filter((x) => inRange(x.t, s, end));

  let h0 = H_MIN;
  let h1 = H_MAX;
  items.forEach(({ t }) => {
    h0 = Math.min(h0, t.getHours());
    h1 = Math.max(h1, t.getHours() + 1);
  });
  h1 = Math.min(24, h1);
  st.h0 = h0;
  st.h1 = h1;

  const prevScroll = st.$("#wkb") ? st.$("#wkb").scrollTop : null;

  const head = `<div class="wk-head"><div></div>${days
    .map((d) => `<div class="dh${same(d, now) ? " today" : ""}"><span class="dn">${DN[d.getDay()]}</span><span class="dd">${d.getDate()}</span></div>`)
    .join("")}</div>`;

  let hours = "";
  for (let h = h0; h < h1; h++) hours += `<div class="hl">${h === h0 ? "" : pad(h) + ":00"}</div>`;

  const cols = days
    .map((d) => {
      let slots = "";
      for (let h = h0; h < h1; h++) slots += `<div class="slot"></div>`;
      const we = d.getDay() === 0 || d.getDay() === 6 ? " we" : "";
      return `<div class="col${we}" data-date="${isoLocal(d)}">${slots}</div>`;
    })
    .join("");

  let evs = "";
  days.forEach((d, ci) => {
    const day = items.filter((x) => same(x.t, d)).sort((a, b) => a.t - b.t);
    const groups = [];
    let cur = [];
    day.forEach((x) => {
      if (cur.length && x.t - cur[0].t >= 45 * 60000) {
        groups.push(cur);
        cur = [];
      }
      cur.push(x);
    });
    if (cur.length) groups.push(cur);
    groups.forEach((g) => g.forEach((x, k) => {
      evs += evHTML(st, x.e, x.t, ci, k, g.length, h0);
    }));
  });

  let nowLine = "";
  const ni = days.findIndex((d) => same(d, now));
  if (ni >= 0 && now.getHours() >= h0 && now.getHours() < h1) {
    const top = ((now.getHours() - h0) * 60 + now.getMinutes()) * PX / 60;
    nowLine = `<div class="now" style="top:${top}px;left:calc(${ni}*100%/7);width:calc(100%/7)"></div>`;
  }

  st.$("#view").innerHTML = `<div class="wk">${head}<div class="wk-body" id="wkb"><div class="wk-grid"><div class="hours">${hours}</div>${cols}<div class="layer" id="layer">${nowLine}${evs}</div></div></div></div>`;

  const inWeek = now >= s && now < end;
  const initial = inWeek ? Math.max(0, (now.getHours() - 1 - h0) * PX) : 0;
  st.$("#wkb").scrollTop = prevScroll !== null ? prevScroll : initial;
}

function evHTML(st, e, t, ci, k, n, h0) {
  const p = posFor(t, ci, k, n, h0);
  const locked = isLocked(st, e);
  const pend = st.pending && st.pending.k === e.k;
  const label = `${e.title}, ${fmtDay(t)}, ${hm(t)}, ${kindText(e)}${locked ? ", ya ocurrió" : ""}`;
  const icons = `${e.series ? ICON_REP : ""}${locked ? ICON_LOCK : ""}`;
  return `<div class="ev${locked ? " locked" : ""}${pend ? " pending" : ""}" role="button" tabindex="0" aria-label="${esc(label)}" title="${locked ? "Ya ocurrió: no se puede mover" : ""}" data-k="${esc(e.k)}" data-t="${t.getTime()}" data-ci="${ci}" data-ot="${p.top}px" data-ol="${esc(p.left)}" data-ow="${esc(p.width)}" style="--c:${esc(e.border)};--bgc:${esc(e.bg)};--ct:${esc(e.text)};top:${p.top}px;left:${esc(p.left)};width:${esc(p.width)};height:34px"><div class="n">${esc(e.title)}</div><div class="t"><span class="tt">${hm(t)}</span>${icons}</div></div>`;
}

function renderMonth(st, first, list) {
  const start = monday(first);
  const cells = [];
  for (let i = 0; i < 42; i++) {
    const d = addD(start, i);
    if (i >= 35 && d.getMonth() !== first.getMonth() && i % 7 === 0) break;
    cells.push(d);
  }
  const body = cells
    .map((d) => {
      const day = list
        .filter((x) => same(effStart(st, x), d))
        .sort((a, b) => effStart(st, a) - effStart(st, b));
      const shown = day.slice(0, 3);
      const more = day.length - shown.length;
      const cls = [
        d.getMonth() !== first.getMonth() ? " out" : "",
        d.getDay() === 0 || d.getDay() === 6 ? " we" : "",
        same(d, st.now) ? " today" : "",
      ].join("");
      return `<div class="cell${cls}" data-date="${isoLocal(d)}"><span class="cd">${d.getDate()}</span>${shown
        .map((x) => lineHTML(st, x))
        .join("")}${more > 0 ? `<button type="button" class="more" data-more="${isoLocal(d)}">+${more} más</button>` : ""}</div>`;
    })
    .join("");
  st.$("#view").innerHTML = `<div class="mo"><div class="mo-head">${["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
    .map((x) => `<div>${x}</div>`)
    .join("")}</div><div class="mo-grid">${body}</div></div>`;
}

function lineHTML(st, x) {
  const t = effStart(st, x);
  return `<button type="button" class="line" data-k="${esc(x.k)}" data-t="${t.getTime()}" style="--c:${esc(x.border)}" aria-label="${esc(x.title)}, ${fmtDay(t)}, ${hm(t)}"><span class="dot"></span><span class="tm">${hm(t)}</span><span class="nm">${esc(x.title)}</span></button>`;
}

function renderAgenda(st, s, list) {
  let html = "";
  for (let i = 0; i < 7; i++) {
    const d = addD(s, i);
    const day = list
      .map((x) => ({ x, t: effStart(st, x) }))
      .filter((o) => same(o.t, d))
      .sort((a, b) => a.t - b.t);
    if (!day.length) continue;
    const today = same(d, st.now);
    html += `<div class="ag-day"><div class="ag-h${today ? " today" : ""}">${today ? "Hoy · " : ""}${DNL[d.getDay()]} ${d.getDate()} ${MN[d.getMonth()]}</div>${day
      .map((o) => `<div class="ag-row" role="button" tabindex="0" data-k="${esc(o.x.k)}" data-t="${o.t.getTime()}" style="--c:${esc(o.x.border)}" aria-label="${esc(o.x.title)}, ${hm(o.t)}, ${esc(kindText(o.x))}"><span class="tm">${hm(o.t)}</span><span class="bar"></span><span class="nm">${esc(o.x.title)}</span><span class="kd">${esc(kindText(o.x))}</span></div>`)
      .join("")}</div>`;
  }
  st.$("#view").innerHTML = `<div class="ag">${html || '<p class="ag-none">Sin ejecuciones en estos días.</p>'}</div>`;
}

/* ---------- navigation and range reporting ---------- */

function emitRange(st) {
  const [s, e] = rangeOf(st);
  const key = `${st.chosen}|${isoLocal(s)}|${isoLocal(e)}`;
  if (key === st.lastRange) return;
  st.lastRange = key;
  st.send("range", { view: st.chosen, start: isoLocal(s), end: isoLocal(e) });
}

function discardPending(st) {
  if (!st.pending) return;
  const p = st.pending;
  st.pending = null;
  st.send("cancel", { event_id: p.payload.event_id, series_id: p.payload.series_id });
}

function setView(st, v) {
  if (!VIEWS.includes(v) || v === st.chosen) return;
  closePop(st);
  discardPending(st);
  st.chosen = v;
  render(st);
}

function go(st, dir) {
  closePop(st);
  discardPending(st);
  if (dir === 0) st.anchor = new Date(st.now);
  else if (effView(st) === "month") st.anchor = new Date(st.anchor.getFullYear(), st.anchor.getMonth() + dir, 1);
  else st.anchor = addD(st.anchor, 7 * dir);
  render(st);
}

function onResize(st, entry) {
  if (!st.data) return;
  const w = entry.contentRect.width;
  if (!w || Math.abs(w - st.lastWidth) < 2) return;
  st.lastWidth = w;
  const auto = w < 720;
  if (auto === st.auto) return;
  st.auto = auto;
  closePop(st);
  render(st);
}

/* ---------- moves (drag, reschedule, confirm, cancel, revert) ---------- */

function requestMove(st, e, from, to) {
  if (to < st.now) return false;
  if (+from === +to) return false;
  const payload = movePayload(e, from, to);
  if (!e.series) {
    st.overrides.set(e.k, { from, to, sig: st.dataSig });
    st.send("move", { ...payload, mode: "once" });
  } else {
    // La serie se dibuja en su nueva posicion (con borde punteado) hasta que
    // el usuario confirma o cancela; el override sobrevive al rerun porque la
    // lista de eventos no cambia hasta que Python guarda.
    st.overrides.set(e.k, { from, to, sig: st.dataSig });
    st.pending = { k: e.k, from, to, payload, title: e.title };
    st.send("move", { ...payload, mode: "series" });
  }
  render(st);
  return true;
}

function confirmPending(st) {
  const p = st.pending;
  if (!p) return;
  st.send("confirm", p.payload);
  st.pending = null;
  st.overrides.set(p.k, { from: p.from, to: p.to, sig: st.dataSig });
  render(st);
}

function cancelPending(st) {
  const p = st.pending;
  if (!p) return;
  st.send("cancel", { event_id: p.payload.event_id, series_id: p.payload.series_id });
  revertGesture(st);
}

function findEl(st, k) {
  return [...st.root.querySelectorAll(".ev")].find((el) => el.dataset.k === k) || null;
}

// Anima de vuelta el evento pendiente o movido y luego lo redibuja desde los datos.
function revertGesture(st) {
  const sources = [...st.overrides.values()];
  if (st.pending) sources.push(st.pending);
  const finish = () => {
    st.pending = null;
    st.overrides.clear();
    render(st);
  };
  const moves = reduceMotion()
    ? []
    : sources
        .map((src) => ({ el: findEl(st, src.k), target: src.from ? weekTarget(st, src.from) : null }))
        .filter((m) => m.el && m.target);
  if (!moves.length) {
    finish();
    return;
  }
  moves.forEach(({ el, target }) => {
    el.classList.add("reverting");
    el.style.top = target.top + "px";
    el.style.left = target.left;
    el.style.width = target.width;
  });
  setTimeout(finish, 240);
}

function confirmHint(st, el, msg) {
  const layer = st.$("#layer");
  if (!layer) return;
  const hint = st.root.ownerDocument.createElement("div");
  hint.className = "droplabel bad";
  hint.textContent = msg;
  hint.style.top = el.style.top;
  hint.style.left = el.style.left;
  layer.appendChild(hint);
  setTimeout(() => hint.remove(), 1400);
}

/* ---------- pointer drag (week view) ---------- */

function onPointerDown(st, e) {
  if (e.button !== 0 || st.pending || e.target.closest(".pop")) return;
  const el = e.target.closest(".ev");
  if (!el || !st.$("#layer")) return;
  st.drag = { el, k: el.dataset.k, x: e.clientX, y: e.clientY, started: false };
}

function onPointerMove(st, e) {
  const d = st.drag;
  if (!d) return;
  const dx = e.clientX - d.x;
  const dy = e.clientY - d.y;
  if (!d.started) {
    if (Math.hypot(dx, dy) < 5) return;
    const ev = st.byKey.get(d.k);
    if (!ev || isLocked(st, ev)) {
      d.el.classList.remove("shake");
      void d.el.offsetWidth;
      d.el.classList.add("shake");
      confirmHint(st, d.el, ev && !ev.editable ? "Se edita desde el formulario" : "Ya ocurrió: no se puede mover");
      st.drag = null;
      return;
    }
    d.started = true;
    d.ev = ev;
    d.layer = st.$("#layer");
    d.ghost = d.el.cloneNode(true);
    d.ghost.classList.remove("pending", "locked", "shake");
    d.ghost.classList.add("ghost");
    d.ghost.removeAttribute("tabindex");
    d.ghost.removeAttribute("title");
    d.layer.appendChild(d.ghost);
    d.el.classList.add("src");
    d.label = st.root.ownerDocument.createElement("div");
    d.label.className = "droplabel";
    d.layer.appendChild(d.label);
    d.hl = st.root.ownerDocument.createElement("div");
    d.hl.className = "colhl";
    d.layer.appendChild(d.hl);
  }

  const [s] = rangeOf(st);
  const r = d.layer.getBoundingClientRect();
  const ci = clamp(Math.floor((e.clientX - r.left) / (r.width / 7)), 0, 6);
  const off = parseFloat(d.el.style.top) + dy;
  let mins = Math.round((off * 60 / PX) / SNAP) * SNAP + st.h0 * 60;
  mins = clamp(mins, st.h0 * 60, st.h1 * 60 - 30);
  const day = addD(s, ci);
  const to = new Date(day.getFullYear(), day.getMonth(), day.getDate(), Math.floor(mins / 60), mins % 60);
  d.to = to;
  const p = posFor(to, ci, 0, 1, st.h0);
  Object.assign(d.ghost.style, { top: p.top + "px", left: p.left, width: p.width });
  const tt = d.ghost.querySelector(".tt");
  if (tt) tt.textContent = hm(to);
  const bad = to < st.now;
  d.ghost.style.opacity = bad ? "0.5" : "1";
  d.label.textContent = bad
    ? "No se puede programar en el pasado"
    : `${capital(DN[to.getDay()])} ${to.getDate()} · ${hm(to)}`;
  d.label.classList.toggle("bad", bad);
  d.label.style.top = p.top + "px";
  d.label.style.left = `calc(${ci}*100%/7 + 100%/14)`;
  d.hl.style.left = `calc(${ci}*100%/7)`;
  d.hl.style.width = "calc(100%/7)";
}

function onPointerUp(st, _e) {
  const d = st.drag;
  if (!d) return;
  st.drag = null;
  if (!d.started) {
    const ev = st.byKey.get(d.k);
    if (ev) openEventPop(st, d.el, ev, new Date(Number(d.el.dataset.t)));
    return;
  }
  d.el.classList.remove("src");
  if (d.to && d.to >= st.now && +d.to !== +d.ev.start) {
    requestMove(st, d.ev, d.ev.start, d.to);
    return;
  }
  // Movimiento rechazado: el fantasma vuelve a su lugar y se elimina.
  const remove = () => {
    d.ghost.remove();
    d.label.remove();
    d.hl.remove();
  };
  if (reduceMotion()) {
    remove();
    return;
  }
  d.ghost.classList.add("reverting");
  d.ghost.style.top = d.el.style.top;
  d.ghost.style.left = d.el.style.left;
  d.ghost.style.width = d.el.style.width;
  setTimeout(remove, 240);
}

/* ---------- clicks, keys, double click ---------- */

function onClick(st, e) {
  if (e.target.closest(".pop")) return;
  const act = e.target.closest("[data-act]");
  if (act) {
    if (act.dataset.act === "confirm") confirmPending(st);
    else if (act.dataset.act === "cancel") cancelPending(st);
    return;
  }
  if (e.target.closest("#emptyCreate")) {
    st.send("create", { start: isoLocal(nowRounded(st)) });
    return;
  }
  const more = e.target.closest(".more");
  if (more) {
    openMorePop(st, more, more.dataset.more);
    return;
  }
  const item = e.target.closest(".line,.ag-row,.chip");
  if (item) {
    const ev = st.byKey.get(item.dataset.k);
    if (ev) openEventPop(st, item, ev, item.dataset.t ? new Date(Number(item.dataset.t)) : ev.start);
  }
}

function onDblClick(st, e) {
  if (e.target.closest(".pop,.ev,.line,.ag-row,.more,.chip")) return;
  const col = e.target.closest(".col[data-date]");
  if (col) {
    const r = col.getBoundingClientRect();
    const mins = clamp(Math.floor(((e.clientY - r.top) * 60 / PX) / SNAP) * SNAP + st.h0 * 60, st.h0 * 60, st.h1 * 60 - SNAP);
    const d = new Date(col.dataset.date);
    d.setHours(Math.floor(mins / 60), mins % 60, 0, 0);
    st.send("create", { start: isoLocal(d) });
    return;
  }
  const cell = e.target.closest(".cell[data-date]");
  if (cell) {
    const d = new Date(cell.dataset.date);
    d.setHours(9, 0, 0, 0);
    st.send("create", { start: isoLocal(d) });
  }
}

function onKey(st, e) {
  if (e.key === "Escape") {
    if (st.pop) closePop(st);
    return;
  }
  if (e.target.matches && e.target.matches("input")) return;
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "z") {
    e.preventDefault();
    st.send("undo", true);
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "Enter") {
    const el = e.target.closest ? e.target.closest(".ev,.ag-row,.line") : null;
    if (!el) return;
    e.preventDefault();
    const ev = st.byKey.get(el.dataset.k);
    if (ev) openEventPop(st, el, ev, el.dataset.t ? new Date(Number(el.dataset.t)) : ev.start);
    return;
  }
  const k = e.key.toLowerCase();
  if (k === "t") go(st, 0);
  else if (k === "w") setView(st, "week");
  else if (k === "m") setView(st, "month");
  else if (k === "a") setView(st, "agenda");
  else if (e.key === "ArrowLeft" && !e.target.closest(".seg")) go(st, -1);
  else if (e.key === "ArrowRight" && !e.target.closest(".seg")) go(st, 1);
}

/* ---------- popovers ---------- */

function closePop(st) {
  if (st.pop) {
    st.pop.remove();
    st.pop = null;
  }
}

function placePop(st, el, anchor) {
  st.root.appendChild(el);
  st.pop = el;
  const c = st.root.getBoundingClientRect();
  const a = anchor.getBoundingClientRect();
  const w = el.offsetWidth;
  let left;
  let top = a.top - c.top;
  if (a.right - c.left + 8 + w <= c.width - 8) {
    left = a.right - c.left + 8;
  } else if (a.left - c.left - 8 - w >= 8) {
    left = a.left - c.left - 8 - w;
  } else {
    left = Math.max(8, Math.min(c.width - w - 8, a.left - c.left));
    top = a.bottom - c.top + 8;
  }
  top = Math.max(8, Math.min(top, c.height - el.offsetHeight - 8));
  el.style.left = left + "px";
  el.style.top = top + "px";
  const f = el.querySelector("button,input");
  if (f) f.focus();
}

function newPop(st, kind, label) {
  const el = st.root.ownerDocument.createElement("div");
  el.className = "pop";
  el.dataset.kind = kind;
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-label", label);
  return el;
}

function actionsHTML(st, e, cont, past) {
  const note = cont ? "Se edita desde el formulario." : past ? "Ya ocurrió." : "";
  const reBtn = st.editable && !cont && !past ? `<button type="button" class="btn" data-act="reschedule">Reprogramar…</button>` : "";
  const del = e.source === "scheduler" ? `<button type="button" class="btn danger" data-act="delete">Eliminar</button>` : "";
  return `${note ? `<span class="note">${esc(note)}</span>` : ""}${reBtn}${del}`;
}

function openEventPop(st, anchor, e, t) {
  closePop(st);
  const cont = e.interval;
  const past = e.start < st.now;
  const el = newPop(st, "event", "Detalle de " + e.title);
  const when = cont ? e.props.next_run || "" : `${fmtDay(t)}, ${hm(t)}`;
  const detail = e.props.frequency_json
    ? `<details><summary>Ver frecuencia guardada</summary><pre>${esc(e.props.frequency_json)}</pre></details>`
    : "";
  el.innerHTML = `<h3><span class="dot" style="--c:${esc(e.border)}"></span>${esc(e.title)}</h3>
    <dl><dt>${cont ? "Próxima" : "Ejecución"}</dt><dd>${esc(when)}</dd><dt>Frecuencia</dt><dd>${esc(kindText(e))}</dd><dt>Origen</dt><dd>${esc(e.source || "—")}</dd></dl>${detail}
    <div class="acts" data-role="acts">${actionsHTML(st, e, cont, past)}</div>`;
  placePop(st, el, anchor);
  el.addEventListener("click", (ev) => popClick(st, el, e, t, ev));
  st.send("click", {
    id: e.id,
    series_id: e.seriesId,
    title: e.title,
    start: isoLocal(e.start),
    kind: e.kind,
    source: e.source,
  });
}

function popClick(st, el, e, t, ev) {
  const btn = ev.target.closest("[data-act]");
  if (!btn) return;
  const acts = el.querySelector('[data-role="acts"]');
  const kind = btn.dataset.act;
  if (kind === "reschedule") {
    const base = t || e.start;
    acts.innerHTML = `<div class="row"><input type="date" data-role="date" value="${isoDate(base)}" aria-label="Nueva fecha"><input type="time" step="900" data-role="time" value="${hm(base)}" aria-label="Nueva hora"><button type="button" class="btn primary" data-act="move">Mover</button></div><p class="warn" data-role="warn" hidden></p>`;
    const dateInput = el.querySelector('[data-role="date"]');
    if (dateInput) dateInput.focus();
  } else if (kind === "move") {
    const dateValue = el.querySelector('[data-role="date"]').value;
    const timeValue = el.querySelector('[data-role="time"]').value;
    const warn = el.querySelector('[data-role="warn"]');
    if (!dateValue || !timeValue) return;
    const [y, mo, da] = dateValue.split("-").map(Number);
    const [h, mi] = timeValue.split(":").map(Number);
    const to = new Date(y, mo - 1, da, h, mi);
    if (to < st.now) {
      warn.textContent = "No se puede programar en el pasado.";
      warn.hidden = false;
      return;
    }
    closePop(st);
    requestMove(st, e, e.start, to);
  } else if (kind === "delete") {
    acts.innerHTML = `<p class="warn">¿Eliminar <b>${esc(e.title)}</b>? ${e.series ? "Se borran todas sus ejecuciones." : "Se borra esta ejecución."}</p><div class="acts"><button type="button" class="btn" data-act="delete-no">Cancelar</button><button type="button" class="btn danger solid" data-act="delete-yes">Eliminar</button></div>`;
  } else if (kind === "delete-no") {
    closePop(st);
  } else if (kind === "delete-yes") {
    closePop(st);
    st.send("delete", { series_id: e.seriesId, event_id: e.id, title: e.title });
  }
}

function openMorePop(st, anchor, iso) {
  closePop(st);
  const d = new Date(iso);
  const list = st.events
    .filter((x) => !x.interval && !st.hidden.has(x.group) && same(effStart(st, x), d))
    .sort((a, b) => effStart(st, a) - effStart(st, b));
  const el = newPop(st, "more", `Operaciones del ${fmtDay(d)}`);
  el.innerHTML = `<h3>${DNL[d.getDay()]} ${d.getDate()} ${MN[d.getMonth()]}</h3>${list
    .map((x) => {
      const t = effStart(st, x);
      return `<button type="button" class="line" data-k="${esc(x.k)}" data-t="${t.getTime()}" style="--c:${esc(x.border)}"><span class="dot"></span><span class="tm">${hm(t)}</span><span class="nm">${esc(x.title)}</span></button>`;
    })
    .join("")}`;
  placePop(st, el, anchor);
  el.addEventListener("click", (ev) => {
    const b = ev.target.closest(".line");
    if (!b) return;
    const x = st.byKey.get(b.dataset.k);
    if (x) openEventPop(st, anchor, x, new Date(Number(b.dataset.t)));
  });
}

function openFilter(st) {
  closePop(st);
  const el = newPop(st, "filter", "Filtrar operaciones");
  const rows = st.groups.length
    ? st.groups
        .map((g) => `<label><input type="checkbox" data-g="${esc(g.name)}" ${st.hidden.has(g.name) ? "" : "checked"}><span class="dot" style="--c:${esc(g.color)}"></span>${esc(g.name || "Sin grupo")}</label>`)
        .join("")
    : '<p class="warn">No hay grupos para filtrar.</p>';
  el.innerHTML = `<h3>Mostrar grupos</h3>${rows}`;
  placePop(st, el, st.$("#filterBtn"));
  el.addEventListener("change", (ev) => {
    const g = ev.target.dataset.g;
    if (g === undefined) return;
    if (ev.target.checked) st.hidden.delete(g);
    else st.hidden.add(g);
    render(st);
  });
}
