/* =====================================================================
   scrava_widgets.DataTable — frontend (self-contained ES module).

   Rendered by st.components.v2, so:
     - component.data      -> payload sent from Python
     - component.parentElement -> Shadow DOM root (isolate_styles=True)
     - setTriggerValue(k,v)-> one-shot events for commits and column buttons

   Data model
     ctx.rows     : base rows from Python (payload field "rows"), MUTABLE.
                    Added rows are pushed at the end and tracked in ctx.added.
     ctx.deleted  : Set of row indices removed locally.
     ctx.view     : array of row indices after filtering + sorting
     ctx.dirty    : uncommitted text being typed ("{ri}:{col}" -> string)

   Typing, filtering and sorting happen locally. Confirming an edit or
   adding/deleting a row sends setTriggerValue("save", snapshot) to Python.
   Formula columns are read-only and recomputed locally as cells change.
   ===================================================================== */

const instances = new Map();

/* ---------------------------------------------------------------- helpers */

function dtNum(v) {
  if (v === null || v === undefined || v === "") return NaN;
  if (typeof v === "boolean") return v ? 1 : 0;
  if (typeof v === "number") return Number.isFinite(v) ? v : NaN;
  if (typeof v === "string") {
    const t = parseFloat(v.replace(",", "."));
    return Number.isNaN(t) ? NaN : t;
  }
  const n = Number(v);
  return Number.isFinite(n) ? n : NaN;
}

function isNum(a) {
  return typeof a === "number" && Number.isFinite(a);
}

function dtAdd(a, b) {
  if (a == null) return b;
  if (b == null) return a;
  if (isNum(a) && isNum(b)) return a + b;
  return String(a === null || a === undefined ? "" : a) +
    String(b === null || b === undefined ? "" : b);
}

function dtDiv(a, b) { return b === 0 ? NaN : a / b; }
function dtMod(a, b) { return b === 0 ? NaN : a % b; }
function dtFloorDiv(a, b) { return b === 0 ? NaN : Math.floor(a / b); }
function dtRound(v, p) {
  if (p === undefined) return Math.round(v);
  const f = Math.pow(10, p);
  return Math.round(v * f) / f;
}

function numOrStr(a, b) {
  if (typeof a === "string" || typeof b === "string" || !isNum(dtNum(a)) || !isNum(dtNum(b))) {
    return [String(a === null || a === undefined ? "" : a),
      String(b === null || b === undefined ? "" : b)];
  }
  return [dtNum(a), dtNum(b)];
}
function dtEq(a, b) { const r = numOrStr(a, b); return r[0] === r[1]; }
function dtNe(a, b) { const r = numOrStr(a, b); return r[0] !== r[1]; }
function dtLt(a, b) { const r = numOrStr(a, b); return r[0] < r[1]; }
function dtLte(a, b) { const r = numOrStr(a, b); return r[0] <= r[1]; }
function dtGt(a, b) { const r = numOrStr(a, b); return r[0] > r[1]; }
function dtGte(a, b) { const r = numOrStr(a, b); return r[0] >= r[1]; }

function fmtNumber(v, fmt) {
  if (v === null || v === undefined || !Number.isFinite(v)) return "";
  if (!fmt) return String(v);
  const m = /%([.,]?)(\d*)\.(\d+)f/.exec(fmt);
  if (m) {
    const dec = parseInt(m[3], 10);
    if (m[1] === ",") {
      return v.toLocaleString(undefined, {
        minimumFractionDigits: dec,
        maximumFractionDigits: dec,
      });
    }
    return v.toFixed(dec);
  }
  if (/%.0f/.test(fmt)) return String(Math.round(v));
  if (/%d/.test(fmt)) return String(Math.trunc(v));
  return String(v);
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function schedule(ctx, key, ms, fn) {
  if (ctx.timers[key] !== null) clearTimeout(ctx.timers[key]);
  ctx.timers[key] = setTimeout(() => {
    ctx.timers[key] = null;
    try { fn(); } catch (err) { console.error("DataTable:", err); }
  }, ms);
}

function makeCtx() {
  return {
    key: null,
    component: null,
    root: null,
    scrollEl: null,
    rev: -1,
    config: [],
    columnGroups: [],             // [{label, columns:[...]}] encabezado agrupado
    frozenColumns: 0,             // columnas iniciales fijas al scroll horizontal
    resizable: false,             // drag para ajustar ancho de columnas
    colWidths: {},                // nombre de columna -> ancho en px
    frozenLefts: [],              // offsets left de las columnas fijas
    totalsRow: {},                // {columna: spec} fila de totales opcional
    fcByCol: {},                  // formulaColName -> compiled fn
    depClosure: new Map(),        // baseCol -> [formula cols affected]
    formulaOrder: [],             // topo order of formula columns
    isComputed: new Set(),        // names of computed columns
    reactionsByCol: {},           // editedColName -> [{target, deps, fn}]
    rows: [],
    view: [],
    viOf: new Map(),              // rowIndex -> viewIndex
    filters: {},
    sort: [],
    numRows: "fixed",
    edition: true,
    dirty: {},                    // "{ri}:{col}" -> raw text being typed
    deleted: new Set(),           // row indices removed locally
    added: [],                    // new rows appended locally
    baseCount: 0,                 // number of base rows (from last payload)
    saveLabel: "Guardar",
    lastFocus: null,              // {ri, col}
    selection: null,              // selected row index
    timers: { live: null, save: null, filter: null },
  };
}

/* ------------------------------------------------------------ formula fns */

function compileExpr(spec) {
  if (!spec || !spec.js) return null;
  try {
    return new Function(
      "row", "dtNum", "dtAdd", "dtDiv", "dtMod", "dtFloorDiv",
      "dtRound", "dtEq", "dtNe", "dtLt", "dtLte", "dtGt", "dtGte",
      "return (" + spec.js + ");"
    );
  } catch (e) {
    return null;
  }
}

function compileFormula(col) {
  return col && col.formula ? compileExpr(col.formula) : null;
}

function buildFormulaCache(ctx) {
  ctx.isComputed = new Set();
  ctx.fcByCol = {};
  ctx.formulaOrder = [];
  ctx.depClosure = new Map();
  const byDep = {};
  const DEPS = ctx.config.filter((c) => c.computed && c.formula);
  for (const col of DEPS) {
    ctx.isComputed.add(col.name);
    ctx.fcByCol[col.name] = compileFormula(col);
    byDep[col.name] = col.formula.deps || [];
  }
  const state = {};
  const visit = (n) => {
    if (state[n] === 2) return;
    if (state[n] === 1) return;
    state[n] = 1;
    (byDep[n] || []).forEach((d) => { if (byDep[d]) visit(d); });
    state[n] = 2;
    ctx.formulaOrder.push(n);
  };
  Object.keys(byDep).forEach(visit);

  for (const col of ctx.config) {
    const closure = [];
    let changed = true;
    while (changed) {
      changed = false;
      for (const f of DEPS) {
        if (closure.includes(f.name)) continue;
        const deps = f.formula.deps || [];
        if (deps.includes(col.name) || deps.some((d) => closure.includes(d))) {
          closure.push(f.name);
          changed = true;
        }
      }
    }
    ctx.depClosure.set(col.name, closure);
  }

  ctx.reactionsByCol = {};
  for (const col of ctx.config) {
    if (!col.on_edit || !col.on_edit.length) continue;
    ctx.reactionsByCol[col.name] = col.on_edit.map((r) => ({
      target: r.target,
      deps: r.deps || [],
      fn: compileExpr(r),
    }));
  }
}

function liveValue(ctx, ri, colName) {
  const d = ctx.dirty[ri + ":" + colName];
  if (d === undefined) return ctx.rows[ri][colName];
  const col = ctx.config.find((c) => c.name === colName);
  if (col && col.not_null && (d === null || String(d).trim() === "")) {
    return col.type === "Number" ? 0 : "-";
  }
  return d;
}

function evalFormula(ctx, col, ri) {
  const fn = ctx.fcByCol[col.name];
  if (!fn) return null;
  const row = {};
  (col.formula.deps || []).forEach((d) => { row[d] = liveValue(ctx, ri, d); });
  let v = NaN;
  try {
    v = fn(row, dtNum, dtAdd, dtDiv, dtMod, dtFloorDiv, dtRound,
      dtEq, dtNe, dtLt, dtLte, dtGt, dtGte);
  } catch (e) { v = NaN; }
  if (typeof v === "number" && !Number.isFinite(v)) return null;
  return v;
}

function recalcRows(ctx, rowIdxList) {
  const formulas = ctx.formulaOrder.map((name) => ctx.config.find((c) => c.name === name));
  for (const ri of rowIdxList) {
    for (const col of formulas) {
      ctx.rows[ri][col.name] = evalFormula(ctx, col, ri);
    }
  }
}

/* Fast path: only recompute the formula columns affected by an edit,
   in dependency order, for the minimal set of rows. */
function recalcAffected(ctx, ri, baseCol) {
  const affected = ctx.depClosure.get(baseCol) || [];
  if (!affected.length) return;
  const ordered = ctx.formulaOrder.filter((f) => affected.includes(f));
  for (const f of ordered) {
    const col = ctx.config.find((c) => c.name === f);
    if (!col) continue;
    ctx.rows[ri][f] = evalFormula(ctx, col, ri);
  }
  updateComputedCells(ctx, [ri]);
}

/* Columnas "driver" (on_edit): se disparan solo cuando el usuario tipea en
   ESTA columna puntual, escriben en otra(s) columna(s) editable(s) y NO
   vuelven a dispararse en cadena (solo cascadean a fórmulas de solo lectura
   vía recalcAffected). Si el resultado es None/NaN, no tocan el destino. */
function applyReactions(ctx, ri, sourceCol) {
  const reactions = ctx.reactionsByCol[sourceCol];
  if (!reactions || !reactions.length) return;
  for (const r of reactions) {
    if (!r.fn) continue;
    const row = {};
    r.deps.forEach((d) => { row[d] = liveValue(ctx, ri, d); });
    let v;
    try {
      v = r.fn(row, dtNum, dtAdd, dtDiv, dtMod, dtFloorDiv, dtRound,
        dtEq, dtNe, dtLt, dtLte, dtGt, dtGte);
    } catch (e) { continue; }
    if (v === null || v === undefined) continue;
    if (typeof v === "number" && !Number.isFinite(v)) continue;
    ctx.rows[ri][r.target] = v;
    delete ctx.dirty[ri + ":" + r.target];
    const el = ctx.root.querySelector(
      `.dt-input[data-ri="${ri}"][data-c="${cssEsc(r.target)}"]`
    );
    if (el) {
      const targetCol = ctx.config.find((c) => c.name === r.target);
      if (el.type === "checkbox") el.checked = !!v;
      else el.value = targetCol && targetCol.type === "Number"
        ? fmtNumber(dtNum(v), targetCol.format) : String(v);
    }
    recalcAffected(ctx, ri, r.target);
  }
}

function updateComputedCells(ctx, rowIdxList) {
  const offset = ctx.numRows === "dynamic" ? 1 : 0;
  const tbody = ctx.root.querySelector(".dt-tbody");
  if (!tbody) return;
  for (const ri of rowIdxList) {
    const tr = tbody.querySelector('tr[data-ri="' + ri + '"]');
    if (!tr) continue;
    ctx.config.forEach((col, ci) => {
      if (!ctx.isComputed.has(col.name)) return;
      const td = tr.children[offset + ci];
      if (!td) return;
      td.innerHTML = computedHtml(ctx, col, ctx.rows[ri][col.name]);
    });
  }
}

/* --------------------------------------------------------------- sorting */

function compareRows(ctx, a, b, sortSpec) {
  const col = ctx.config.find((c) => c.name === sortSpec.col);
  const va = ctx.rows[a][sortSpec.col];
  const vb = ctx.rows[b][sortSpec.col];
  const na = va === null || va === undefined || va === "";
  const nb = vb === null || vb === undefined || vb === "";
  if (na && nb) return 0;
  if (na) return 1;
  if (nb) return -1;
  let r;
  if (col && col.type === "Number") {
    r = dtNum(va) - dtNum(vb);
    if (Number.isNaN(r)) r = 0;
  } else if (col && col.type === "Checkbox") {
    r = (va ? 1 : 0) - (vb ? 1 : 0);
  } else {
    r = String(va).localeCompare(String(vb), undefined, {
      numeric: true, sensitivity: "base",
    });
  }
  return sortSpec.dir === "asc" ? r : -r;
}

function passesFilters(ctx, ri) {
  for (const c in ctx.filters) {
    const q = ctx.filters[c];
    if (!q) continue;
    const s = (ctx.rows[ri][c] === null || ctx.rows[ri][c] === undefined)
      ? "" : String(ctx.rows[ri][c]);
    if (!s.toLowerCase().includes(String(q).toLowerCase())) return false;
  }
  return true;
}

function computeView(ctx) {
  const idx = [];
  for (let i = 0; i < ctx.rows.length; i += 1) {
    if (ctx.deleted.has(i)) continue;
    if (passesFilters(ctx, i)) idx.push(i);
  }
  if (ctx.sort.length) {
    idx.sort((a, b) => {
      for (const spec of ctx.sort) {
        const r = compareRows(ctx, a, b, spec);
        if (r !== 0) return r;
      }
      return 0;
    });
  }
  return idx;
}

/* ---------------------------------------------------------------- render */

function sortMark(ctx, colName) {
  const hits = ctx.sort
    .map((s, i) => [s, i])
    .filter(([s]) => s.col === colName);
  if (!hits.length) return "";
  const [spec, idx] = hits[hits.length - 1];
  const arrow = spec.dir === "asc" ? "▲" : "▼";
  return `<span class="dt-sort-mark">${arrow}</span>` +
    (ctx.sort.length > 1 ? `<span class="dt-sort-idx">${idx + 1}</span>` : "");
}

function editableMark(col, ctx) {
  if (!(col.editable && ctx.edition)) return "";
  return `<span class="dt-editable-mark" title="Columna editable" aria-label="Columna editable">
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M4 16.5V20h3.5L18.8 8.7l-3.5-3.5L4 16.5Z"></path>
      <path d="m14.5 6.5 3.5 3.5M4 20l3.5-.5L19.5 7.5a1.4 1.4 0 0 0 0-2l-1-1a1.4 1.4 0 0 0-2 0L4.5 16.5 4 20Z"></path>
    </svg>
  </span>`;
}

function filterCell(ctx, col) {
  const value = escapeHtml(ctx.filters[col.name] || "");
  return `
    <div class="dt-filter-cell">
      <input class="dt-filter-input" data-fc="${escapeHtml(col.name)}"
             type="text" value="${value}"
             placeholder="Filtrar…" spellcheck="false" />
      <span class="dt-filter-x" data-fc-clear="${escapeHtml(col.name)}" title="Limpiar">×</span>
    </div>`;
}

function computedHtml(ctx, col, v) {
  const text = (v === null || v === undefined) ? ""
    : (col.type === "Number" ? fmtNumber(dtNum(v), col.format) : String(v));
  return `<span class="dt-computed"><span class="dt-fx">ƒ</span>` +
    `<span class="dt-cval">${escapeHtml(text)}</span></span>`;
}

function optionsMatches(value, options) {
  const s = value === null || value === undefined ? "" : String(value);
  return options.some((o) => String(o) === s);
}

function cellHtml(ctx, col, ri, v, isComputed) {
  if (isComputed) return computedHtml(ctx, col, v);
  const editable = col.editable && ctx.edition;

  const ep = escapeHtml;

  switch (col.type) {
    case "Checkbox":
      if (editable) {
        const checked = v ? "checked" : "";
        return `<input class="dt-input dt-checkbox" data-ri="${ri}" data-c="${ep(col.name)}"
                       type="checkbox" ${checked} />`;
      }
      return `<span class="dt-checkbox-readonly">${v ? "☑" : "☐"}</span>`;

    case "SelectBox":
      if (editable) {
        let opts = (col.options || []).map((o) =>
          `<option value="${ep(o)}" ${String(o) === String(v) ? "selected" : ""}>${ep(o)}</option>`);
        const cur = v === null || v === undefined ? "" : String(v);
        if (!optionsMatches(cur, col.options || [])) {
          opts = [`<option value="${ep(cur)}" selected>${ep(cur)}</option>`].concat(opts);
        }
        return `<select class="dt-input dt-select" data-ri="${ri}" data-c="${ep(col.name)}">${opts.join("")}</select>`;
      }
      return `<span class="dt-cell">${ep(v === null || v === undefined ? "" : String(v))}</span>`;

    case "Multiselect":
      if (editable) {
        const list = Array.isArray(v) ? v : [];
        const opts = (col.options || []).map((o) =>
          `<option value="${ep(o)}" ${list.map(String).includes(String(o)) ? "selected" : ""}>${ep(o)}</option>`);
        return `<select class="dt-input dt-select dt-multi" multiple data-ri="${ri}" data-c="${ep(col.name)}">${opts.join("")}</select>`;
      }
      return `<span class="dt-cell">${ep(Array.isArray(v) ? v.join(", ") : "")}</span>`;

    case "Date":
    case "Time":
    case "DateTime":
      if (editable) {
        const typeMap = { Date: "date", Time: "time", DateTime: "datetime-local" };
        const val = v === null || v === undefined ? "" : String(v);
        return `<input class="dt-input" type="${typeMap[col.type]}"
                       data-ri="${ri}" data-c="${ep(col.name)}" value="${ep(val)}" />`;
      }
      return `<span class="dt-cell">${ep(v === null || v === undefined ? "" : String(v))}</span>`;

    case "Link":
      if (editable) {
        return `<input class="dt-input" type="text"
                       data-ri="${ri}" data-c="${ep(col.name)}"
                       value="${ep(v === null || v === undefined ? "" : String(v))}" spellcheck="false" />`;
      }
      {
        const url = (v === null || v === undefined) ? "" : String(v);
        if (!url) return `<span class="dt-cell dt-empty">—</span>`;
        const target = col.target || "_blank";
        return `<a class="dt-link" href="${ep(url)}" target="${ep(target)}">${ep(url)}</a>`;
      }

    case "Button":
      {
        const label = col.label || col.name;
        const riE = ri;
        return `<button class="dt-btn" type="button" data-btn="${riE}" data-c="${ep(col.name)}">${ep(label)}</button>`;
      }

    case "Progress":
      {
        const mn = col.min_value || 0;
        const mx = col.max_value || 100;
        const n = dtNum(v);
        const pct = Number.isFinite(n)
          ? Math.max(0, Math.min(100, ((n - mn) / (mx - mn || 1)) * 100)) : 0;
        return `<span class="dt-progress"><span class="dt-progress-fill" style="width:${pct.toFixed(1)}%"></span></span>`;
      }

    case "Number":
      if (editable) {
        const text = (v === null || v === undefined) ? ""
          : (typeof v === "number" ? fmtNumber(v, col.format) : String(v));
        return `<input class="dt-input dt-num" inputmode="decimal"
                       data-ri="${ri}" data-c="${ep(col.name)}"
                       value="${ep(text)}" spellcheck="false" />`;
      }
      return `<span class="dt-cell">${ep(fmtNumber(dtNum(v), col.format))}</span>`;

    default: // Text / Generic
      if (editable) {
        return `<input class="dt-input" type="text"
                       data-ri="${ri}" data-c="${ep(col.name)}"
                       value="${ep(v === null || v === undefined ? "" : String(v))}" spellcheck="false" />`;
      }
      return `<span class="dt-cell">${ep(v === null || v === undefined ? "" : String(v))}</span>`;
  }
}

function rowTr(ctx, ri) {
  const dyn = ctx.numRows === "dynamic";
  const row = ctx.rows[ri];
  const sel = ctx.selection === ri ? " dt-selected" : "";
  const tds = [];
  if (dyn) {
    const frozen = ctx.frozenColumns > 0 ? " dt-frozen" : "";
    tds.push(`<td class="dt-ctrl-cell${frozen}"><button class="dt-del" type="button"
               data-del="${ri}" title="Eliminar fila">✕</button></td>`);
  }
  ctx.config.forEach((col, ci) => {
    const dirty = ctx.dirty[ri + ":" + col.name];
    const v = dirty !== undefined ? dirty : row[col.name];
    const isFrozen = ci < ctx.frozenColumns;
    const frozenClass = isFrozen ? " dt-frozen" : "";
    const frozenAttr = isFrozen ? ` data-frozen-index="${ci}"` : "";
    tds.push(`<td class="dt-cell dt-type-${col.type.toLowerCase()}${frozenClass}"${frozenAttr} data-ri="${ri}" data-c="${escapeHtml(col.name)}">` +
      cellHtml(ctx, col, ri, v, ctx.isComputed.has(col.name)) + `</td>`);
  });
  return `<tr data-ri="${ri}" class="${sel.trim()}">${tds.join("")}</tr>`;
}

function initColumnWidths(ctx) {
  const previous = ctx.colWidths || {};
  const widths = {};
  ctx.config.forEach((col) => {
    const stored = Number(previous[col.name]);
    widths[col.name] = stored > 30 ? stored : (Number(col.width) || 100);
  });
  if (ctx.resizable) {
    try {
      const saved = JSON.parse(
        localStorage.getItem("scrava-dt-widths:" + ctx.key) || "{}"
      );
      ctx.config.forEach((col) => {
        if (Number(saved[col.name]) > 30) {
          widths[col.name] = Number(saved[col.name]);
        }
      });
    } catch (err) { /* localStorage no disponible */ }
  }
  ctx.colWidths = widths;
}

function saveColumnWidths(ctx) {
  if (!ctx.resizable) return;
  try {
    localStorage.setItem(
      "scrava-dt-widths:" + ctx.key,
      JSON.stringify(ctx.colWidths)
    );
  } catch (err) { /* localStorage no disponible */ }
}

function applyFrozenOffsets(ctx) {
  if (!ctx.frozenColumns || !ctx.root) return;
  const dyn = ctx.numRows === "dynamic";
  const colEls = ctx.root.querySelectorAll("colgroup col");
  let left = 0;
  if (dyn) {
    left = 38;
    ctx.root
      .querySelectorAll(".dt-frozen.dt-ctrl, .dt-frozen.dt-ctrl-cell")
      .forEach((el) => { el.style.left = "0px"; });
  }
  const lefts = [];
  for (let i = 0; i < ctx.frozenColumns; i += 1) {
    const colEl = colEls[i + (dyn ? 1 : 0)];
    const width = colEl ? parseFloat(colEl.style.width) || 100 : 100;
    lefts.push(left);
    left += width;
  }
  ctx.frozenLefts = lefts;
  ctx.root.querySelectorAll(".dt-frozen[data-frozen-index]").forEach((el) => {
    const index = Number(el.dataset.frozenIndex);
    if (index >= 0 && index < lefts.length) {
      el.style.left = lefts[index] + "px";
    }
  });
  ctx.root
    .querySelectorAll(".dt-frozen[data-frozen-group]")
    .forEach((el) => { el.style.left = "0px"; });
}

function totalSum(ctx, columnName) {
  let total = 0;
  ctx.view.forEach((ri) => {
    const value = dtNum(liveValue(ctx, ri, columnName));
    if (Number.isFinite(value)) total += value;
  });
  return total;
}

function updateTotals(ctx) {
  const foot = ctx.root.querySelector(".dt-tfoot");
  if (!foot) return;
  const specs = ctx.totalsRow || {};
  const dyn = ctx.numRows === "dynamic";
  const cells = [];
  if (dyn) cells.push(`<td class="dt-total dt-ctrl"></td>`);
  ctx.config.forEach((col, ci) => {
    const spec = specs[col.name];
    const frozen = ci < ctx.frozenColumns;
    let classes = "dt-total";
    if (frozen) classes += " dt-frozen";
    if (spec && spec.type === "label") classes += " dt-total-label";
    const attr = frozen ? ` data-frozen-index="${ci}"` : "";
    let text = "";
    if (spec) {
      if (spec.type === "label") {
        text = spec.value === undefined || spec.value === null ? "" : String(spec.value);
      } else if (spec.type === "sum") {
        text = fmtNumber(totalSum(ctx, col.name), col.format);
      } else if (spec.type === "ratio") {
        const numerator = totalSum(ctx, spec.numerator);
        const denominator = totalSum(ctx, spec.denominator);
        const multiplier = spec.multiplier === undefined ? 1 : Number(spec.multiplier);
        text = denominator
          ? fmtNumber((numerator / denominator) * multiplier, col.format)
          : fmtNumber(0, col.format);
      }
    }
    cells.push(
      `<td class="${classes}"${attr} data-total-col="${escapeHtml(col.name)}">${escapeHtml(text)}</td>`
    );
  });
  foot.innerHTML = `<tr>${cells.join("")}</tr>`;
}

function groupHeadHtml(ctx) {
  if (!ctx.columnGroups || !ctx.columnGroups.length) return "";
  const cells = [];
  if (ctx.numRows === "dynamic") {
    const frozen = ctx.frozenColumns > 0 ? " dt-frozen" : "";
    cells.push(`<th class="dt-group dt-ctrl${frozen}"></th>`);
  }
  let seenColumns = 0;
  ctx.columnGroups.forEach((group) => {
    const columns = Array.isArray(group.columns) ? group.columns : [];
    const label = group.label === undefined || group.label === null ? "" : group.label;
    const groupIsFrozen =
      ctx.frozenColumns > 0 &&
      seenColumns < ctx.frozenColumns &&
      seenColumns + columns.length <= ctx.frozenColumns;
    const frozenClass = groupIsFrozen ? " dt-frozen" : "";
    const frozenAttr = groupIsFrozen ? ' data-frozen-group="1"' : "";
    cells.push(
      `<th class="dt-group${frozenClass}"${frozenAttr} colspan="${columns.length}">${escapeHtml(label)}</th>`
    );
    seenColumns += columns.length;
  });
  return `<tr class="dt-groups">${cells.join("")}</tr>`;
}

function tableFrameHtml(ctx) {
  const dyn = ctx.numRows === "dynamic";
  const totalCols = ctx.config.length + (dyn ? 1 : 0);
  const fixedLayout = ctx.resizable || ctx.frozenColumns > 0;

  const colgroupCells = [];
  if (fixedLayout) {
    if (dyn) colgroupCells.push(`<col style="width:38px">`);
    ctx.config.forEach((col) => {
      const width = ctx.colWidths[col.name] || col.width || 100;
      colgroupCells.push(`<col data-col="${escapeHtml(col.name)}" style="width:${width}px">`);
    });
  }
  const colgroup = fixedLayout
    ? `<colgroup>${colgroupCells.join("")}</colgroup>`
    : "";

  const headCols = [];
  const filterCols = [];
  if (dyn) {
    const frozen = ctx.frozenColumns > 0 ? " dt-frozen" : "";
    headCols.push(`<th class="dt-ctrl${frozen}" style="width:38px"></th>`);
    filterCols.push(`<th class="dt-ctrl${frozen}"></th>`);
  }
  ctx.config.forEach((col, ci) => {
    const w = fixedLayout ? "" : (col.width ? `width:${col.width}px` : "");
    const isFrozen = ci < ctx.frozenColumns;
    const frozenClass = isFrozen ? " dt-frozen" : "";
    const frozenAttr = isFrozen ? ` data-frozen-index="${ci}"` : "";
    const resizeHandle = ctx.resizable
      ? `<span class="dt-resize" data-resize-col="${ci}" title="Ajustar ancho"></span>`
      : "";
    headCols.push(`<th class="${frozenClass.trim()}" style="${w}" ${frozenAttr} data-sort-col="${escapeHtml(col.name)}">
        <div class="dt-th"><span class="dt-th-label">${escapeHtml(col.label || col.name)}</span>
        ${editableMark(col, ctx)}
        <span class="dt-th-marks">${sortMark(ctx, col.name)}</span></div>
        ${resizeHandle}
      </th>`);
    filterCols.push(`<th class="${frozenClass.trim()}" ${frozenAttr}>${filterCell(ctx, col)}</th>`);
  });

  const headHtml = `<thead>
      ${groupHeadHtml(ctx)}
      <tr class="dt-head">${headCols.join("")}</tr>
      <tr class="dt-filters">${filterCols.join("")}</tr>
    </thead>`;

  const footer = [];
  footer.push(`<span class="dt-count">${ctx.view.length} de ${ctx.rows.length} filas</span>`);
  const actions = [];
  if (dyn) {
    actions.push(`<button class="dt-add" type="button">+ Agregar fila</button>`);
  }
  if (actions.length) {
    footer.push(`<span class="dt-actions">${actions.join("")}</span>`);
  }
  const totalsFoot = Object.keys(ctx.totalsRow || {}).length
    ? `<tfoot class="dt-tfoot"></tfoot>`
    : "";

  return `
    <div class="dt-scroll">
      <table class="dt-table${fixedLayout ? " dt-fixed" : ""}">${colgroup}${headHtml}<tbody class="dt-tbody"></tbody>${totalsFoot}</table>
    </div>
    <div class="dt-footer">${footer.join("")}</div>`;
}

/* The header (incl. filter inputs) and footer are static per payload: built
   once on adopt. Only the <tbody> virtual window is re-filled on filter/sort/
   scroll/selection changes, so a filter keystroke never destroys the focused
   <input> (before, the whole innerHTML was reassigned and the cursor died). */
function buildTableFrame(ctx) {
  ctx.root.innerHTML = tableFrameHtml(ctx);
  ctx.scrollEl = ctx.root.querySelector(".dt-scroll");
  applyFrozenOffsets(ctx);
}

function renderSortMarks(ctx) {
  if (!ctx.root) return;
  ctx.config.forEach((col) => {
    const th = ctx.root.querySelector(`th[data-sort-col="${cssEsc(col.name)}"]`);
    if (!th) return;
    const box = th.querySelector(".dt-th-marks");
    if (box) box.innerHTML = sortMark(ctx, col.name);
  });
}

function render(ctx) {
  ctx.view = computeView(ctx);
  ctx.viOf = new Map(ctx.view.map((ri, vi) => [ri, vi]));
  renderSortMarks(ctx);
  updateRows(ctx);
  updateTotals(ctx);
  applyFrozenOffsets(ctx);
  const count = ctx.root.querySelector(".dt-count");
  if (count) count.textContent = `${ctx.view.length} de ${ctx.rows.length} filas`;
  restoreFocus(ctx);
}

/* Cada rebuild del <tbody> reemplaza su innerHTML, lo que destruye el input
   enfocado. Sin capturar antes el estado del foco, un rebuild (filtro, sort,
   selección o rerun) deja el cursor en <body> y obliga a volver a hacer click
   para seguir editando. */
function captureCaret(ctx) {
  const tree = ctx.root.getRootNode ? ctx.root.getRootNode() : null;
  const act = tree && tree.activeElement ? tree.activeElement : null;
  if (!act || !act.dataset || act.dataset.ri === undefined ||
      act.dataset.c === undefined) return null;
  return {
    ri: parseInt(act.dataset.ri, 10),
    col: act.dataset.c,
    start: act.selectionStart,
    end: act.selectionEnd,
    dir: act.selectionDirection,
  };
}

/* Enfoca una celda. Con `caret` restaura la posición exacta del cursor; sin
   él selecciona todo el contenido, que es lo correcto al navegar a una celda
   nueva (Enter/flechas) para que el tipeo siguiente reemplace el valor. */
function focusCell(ctx, ri, col, caret) {
  const el = ctx.root.querySelector(
    `.dt-input[data-ri="${ri}"][data-c="${cssEsc(col)}"]`
  );
  if (!el) return;
  /* preventScroll es obligatorio: sin él el browser hace scroll-into-view para
     mostrar el elemento enfocado y pelea con el scroll del usuario. Al
     scrollear, cada rebuild re-enfocaba la celda y eso devolvía el scrollTop a
     la celda, dejando la tabla clavada sin poder scrollear. El scroll
     programático lo manejan ensureVisible/scrollToRow, no el foco. */
  try { el.focus({ preventScroll: true }); }
  catch (err) { try { el.focus(); } catch (err2) { /* noop */ } }
  try {
    if (caret && caret.start !== null && caret.start !== undefined) {
      const n = el.value.length;
      const s = Math.max(0, Math.min(caret.start, n));
      const e = Math.max(0, Math.min(caret.end === null ? n : caret.end, n));
      el.setSelectionRange(s, e, caret.dir || "none");
    } else {
      el.setSelectionRange(0, el.value.length);
    }
  } catch (err) { /* noop */ }
}

/* Todas las filas se renderizan de una vez: sin ventana virtual ni spacers, así
   el scrollbar refleja la altura real y se puede llegar hasta la última fila.
   Reconstruir el <tbody> sigue destruyendo el input enfocado, por eso se
   preserva foco y cursor alrededor del rebuild. */
function updateRows(ctx) {
  const caret = captureCaret(ctx);
  renderRows(ctx);
  if (caret) focusCell(ctx, caret.ri, caret.col, caret);
}

function renderRows(ctx) {
  const tbody = ctx.root.querySelector(".dt-tbody");
  if (!tbody) return;
  if (ctx.view.length === 0) {
    const totalCols = ctx.config.length + (ctx.numRows === "dynamic" ? 1 : 0);
    tbody.innerHTML =
      `<tr class="dt-empty-row"><td colspan="${totalCols}" class="dt-empty">Sin resultados</td></tr>`;
    return;
  }
  const total = ctx.view.length;
  const rows = new Array(total);
  for (let vi = 0; vi < total; vi += 1) rows[vi] = rowTr(ctx, ctx.view[vi]);
  tbody.innerHTML = rows.join("");
}

function ensureVisible(ctx, ri) {
  if (!ctx.scrollEl) return;
  const row = ctx.root.querySelector(`.dt-tbody tr[data-ri="${ri}"]`);
  if (!row) return;
  const viewport = ctx.scrollEl.getBoundingClientRect();
  const head = ctx.root.querySelector(".dt-table thead");
  const foot = ctx.root.querySelector(".dt-tfoot");
  const top = viewport.top + ctx.scrollEl.clientTop +
    (head ? head.getBoundingClientRect().height : 0);
  const bottom = viewport.top + ctx.scrollEl.clientTop + ctx.scrollEl.clientHeight -
    (foot ? foot.getBoundingClientRect().height : 0);
  const bounds = row.getBoundingClientRect();
  if (bounds.top < top) ctx.scrollEl.scrollTop += bounds.top - top;
  else if (bounds.bottom > bottom) ctx.scrollEl.scrollTop += bounds.bottom - bottom;
}

function restoreFocus(ctx) {
  if (!ctx.lastFocus) return;
  const { ri, col } = ctx.lastFocus;
  // Se captura antes porque ensureVisible puede reconstruir la ventana virtual.
  const caret = captureCaret(ctx);
  ensureVisible(ctx, ri);
  // Si el rebuild conservó el cursor en esta misma celda se respeta; si
  // lastFocus apunta a otra celda, se selecciona todo para el próximo tipeo.
  const same = caret && caret.ri === ri && caret.col === col;
  focusCell(ctx, ri, col, same ? caret : null);
}

function scrollToRow(ctx, ri, col) {
  ctx.lastFocus = { ri, col };
  ensureVisible(ctx, ri);
  grant(ctx, ri, col);
}

function cssEsc(s) {
  return s.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

/* ----------------------------------------------------------- live theme */

const DT_THEME_VARS = [
  "--primary-color", "--background-color", "--secondary-background-color",
  "--text-color", "--font", "--danger-color", "--link-color",
];

function readComputedVar(el, name) {
  if (!el) return "";
  try {
    return getComputedStyle(el).getPropertyValue(name).trim();
  } catch (err) {
    return "";
  }
}

/* Read the theme CSS custom properties from the host app document. Streamlit
   applies them (from the [theme] section of config.toml) on the app root; we
   mirror them onto ctx.root so they resolve inside the Shadow DOM even when
   inheritance across the boundary is not guaranteed by the host page. */
function liveTheme() {
  const doc = window.document;
  const cands = [];
  if (doc && doc.querySelector) {
    const app = doc.querySelector('[data-testid="stApp"]') || doc.querySelector(".stApp");
    if (app) cands.push(app);
  }
  if (doc && doc.documentElement) cands.push(doc.documentElement);
  const out = {};
  for (const el of cands) {
    let any = false;
    for (const name of DT_THEME_VARS) {
      if (out[name]) continue;
      const v = readComputedVar(el, name);
      if (v && v.toLowerCase() !== "undefined") {
        out[name] = v;
        any = true;
      }
    }
    if (any) break;
  }
  return out;
}

function applyTheme(ctx) {
  if (!ctx.root) return;
  const st = ctx.root.style;
  const src = ctx.theme || null;
  if (src && src.primaryColor) {
    const map = {
      "--primary-color": "primaryColor",
      "--background-color": "backgroundColor",
      "--secondary-background-color": "secondaryBackgroundColor",
      "--text-color": "textColor",
      "--font": "font",
      "--danger-color": "dangerColor",
      "--link-color": "linkColor",
    };
    for (const cssVar in map) {
      const v = src[map[cssVar]];
      if (v) st.setProperty(cssVar, v);
    }
    return;
  }
  // Último recurso: si el payload no trajo tema (p.ej. previsualización
  // HTML suelta), intentar leer las custom properties del documento real.
  const theme = liveTheme();
  for (const name in theme) st.setProperty(name, theme[name]);
}

/* ------------------------------------------------------------- commits */

function typedValueFor(ctx, col, raw) {
  const isBlank = raw === null || raw === undefined || String(raw).trim() === "";
  if (col.type === "Number") {
    const n = dtNum(raw);
    if (Number.isFinite(n)) return n;
    if (isBlank) return col.not_null ? 0 : null;
    return raw; // keep raw; python will try to coerce
  }
  if (col.type === "Checkbox") return !!raw;
  if (col.not_null && isBlank) return "-";
  return raw;
}

function flushDirty(ctx) {
  const keys = Object.keys(ctx.dirty);
  const changedRows = new Set();
  const dirty = ctx.dirty;
  ctx.dirty = {};
  for (const key of keys) {
    const sep = key.indexOf(":");
    const ri = parseInt(key.slice(0, sep), 10);
    const colName = key.slice(sep + 1);
    const col = ctx.config.find((c) => c.name === colName);
    if (!col || !ctx.rows[ri]) continue;
    ctx.rows[ri][colName] = typedValueFor(ctx, col, dirty[key]);
    changedRows.add(ri);
  }
  return changedRows;
}

/* Only recompute formulas (dependency order) for a small set of rows and
   refresh those computed cells in place — no full table rebuild. */
function recomputeRows(ctx, rowsSet) {
  if (!ctx.formulaOrder.length || !rowsSet.size) return;
  recalcRows(ctx, rowsSet);
  updateComputedCells(ctx, rowsSet);
}

/* Snapshot completo del estado visible para un solo Guardar:
     updated  -> {idx (posición original), record} de filas base no borradas
     added    -> registros de filas nuevas
     deleted  -> índices (de filas base) eliminados
   Las filas llevan también las columnas calculadas, ya recalculadas. */
function buildSaveSnapshot(ctx) {
  const updated = [];
  for (let ri = 0; ri < ctx.baseCount; ri += 1) {
    if (ctx.deleted.has(ri)) continue;
    if (!ctx.rows[ri]) continue;
    updated.push({ idx: ri, record: Object.assign({}, ctx.rows[ri]) });
  }
  const added = [];
  for (let si = 0; si < ctx.added.length; si += 1) {
    const ri = ctx.baseCount + si;
    if (ctx.deleted.has(ri)) continue;
    if (!ctx.rows[ri]) continue;
    added.push(Object.assign({}, ctx.rows[ri]));
  }
  const deleted = [];
  ctx.deleted.forEach((ri) => { if (ri < ctx.baseCount) deleted.push(ri); });
  deleted.sort((a, b) => a - b);
  return {
    id: Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 9),
    updated,
    added,
    deleted,
  };
}

/* Envía el snapshot después de normalizar el texto y recalcular las filas
   editadas. Las demás filas ya están calculadas en ctx.rows. */
function hasPendingChanges(ctx) {
  return Object.keys(ctx.dirty).length > 0 ||
    ctx.added.length > 0 || ctx.deleted.size > 0;
}

function scheduleSave(ctx, ms) {
  if (!ctx.component) return;
  schedule(ctx, "save", ms, () => doSave(ctx));
}

function doSave(ctx) {
  if (!ctx.component || !hasPendingChanges(ctx)) return;
  recomputeRows(ctx, flushDirty(ctx));
  ctx.component.setTriggerValue("save", buildSaveSnapshot(ctx));
}

/* --------------------------------------------------------------- events */

/* Only digits, a single leading '-' and a single decimal separator (. or ,)
   are valid while typing into a Number column; strips anything else so
   pasted/IME text can't sneak in invalid characters. */
function sanitizeNumberText(raw) {
  const s = String(raw === null || raw === undefined ? "" : raw);
  const neg = s.trim().startsWith("-") ? "-" : "";
  let body = s.replace(/-/g, "").replace(/[^0-9.,]/g, "");
  let sepSeen = false;
  body = body.replace(/[.,]/g, (m) => {
    if (sepSeen) return "";
    sepSeen = true;
    return m;
  });
  return neg + body;
}

const NUM_NAV_KEYS = new Set([
  "Backspace", "Delete", "Tab", "Enter", "Escape",
  "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End",
]);

/* Keydown guard for .dt-num inputs: rejects any keystroke that would insert
   a character other than digits, one leading '-' and one decimal separator. */
function isNumberEditKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey) return true;
  if (NUM_NAV_KEYS.has(e.key)) return true;
  if (e.key.length !== 1) return true;
  if (/[0-9]/.test(e.key)) return true;
  const t = e.target;
  const value = t && t.value !== undefined ? t.value : "";
  const selStart = t && t.selectionStart !== null && t.selectionStart !== undefined ? t.selectionStart : value.length;
  const selEnd = t && t.selectionEnd !== null && t.selectionEnd !== undefined ? t.selectionEnd : value.length;
  const willReplaceSelection = selStart !== selEnd;
  if (e.key === "-") {
    return selStart === 0 && (willReplaceSelection || value.indexOf("-") === -1);
  }
  if (e.key === "." || e.key === ",") {
    return willReplaceSelection || !/[.,]/.test(value);
  }
  return false;
}

function onInput(ctx, e) {
  const t = e.target;
  if (!t || !t.dataset) return;

  if (t.dataset.fc !== undefined) {
    const col = t.dataset.fc;
    ctx.filters[col] = t.value;
    return;
  }

  if (t.dataset.ri !== undefined && t.dataset.c !== undefined) {
    // Only free-text inputs trigger the live-edit path; checkboxes, selects
    // and date/time pickers commit on "change" and would only pollute dirty.
    const isTextual = t.tagName === "INPUT" &&
      (t.type === "text" || t.type === "search" || t.type === "number");
    if (!isTextual) return;
    if (t.classList && t.classList.contains("dt-num")) {
      const clean = sanitizeNumberText(t.value);
      if (clean !== t.value) {
        const pos = t.selectionStart === null || t.selectionStart === undefined ? clean.length : t.selectionStart;
        const shift = t.value.length - clean.length;
        t.value = clean;
        try { t.setSelectionRange(Math.max(0, pos - shift), Math.max(0, pos - shift)); } catch (err) { /* noop */ }
      }
    }
    const ri = parseInt(t.dataset.ri, 10);
    const col = t.dataset.c;
    ctx.dirty[ri + ":" + col] = t.value;
    ctx.lastFocus = { ri, col };
    recalcAffected(ctx, ri, col);           // Excel-style instant recalc, local
    applyReactions(ctx, ri, col);           // driver columns update their linked peers
    // No hay round-trip al servidor aquí: se commitea por acción explícita
    // (Enter, cambio de celda/foco o salir del componente), no por tiempo.
  }
}

function onChange(ctx, e) {
  const t = e.target;
  if (!t || !t.dataset) return;

  if (t.dataset.ri !== undefined && t.dataset.c !== undefined) {
    const ri = parseInt(t.dataset.ri, 10);
    const colName = t.dataset.c;
    if (!ctx.rows[ri]) return;
    let value;
    if (t.type === "checkbox") {
      value = t.checked;
    } else if (t.type === "select-multiple") {
      value = Array.from(t.selectedOptions).map((o) => o.value);
    } else if (t.tagName === "SELECT") {
      value = t.value;
    } else if (t.type === "number" || t.dataset.ri !== undefined) {
      const raw = t.value;
      const col = ctx.config.find((c) => c.name === colName);
      value = typedValueFor(ctx, col, raw === "" ? null : raw);
    } else {
      value = t.value;
    }
    ctx.rows[ri][colName] = value;
    // NO borrar ctx.dirty acá: "change" se dispara al salir del foco (blur) en
    // celdas de texto/número, o sea en la misma navegación que dispara el
    // commit. Si se borrara el pendiente, el doSave de abajo vería
    // hasPendingChanges()==false y no enviaría nada: la tabla se vería
    // actualizada en local pero el servidor nunca recibiría el cambio.
    // flushDirty() normaliza dirty a un número y lo limpia recién al enviar.
    recomputeRows(ctx, new Set([ri]));
    applyReactions(ctx, ri, colName);
    doSave(ctx);                            // acción explícita (selección/checkbox/fecha)
  }
}

function cycleSort(ctx, colName, additive) {
  const pos = ctx.sort.findIndex((s) => s.col === colName);
  const cur = pos >= 0 ? ctx.sort[pos].dir : null;
  if (pos >= 0) ctx.sort.splice(pos, 1);
  if (!additive) ctx.sort = [];

  let next = null;
  if (cur === null) next = "asc";
  else if (cur === "asc") next = "desc";
  else next = null; // remove from sort entirely

  if (next) ctx.sort.push({ col: colName, dir: next });
  render(ctx);
}

function onClick(ctx, e) {
  const t = e.target;

  if (t.closest && t.closest(".dt-resize")) {
    e.preventDefault();
    e.stopPropagation();
    return;
  }

  if (t.closest && t.closest("[data-sort-col]")) {
    const th = t.closest("[data-sort-col]");
    const colName = th.dataset.sortCol;
    if (colName !== undefined) cycleSort(ctx, colName, e.shiftKey);
    return;
  }

  if (t.closest && t.closest("[data-fc-clear]")) {
    const col = t.closest("[data-fc-clear]").dataset.fcClear;
    ctx.filters[col] = "";
    render(ctx);
    return;
  }

  if (t.closest && t.closest(".dt-del")) {
    const ri = parseInt(t.closest(".dt-del").dataset.del, 10);
    if (ctx.rows[ri] === undefined || ctx.deleted.has(ri)) return;
    ctx.deleted.add(ri);
    for (const k of Object.keys(ctx.dirty)) {
      if (k.startsWith(ri + ":")) delete ctx.dirty[k];
    }
    if (ctx.selection === ri) ctx.selection = null;
    ctx.lastFocus = null;
    render(ctx);
    doSave(ctx);                             // acción explícita (eliminar fila)
    return;
  }

  if (t.closest && t.closest(".dt-add")) {
    const row = {};
    ctx.config.forEach((c) => {
      if (ctx.isComputed.has(c.name)) return;
      row[c.name] = c.type === "Checkbox" ? false : (c.type === "Multiselect" ? [] : null);
    });
    const ri = ctx.rows.length;
    ctx.rows.push(row);
    ctx.added.push(row);
    recomputeRows(ctx, new Set([ri]));
    const firstEditable = ctx.config.find((c) => !ctx.isComputed.has(c.name));
    ctx.lastFocus = { ri, col: firstEditable ? firstEditable.name : null };
    render(ctx);
    grant(ctx, ri, firstEditable ? firstEditable.name : null);
    doSave(ctx);                             // acción explícita (agregar fila)
    return;
  }

  if (t.closest && t.closest("[data-btn]")) {
    const btn = t.closest("[data-btn]");
    const ri = parseInt(btn.dataset.btn, 10);
    const colName = btn.dataset.c;
    const label = btn.textContent;
    ctx.component.setTriggerValue("button", {
      row: ri,
      col: colName,
      label,
      value: ctx.rows[ri] ? ctx.rows[ri][colName] : null,
      record: ctx.rows[ri] ? { ...ctx.rows[ri] } : null,
    });
    return;
  }

  if (t.closest && t.closest("tr[data-ri]")) {
    const tr = t.closest("tr[data-ri]");
    if (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "BUTTON" ||
        t.tagName === "A" || t.closest("[data-btn]") || t.closest(".dt-del")) {
      return;
    }
    const ri = parseInt(tr.dataset.ri, 10);
    ctx.selection = ctx.selection === ri ? null : ri;
    render(ctx);
  }
}

function onKeydown(ctx, e) {
  const t = e.target;
  if (!t || t.dataset === undefined) return;

  if (t.dataset.fc !== undefined && e.key === "Enter") {
    e.preventDefault();
    schedule(ctx, "filter", 0, () => render(ctx));
    return;
  }

  if (t.dataset.ri === undefined || t.dataset.c === undefined) return;
  const ri = parseInt(t.dataset.ri, 10);
  const col = t.dataset.c;

  if (t.classList && t.classList.contains("dt-num") && !isNumberEditKey(e)) {
    e.preventDefault();
    return;
  }

  if (e.key === "Enter" && t.tagName === "INPUT" && t.type !== "checkbox") {
    e.preventDefault();
    ctx.lastFocus = { ri, col };
    doSave(ctx);                            // flushea dirty internamente antes de enviar
    // move focus down to the next visible row, same column
    const vi = ctx.viOf.get(ri);
    const nextVi = vi === undefined ? -1 : vi + 1;
    const nextRi = nextVi >= 0 && nextVi < ctx.view.length ? ctx.view[nextVi] : null;
    if (nextRi !== null) {
      scrollToRow(ctx, nextRi, col);
    } else {
      scrollToRow(ctx, ri, col);
    }
  } else if (e.key === "Escape" && t.tagName === "INPUT") {
    delete ctx.dirty[ri + ":" + col];
    recomputeRows(ctx, new Set([ri]));
    t.value = (ctx.rows[ri][col] === null || ctx.rows[ri][col] === undefined)
      ? "" : String(ctx.rows[ri][col]);
  } else if (e.key === "Tab" && t.tagName === "INPUT" && t.type !== "checkbox") {
    // Commit determinista: no depender de que el browser dispare "change" al
    // perder el foco. Sin preventDefault para no romper la navegación nativa.
    doSave(ctx);
  } else if (t.tagName === "INPUT" && !e.ctrlKey && !e.metaKey &&
             !e.shiftKey && !e.altKey &&
             (e.key === "ArrowDown" || e.key === "ArrowUp")) {
    if (t.selectionStart === undefined) return;
    doSave(ctx);                            // commit antes de mover de fila
    const vi = ctx.viOf.get(ri);
    const delta = e.key === "ArrowDown" ? 1 : -1;
    const nextVi = (vi === undefined ? 0 : vi) + delta;
    const nextRi = ctx.view[nextVi];
    if (nextRi !== undefined) {
      e.preventDefault();
      scrollToRow(ctx, nextRi, col);
    }
  }
}

function grant(ctx, ri, col) {
  focusCell(ctx, ri, col, null);
}

/* -------------------------------------------------------------- bootstrap */

function sameConfig(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i].name !== b[i].name || a[i].type !== b[i].type ||
        a[i].editable !== b[i].editable || !!a[i].computed !== !!b[i].computed ||
        a[i].width !== b[i].width || !!a[i].not_null !== !!b[i].not_null ||
        String(a[i].formula || "") !== String(b[i].formula || "") ||
        JSON.stringify(a[i].on_edit || null) !== JSON.stringify(b[i].on_edit || null)) {
      return false;
    }
  }
  return true;
}

export default function componentMain(component) {
  const data = component.data || {};
  const instKey = component.key || "default";
  let ctx = instances.get(instKey);
  if (!ctx) {
    ctx = makeCtx();
    ctx.key = instKey;

    // Reuse the static skeleton div shipped in table.html instead of creating
    // a duplicate; otherwise the splash ("Cargando tabla…") stays visible.
    ctx.root = (component.parentElement && component.parentElement.querySelector)
      ? component.parentElement.querySelector('[data-distyle="sthtml"]')
      : null;
    if (!ctx.root) {
      ctx.root = document.createElement("div");
      ctx.root.className = "data-editor";
    }
    component.parentElement.appendChild(ctx.root);
    instances.set(instKey, ctx);

    ctx.root.addEventListener("input", (e) => onInput(ctx, e));
    ctx.root.addEventListener("change", (e) => onChange(ctx, e));
    ctx.root.addEventListener("click", (e) => onClick(ctx, e));
    ctx.root.addEventListener("mousedown", (e) => {
      const handle = e.target && e.target.closest
        ? e.target.closest(".dt-resize")
        : null;
      if (!handle) return;
      e.preventDefault();
      e.stopPropagation();
      const ci = Number(handle.dataset.resizeCol);
      const col = ctx.config[ci];
      if (!col) return;
      const dyn = ctx.numRows === "dynamic";
      const colEls = ctx.root.querySelectorAll("colgroup col");
      const colEl = colEls[ci + (dyn ? 1 : 0)];
      const startX = e.clientX;
      const startWidth = parseFloat(colEl && colEl.style.width) || col.width || 100;
      const onMove = (ev) => {
        const width = Math.max(50, Math.round(startWidth + ev.clientX - startX));
        ctx.colWidths[col.name] = width;
        if (colEl) colEl.style.width = width + "px";
        applyFrozenOffsets(ctx);
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        saveColumnWidths(ctx);
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
    ctx.root.addEventListener("keydown", (e) => onKeydown(ctx, e));
    ctx.root.addEventListener("focusin", (e) => {
      const input = e.target;
      const isTextInput = input && input.tagName === "INPUT" &&
        ["text", "search", "number"].includes(input.type);
      if (!isTextInput || input.dataset.ri === undefined || input.dataset.c === undefined) return;
      try { input.setSelectionRange(0, input.value.length); } catch (err) { /* noop */ }
    });
    // Con todas las filas renderizadas el scroll no necesita reconstruir el
    // <tbody>; antes esa listener era la que re-enfocaba la celda en cada frame
    // y por eso el scroll se trababa. Se conserva solo para nada más.
    // Sin botón Guardar ni debounce por tiempo: salir de una celda editable
    // (Tab/flechas a otra celda, click en otro widget, u otro foco fuera de
    // la tabla) commitea de inmediato lo pendiente de esa celda.
    ctx.root.addEventListener("focusout", (e) => {
      const t = e.target;
      if (t && t.dataset && t.dataset.fc !== undefined) {
        schedule(ctx, "filter", 0, () => render(ctx));
        return;
      }
      if (t && t.dataset && t.dataset.ri !== undefined && t.dataset.c !== undefined) {
        doSave(ctx);                        // flushea dirty internamente antes de enviar
        return;
      }
      const rel = e.relatedTarget;
      if (rel && ctx.root.contains(rel)) return;
      doSave(ctx);
    });
  }
  ctx.component = component;
  ctx.theme = data.theme || ctx.theme || null;

  applyTheme(ctx);

  if (data.maxHeight !== undefined && data.maxHeight !== null && data.maxHeight !== "") {
    const maxHeight = Number(data.maxHeight);
    if (Number.isFinite(maxHeight) && maxHeight > 0) {
      ctx.root.style.setProperty("--dt-max-height", `${maxHeight}px`);
    } else {
      ctx.root.style.removeProperty("--dt-max-height");
    }
  } else {
    ctx.root.style.removeProperty("--dt-max-height");
  }

  if (!ctx.root.isConnected) {
    component.parentElement.appendChild(ctx.root);
  }

  ctx.saveLabel = data.save_label;

  const configChanged = !sameConfig(ctx.config, data.config);
  const groupsChanged =
    JSON.stringify(ctx.columnGroups || []) !==
    JSON.stringify(data.columnGroups || []);
  const totalsChanged =
    JSON.stringify(ctx.totalsRow || {}) !==
    JSON.stringify(data.totalsRow || {});
  const editionEnabled = data.edition_enabled !== false;
  const editionChanged = ctx.edition !== editionEnabled;
  const dataChanged = data.rev !== ctx.rev || configChanged || editionChanged || groupsChanged || totalsChanged;

  if (dataChanged) {
    const scrollPosition = ctx.scrollEl
      ? { top: ctx.scrollEl.scrollTop, left: ctx.scrollEl.scrollLeft }
      : null;
    ctx.rev = data.rev;
    ctx.config = data.config || [];
    ctx.columnGroups = data.columnGroups || [];
    ctx.totalsRow = data.totalsRow || {};
    ctx.frozenColumns = Math.max(0, Number(data.frozenColumns) || 0);
    ctx.resizable = data.resizableColumns === true;
    initColumnWidths(ctx);

    // Proteger la celda que se está editando en este instante: si el usuario
    // tecleó justo después de que el debounce disparó el save, el servidor aun
    // no la vio; capturamos su valor actual antes del rebuild para no perderlo.
    const focusGuard = (() => {
      const cap = captureCaret(ctx);
      if (!cap) return null;
      const tree = ctx.root.getRootNode ? ctx.root.getRootNode() : null;
      const act = tree && tree.activeElement ? tree.activeElement : null;
      const textual = act.tagName === "TEXTAREA" ||
        (act.tagName === "INPUT" &&
         (act.type === "text" || act.type === "search" || act.type === "number"));
      if (!textual) return null;
      return {
        ri: cap.ri, col: cap.col, raw: act.value,
        start: cap.start, end: cap.end, dir: cap.dir,
      };
    })();

    // Adopt the authoritative rows: after a Save the local edits/deleted/
    // added are already persisted, so they are cleared; an unrelated rerun
    // leaves rev untouched and keeps the local edits (no rebuild).
    ctx.rows = (data.rows || []).map((r) => Object.assign({}, r));
    ctx.dirty = {};
    ctx.deleted = new Set();
    ctx.added = [];
    ctx.baseCount = ctx.rows.length;
    ctx.numRows = data.numRows || "fixed";
    ctx.edition = editionEnabled;
    ctx.selection = null;

    if (focusGuard && focusGuard.ri < ctx.rows.length && ctx.rows[focusGuard.ri]) {
      const col = ctx.config.find((c) => c.name === focusGuard.col);
      const cur = ctx.rows[focusGuard.ri][focusGuard.col];
      const server = (cur === null || cur === undefined) ? "" : String(cur);
      // Compare against the value the raw text would actually commit to
      // (applying not_null substitution), not the raw text itself: otherwise
      // a blank cell whose server value was already normalized to "-"/0
      // looks like a stale pending edit forever and re-triggers a save loop.
      const typed = typedValueFor(ctx, col, focusGuard.raw === "" ? null : focusGuard.raw);
      const typedStr = (typed === null || typed === undefined) ? "" : String(typed);
      if (typedStr !== server.trim()) {
        if (col) {
          ctx.rows[focusGuard.ri][focusGuard.col] = typed;
        }
        ctx.dirty[focusGuard.ri + ":" + focusGuard.col] = focusGuard.raw;
        scheduleSave(ctx, 300);
      }
    }

    buildFormulaCache(ctx);

    // recompute every formula column from the fresh base values
    const all = ctx.rows.map((_, i) => i);
    recalcRows(ctx, all);

    buildTableFrame(ctx);
    render(ctx);
    if (scrollPosition) {
      ctx.scrollEl.scrollTop = scrollPosition.top;
      ctx.scrollEl.scrollLeft = scrollPosition.left;
    }

    // El rebuild reemplaza el DOM y por default perdería el foco; si una
    // celda editable ya lo tenía antes de este rerun (p.ej. Enter que movió
    // el foco a la fila siguiente justo antes de que llegue el save), se lo
    // restituye para no interrumpir el tecleo consecutivo. Se restituye además
    // la posición exacta del cursor para que seguir escribiendo no arranque de
    // cero ni seleccione todo el contenido de la celda.
    if (focusGuard) {
      focusCell(ctx, focusGuard.ri, focusGuard.col, focusGuard);
    }
  }

  return function cleanup() {
    if (ctx.timers.live !== null) clearTimeout(ctx.timers.live);
    if (ctx.timers.save !== null) clearTimeout(ctx.timers.save);
    if (ctx.timers.filter !== null) clearTimeout(ctx.timers.filter);
    if (ctx.root && ctx.root.parentElement) ctx.root.parentElement.removeChild(ctx.root);
    instances.delete(instKey);
  };
}
