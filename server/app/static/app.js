"use strict";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.json);
  }
  const res = await fetch(path, init);
  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error((data && data.detail) || res.statusText);
  return data;
}

let toastTimer;
function toast(msg, error = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (error ? " error" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), error ? 6000 : 3000);
}

function swatch(hex, cls = "") {
  const style = hex ? ` style="background:#${esc(hex)}"` : "";
  return `<span class="swatch ${cls}"${style}></span>`;
}

function colorDistance(a, b) {
  if (!a || !b) return 999;
  const p = (h) => [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  const [x, y] = [p(a), p(b)];
  return Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]);
}

function debounce(fn, ms) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

function grams(v) {
  return v == null ? "–" : `${Math.round(v)} g`;
}

function spoolTitle(s) {
  return `#${s.id} ${s.name || s.material || "Spool"}`;
}

function spoolSub(s) {
  return [s.vendor, s.material, s.location].filter(Boolean).join(" · ");
}

function remainBar(remaining, initial) {
  if (remaining == null || !initial) return "";
  const pct = Math.max(0, Math.min(100, (remaining / initial) * 100));
  return `<div class="bar${pct < 15 ? " low" : ""}" title="${Math.round(pct)}%"><div style="width:${pct}%"></div></div>`;
}

function timeAgo(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const state = {
  info: null,
  status: null,
  spools: [],
  dumpRes: null,
  dumpLimit: 100,
  material: "",
  tab: "ams",
};

const nfc = window.AndroidNfc || null;
let nfcInfo = { nfc: false };
if (nfc) {
  try {
    nfcInfo = JSON.parse(nfc.info());
  } catch (e) {
    nfcInfo = { nfc: false };
  }
}
const canWrite = () => !!(nfc && nfcInfo.nfc && nfcInfo.mifareClassic);

function spoolmanUrl(path = "") {
  const base =
    (state.info && state.info.spoolman_public_url) || `${location.protocol}//${location.hostname}:7912`;
  return base.replace(/\/$/, "") + path;
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------
function showTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === tab));
  document.querySelectorAll(".tab").forEach((s) => (s.hidden = s.id !== `tab-${tab}`));
  try {
    localStorage.setItem("tab", tab);
  } catch (e) {}
  if (tab === "ams") loadStatus();
  if (tab === "spools") loadSpools();
  if (tab === "tags") loadDumps();
  if (tab === "history") loadHistory();
  if (tab === "printer") loadPrinterView();
}

// ---------------------------------------------------------------------------
// AMS
// ---------------------------------------------------------------------------
async function loadStatus() {
  try {
    state.status = await api("/api/status");
    renderStatus();
  } catch (e) {
    $("#tab-ams").innerHTML = `<div class="notice danger">Could not load status: ${esc(e.message)}</div>`;
  }
}

function renderStatus() {
  const st = state.status;
  const el = $("#tab-ams");
  const conn = $("#conn");
  conn.hidden = false;
  conn.className = "pill " + (st.spoolman_ready ? "ok" : "warn");
  conn.textContent = st.spoolman_ready ? "Spoolman ✓" : "Spoolman offline";

  if (!st.printers.length) {
    el.innerHTML = `<div class="card empty-state"><h3>No printers configured</h3>
      Add your printer to <span class="mono">config.yaml</span> and restart the container.</div>`;
    return;
  }
  el.innerHTML = st.printers.map(renderPrinter).join("");
}

function renderPrinter(p) {
  const statePill = !p.connected
    ? `<span class="pill danger" title="${esc(p.error || "")}">Offline</span>`
    : `<span class="pill ok">${esc((p.gcode_state || "connected").toLowerCase())}</span>`;
  let job = "";
  if (p.job) {
    const bits = [];
    if (p.job.percent != null) bits.push(`${p.job.percent}%`);
    if (p.job.total_layers) bits.push(`layer ${p.job.layer}/${p.job.total_layers}`);
    if (p.job.remaining_min != null) bits.push(`${p.job.remaining_min} min left`);
    job = `<div class="job">
      <div class="row"><strong class="grow">${esc(p.job.name || "Printing")}</strong><span class="muted small">${bits.join(" · ")}</span></div>
      <div class="bar" style="margin-top:6px"><div style="width:${p.job.percent || 0}%"></div></div></div>`;
  }
  const slots = p.slots.length
    ? `<div class="slots">${p.slots.map((s) => renderSlot(p, s)).join("")}</div>`
    : `<div class="muted small">${p.connected ? "Waiting for AMS data…" : esc(p.error || "Connecting to printer…")}</div>`;
  return `<div class="card printer">
    <div class="printer-head"><div><h2>${esc(p.name)}</h2><div class="muted small mono">${esc(p.serial)}</div></div>
      <div class="row" style="gap:6px">${syncable(p).length ? `<button class="btn secondary small" data-act="sync" data-serial="${esc(p.serial)}">Sync from AMS</button>` : ""}${statePill}</div></div>
    ${job}${slots}</div>`;
}

function renderSlot(p, s) {
  const data = `data-serial="${esc(p.serial)}" data-key="${esc(s.key)}"`;
  if (!s.present) {
    return `<div class="slot empty"><div class="slot-top"><span class="slot-label">${esc(s.label)}</span></div>
      <div class="muted small">Empty</div></div>`;
  }
  const head = `<div class="slot-top">${swatch(s.color)}<div class="grow">
      <div class="row"><span class="slot-label">${esc(s.label)}</span>${s.active ? '<span class="pill accent">printing</span>' : ""}</div>
      <div class="muted small slot-name">${esc(s.sub_brand || s.tray_type)}</div></div></div>`;
  const remain = s.remain != null ? `<div class="bar" title="AMS: ${s.remain}%"><div style="width:${s.remain}%"></div></div>` : "";

  let body;
  if (s.spool) {
    const guess = s.status === "guessed" ? `<div class="notice warn">${esc(s.reason)}</div>` : "";
    body = `<div><div class="slot-name">${esc(spoolTitle(s.spool))}</div>
      <div class="muted small">${grams(s.spool.remaining_weight)} left${s.spool.vendor ? " · " + esc(s.spool.vendor) : ""}</div></div>
      ${guess}
      <div class="row"><button class="btn secondary small" data-act="pick" ${data}>Change</button>
      <button class="btn ghost small" data-act="spool" data-id="${s.spool.id}">Details</button></div>`;
  } else {
    const quick = (s.candidates || [])
      .slice(0, 3)
      .map((c) => `<button class="chip" data-act="assign" ${data} data-id="${c.id}" title="${esc(spoolSub(c))}">#${c.id} ${esc(c.name || c.material)}</button>`)
      .join("");
    body = `<div class="notice warn">${esc(s.reason || "Which spool is this?")}</div>
      ${quick ? `<div class="chips" style="margin:0">${quick}</div>` : ""}
      <button class="btn small" data-act="pick" ${data}>Choose spool</button>`;
  }
  const tag = s.tag_uid
    ? `<div class="muted small mono" title="Tag UID">🏷 ${esc(s.tag_uid)}${s.dump ? " · copy" : ""}</div>`
    : "";
  return `<div class="slot${s.active ? " active" : ""}">${head}${remain}${body}${tag}</div>`;
}

/** Loaded spools the AMS reports a remaining % for. */
function syncable(p) {
  return (p.slots || [])
    .filter((s) => s.spool && s.remain != null && (s.spool.initial_weight || s.tray_weight))
    .map((s) => {
      const initial = s.spool.initial_weight || s.tray_weight;
      return { slot: s, spool: s.spool, after: (initial * s.remain) / 100 };
    });
}

function openSync(serial) {
  const p = state.status && state.status.printers.find((x) => x.serial === serial);
  if (!p) return;
  const rows = syncable(p);
  openSheet(
    `Sync from AMS · ${p.name}`,
    `<p class="muted small" style="margin-top:0">Sets each spool's remaining weight from the AMS's remaining % estimate.
       It's a guess, good for spools that were already used before you tracked them. Weighing is more accurate.</p>
     <div class="list">${rows
       .map((r) => {
         const diff = r.spool.remaining_weight == null ? null : r.after - r.spool.remaining_weight;
         const big = diff == null || Math.abs(diff) >= 10;
         return `<label class="item">
           <input type="checkbox" data-key="${esc(r.slot.key)}" ${big ? "checked" : ""}>
           ${swatch(r.spool.color_hex)}
           <div class="grow"><div class="title">${esc(r.slot.label)} · ${esc(spoolTitle(r.spool))}</div>
             <div class="sub">AMS: ${r.slot.remain}%</div></div>
           <div class="side"><span class="muted">${grams(r.spool.remaining_weight)} →</span><strong>${grams(r.after)}</strong></div></label>`;
       })
       .join("")}</div>
     ${rows.every((r) => r.spool.remaining_weight != null && Math.abs(r.after - r.spool.remaining_weight) < 10)
       ? `<div class="notice info" style="margin-top:12px">Everything already matches the AMS (within 10 g).</div>` : ""}
     <div class="row" style="margin-top:14px"><button class="btn" id="sync-go">Apply</button></div>`
  );
  $("#sync-go").onclick = async () => {
    const keys = [...$("#sheet-body").querySelectorAll("input[data-key]:checked")].map((c) => c.dataset.key);
    if (!keys.length) return toast("Nothing selected", true);
    try {
      const res = await api(`/api/printers/${encodeURIComponent(serial)}/sync`, { json: { keys } });
      closeSheet();
      toast(`Updated ${res.changed.length} spool${res.changed.length === 1 ? "" : "s"} from the AMS`);
      state.spools = [];
      loadStatus();
    } catch (e) {
      toast(e.message, true);
    }
  };
}

function findSlot(serial, key) {
  const p = state.status.printers.find((x) => x.serial === serial);
  return p && { printer: p, slot: p.slots.find((s) => s.key === key) };
}

async function assignSlot(serial, key, spoolId) {
  try {
    await api(`/api/slots/${encodeURIComponent(serial)}/${encodeURIComponent(key)}/assign`, { json: { spool_id: spoolId } });
    closeSheet();
    toast("Spool assigned");
    loadStatus();
  } catch (e) {
    toast(e.message, true);
  }
}

async function openSlotPicker(serial, key) {
  const found = findSlot(serial, key);
  if (!found) return;
  const { printer, slot } = found;
  await ensureSpools();
  const candidateIds = new Set((slot.candidates || []).map((c) => c.id));
  const mat = (slot.tray_type || "").toUpperCase();
  const sorted = [...state.spools].sort((a, b) => {
    const sa = (candidateIds.has(a.id) ? 0 : 2) + ((a.material || "").toUpperCase() === mat ? 0 : 1);
    const sb = (candidateIds.has(b.id) ? 0 : 2) + ((b.material || "").toUpperCase() === mat ? 0 : 1);
    return sa - sb || colorDistance(a.color_hex, slot.color) - colorDistance(b.color_hex, slot.color);
  });
  const extra = slot.spool
    ? `<button class="btn danger small" id="unassign">Remove assignment</button>`
    : "";
  spoolPicker(`${printer.name} · ${slot.label}`, sorted, (id) => assignSlot(serial, key, id), {
    intro: `<div class="row">${swatch(slot.color)}<div class="grow"><strong>${esc(slot.sub_brand || slot.tray_type)}</strong>
      <div class="muted small">${slot.tag_uid ? "Tag " + esc(slot.tag_uid) : "No RFID tag"}</div></div>${extra}</div>`,
    highlight: candidateIds,
  });
  const un = $("#unassign");
  if (un)
    un.onclick = async () => {
      await api(`/api/slots/${encodeURIComponent(serial)}/${encodeURIComponent(key)}/unassign`, { method: "POST" });
      closeSheet();
      loadStatus();
    };
}

// ---------------------------------------------------------------------------
// Spools
// ---------------------------------------------------------------------------
async function loadSpools() {
  try {
    state.spools = await api("/api/spools");
    renderSpools();
  } catch (e) {
    $("#spool-list").innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
  }
}

async function ensureSpools() {
  if (!state.spools.length) {
    try {
      state.spools = await api("/api/spools");
    } catch (e) {
      toast(e.message, true);
    }
  }
}

function spoolRow(s, attrs = "") {
  const tag = s.tag_uid ? `<span class="pill accent" title="Tag ${esc(s.tag_uid)}">🏷 tag</span>` : "";
  return `<button class="item" ${attrs}>${swatch(s.color_hex)}
    <div class="grow"><div class="title">${esc(spoolTitle(s))}</div><div class="sub">${esc(spoolSub(s))}</div>
    ${remainBar(s.remaining_weight, s.initial_weight)}</div>
    <div class="side"><strong>${grams(s.remaining_weight)}</strong>${tag}</div></button>`;
}

function matchSpool(s, q) {
  if (!q) return true;
  const hay = [s.id, s.name, s.material, s.vendor, s.location, s.tag_uid, s.comment].join(" ").toLowerCase();
  return q.toLowerCase().split(/\s+/).every((w) => hay.includes(w.replace(/^#/, "")));
}

function renderSpools() {
  const q = $("#spool-search").value.trim();
  const list = state.spools.filter((s) => matchSpool(s, q));
  $("#spool-list").innerHTML = list.length
    ? list.map((s) => spoolRow(s, `data-act="spool" data-id="${s.id}"`)).join("")
    : `<div class="card empty-state"><h3>${state.spools.length ? "No match" : "No spools yet"}</h3>
       ${state.spools.length ? "" : `Add spools in <a href="${esc(spoolmanUrl())}" target="_blank" rel="noopener">Spoolman</a>, or put a Bambu spool in the AMS.`}</div>`;
}

function spoolPicker(title, spools, onPick, opts = {}) {
  openSheet(
    title,
    `${opts.intro || ""}
    <input type="search" id="picker-search" placeholder="Search spools…" style="margin:12px 0">
    <div id="picker-list" class="list"></div>`
  );
  const render = () => {
    const q = $("#picker-search").value.trim();
    const list = spools.filter((s) => matchSpool(s, q));
    const hl = opts.highlight || new Set();
    const top = list.filter((s) => hl.has(s.id));
    const rest = list.filter((s) => !hl.has(s.id));
    $("#picker-list").innerHTML =
      (top.length ? `<div class="section-label">Suggested</div>` + top.map((s) => spoolRow(s, `data-pick="${s.id}"`)).join("") : "") +
      (top.length && rest.length ? `<div class="section-label">All spools</div>` : "") +
      rest.map((s) => spoolRow(s, `data-pick="${s.id}"`)).join("") ||
      `<div class="empty-state">No spools</div>`;
  };
  $("#picker-search").oninput = render;
  $("#picker-list").onclick = (e) => {
    const b = e.target.closest("[data-pick]");
    if (b) onPick(Number(b.dataset.pick));
  };
  render();
}

async function openSpool(id) {
  await ensureSpools();
  let s = state.spools.find((x) => x.id === id);
  if (!s) {
    await loadSpools();
    s = state.spools.find((x) => x.id === id);
  }
  if (!s) return toast("Spool not found", true);
  const scanBtn = nfc ? `<button class="btn secondary" id="spool-scan">Link a tag by scanning</button>` : "";
  openSheet(
    spoolTitle(s),
    `<div class="row">${swatch(s.color_hex, "lg")}<div class="grow"><strong>${esc(s.name || "")}</strong>
       <div class="muted small">${esc([s.vendor, s.material].filter(Boolean).join(" · "))}</div></div>
       <strong>${grams(s.remaining_weight)}</strong></div>
     ${remainBar(s.remaining_weight, s.initial_weight)}
     <dl class="kv" style="margin-top:14px">
       <dt>Location</dt><dd>${esc(s.location || "–")}</dd>
       ${s.home_location ? `<dt>Home</dt><dd>${esc(s.home_location)}</dd>` : ""}
       <dt>Tag UID</dt><dd class="mono">${esc(s.tag_uid || "–")}</dd>
       ${s.tag_dump ? `<dt>Tag dump</dt><dd>${esc(s.tag_dump)}</dd>` : ""}
       ${s.comment ? `<dt>Comment</dt><dd>${esc(s.comment)}</dd>` : ""}
     </dl>
     <div class="row" style="margin-top:10px"><button class="btn secondary small" id="spool-remaining">Update how much is left</button></div>
     <div class="row" style="margin-top:16px">
       <button class="btn" id="spool-write">Write a tag for this spool</button>
       ${scanBtn}
       <a class="btn secondary" href="${esc(spoolmanUrl(`/spool/show/${s.id}`))}" target="_blank" rel="noopener">Edit in Spoolman ↗</a>
       ${s.tag_uid ? `<button class="btn ghost" id="spool-untag">Unlink tag</button>` : ""}
     </div>`
  );
  $("#spool-remaining").onclick = () => openRemaining(s);
  $("#spool-write").onclick = () => chooseGroupForSpool(s);
  if ($("#spool-scan")) $("#spool-scan").onclick = () => scanTag((uid) => linkTag(s.id, { uid }));
  if ($("#spool-untag")) $("#spool-untag").onclick = () => linkTag(s.id, { uid: null, dump_id: null });
}

/** AMS slot currently holding this spool, if the AMS reports a remaining % for it. */
function amsReadingFor(spoolId) {
  for (const p of (state.status && state.status.printers) || []) {
    for (const sl of p.slots || []) {
      if (sl.spool && sl.spool.id === spoolId && sl.remain != null) return { printer: p, slot: sl };
    }
  }
  return null;
}

function openRemaining(s) {
  const initial = s.initial_weight;
  const ams = amsReadingFor(s.id);
  const fractions = [
    [100, "Full"],
    [75, "¾"],
    [50, "½"],
    [25, "¼"],
    [5, "Nearly empty"],
  ];
  openSheet(
    `How much is left? · #${s.id}`,
    `<div class="row">${swatch(s.color_hex)}<div class="grow"><strong>${esc(s.name || s.material || "")}</strong>
       <div class="muted small">Now: ${grams(s.remaining_weight)}${initial ? ` of ${grams(initial)}` : ""}</div></div></div>

     <div class="section-label">Weigh it (most accurate)</div>
     <div class="muted small">Put the whole spool on a kitchen scale.</div>
     <div class="form-grid">
       <label>Scale shows (g)<input id="rem-gross" type="number" inputmode="decimal" min="0" step="1" placeholder="e.g. 935"></label>
       <label>Empty spool (g)<input id="rem-empty" type="number" inputmode="decimal" min="0" step="1"
         value="${s.spool_weight ?? ""}" placeholder="e.g. 250"></label>
     </div>
     <div id="rem-preview" class="muted small" style="min-height:1.4em"></div>
     <button class="btn" id="rem-weigh" disabled>Save weighed amount</button>

     ${ams ? `<div class="section-label">AMS estimate</div>
       <button class="btn secondary" id="rem-ams">Use AMS: ${ams.slot.remain}%${initial ? ` ≈ ${grams((initial * ams.slot.remain) / 100)}` : ""}
         <span class="muted small">(${esc(ams.printer.name)} ${esc(ams.slot.label)})</span></button>` : ""}

     <div class="section-label">Rough guess</div>
     ${initial
       ? `<div class="chips" style="margin:0">${fractions
           .map(([pct, label]) => `<button class="chip" data-pct="${pct}">${label} <span class="muted">${grams((initial * pct) / 100)}</span></button>`)
           .join("")}</div>`
       : `<div class="muted small">Set the spool's initial weight in Spoolman to use quick guesses.</div>`}

     <div class="section-label">Exact grams left</div>
     <div class="row"><input id="rem-grams" type="number" inputmode="decimal" min="0" step="1" placeholder="g of filament" class="grow">
       <button class="btn secondary" id="rem-save-grams">Save</button></div>`
  );
  const gross = $("#rem-gross");
  const empty = $("#rem-empty");
  const preview = () => {
    const g = parseFloat(gross.value);
    const e = parseFloat(empty.value);
    const ok = !isNaN(g) && !isNaN(e);
    $("#rem-weigh").disabled = !ok;
    $("#rem-preview").textContent = ok
      ? g - e < 0
        ? "That's less than the empty spool: check the numbers."
        : `= ${Math.round(g - e)} g of filament`
      : "";
  };
  gross.oninput = empty.oninput = preview;
  const save = async (body) => {
    try {
      const res = await api(`/api/spools/${s.id}/remaining`, { json: body });
      toast(`#${s.id}: ${grams(res.remaining_weight)} left`);
      await loadSpools();
      if (state.tab === "ams") loadStatus();
      openSpool(s.id);
    } catch (e) {
      toast(e.message, true);
    }
  };
  $("#rem-weigh").onclick = () => save({ gross: parseFloat(gross.value), empty_weight: parseFloat(empty.value) });
  $("#rem-save-grams").onclick = () => {
    const g = parseFloat($("#rem-grams").value);
    if (isNaN(g)) return toast("Enter grams", true);
    save({ grams: g });
  };
  if ($("#rem-ams")) $("#rem-ams").onclick = () => save({ percent: ams.slot.remain });
  $("#sheet-body").querySelectorAll("[data-pct]").forEach((b) => (b.onclick = () => save({ percent: Number(b.dataset.pct) })));
  setTimeout(() => gross.focus(), 50);
}

async function linkTag(spoolId, body) {
  try {
    await api(`/api/spools/${spoolId}/tag`, { json: body });
    toast(body.uid === null ? "Tag unlinked" : "Tag linked to spool");
    await loadSpools();
    openSpool(spoolId);
  } catch (e) {
    toast(e.message, true);
  }
}

/** Pick a filament variant from the tag library. */
function groupPicker(title, intro, prefs, onPick) {
  openSheet(
    title,
    `${intro}
     <input type="search" id="dp-search" placeholder="Search filaments, e.g. matte black…" style="margin-bottom:12px">
     <div id="dp-list" class="list"></div>`
  );
  let seq = 0;
  const render = async () => {
    const mine = ++seq;
    const params = new URLSearchParams({ q: $("#dp-search").value.trim(), limit: "40" });
    if (prefs.material) params.set("prefer_material", prefs.material);
    if (prefs.color) params.set("color", prefs.color);
    if (prefs.name) params.set("prefer_name", prefs.name);
    let res;
    try {
      res = await api(`/api/groups?${params}`);
    } catch (e) {
      return toast(e.message, true);
    }
    if (mine !== seq || !$("#dp-list")) return;
    $("#dp-list").innerHTML =
      res.groups.map((g) => groupRow(g, `data-pick="${esc(g.id)}"`)).join("") ||
      `<div class="empty-state">No dumps found. Download the library or upload dumps on the Tags tab.</div>`;
  };
  $("#dp-search").oninput = debounce(render, 250);
  $("#dp-list").onclick = (e) => {
    const b = e.target.closest("[data-pick]");
    if (b) onPick(b.dataset.pick);
  };
  render();
  setTimeout(() => $("#dp-search") && $("#dp-search").focus(), 50);
}

function chooseGroupForSpool(spool) {
  groupPicker(
    "Which filament should the tag say?",
    `<p class="muted small" style="margin-top:0">The AMS shows the material and color stored on the tag, so pick the
       variant that matches <strong>${esc(spool.name || spool.material)}</strong>. A fresh dump of that variant is
       chosen for you, so every tag gets its own UID.</p>`,
    { material: spool.material, color: spool.color_hex },
    (groupId) => writeNextFromGroup(groupId, spool.id)
  );
}

/** New spool, step 1: the filament, from your Spoolman or SpoolmanDB (filter by vendor, search). */
async function newSpool() {
  let vendor = "";
  try {
    vendor = localStorage.getItem("ns-vendor") || "";
  } catch (e) {}
  openSheet(
    "New spool",
    `<p class="muted small" style="margin-top:0">Pick the filament: yours from Spoolman, or any from SpoolmanDB
       (it's added to Spoolman when you create the spool). Next you choose which Bambu tag to write for it.</p>
     <select id="nf-vendor" style="margin-bottom:8px"><option value="">All vendors</option></select>
     <input type="search" id="nf-search" placeholder="Search, e.g. matte black" style="margin-bottom:8px">
     <div id="nf-count" class="muted small" style="margin:0 2px 8px">Loading…</div>
     <div id="nf-list" class="list"></div>
     <div class="muted small" style="margin-top:14px">Can't find it?
       <button class="btn ghost small" id="nf-bambu">Start from a Bambu tag</button> or
       <a href="${esc(spoolmanUrl("/filament/create"))}" target="_blank" rel="noopener">add it in Spoolman ↗</a></div>`
  );
  let items = [];
  let seq = 0;
  let vendorsShown = false;
  const render = async () => {
    const mine = ++seq;
    const params = new URLSearchParams({ q: $("#nf-search").value.trim(), vendor, limit: "150" });
    let res;
    try {
      res = await api(`/api/catalog?${params}`);
    } catch (e) {
      return toast(e.message, true);
    }
    if (mine !== seq || !$("#nf-list")) return;
    if (!vendorsShown) {
      vendorsShown = true;
      if (vendor && !res.vendors.some((v) => v.name === vendor)) {
        vendor = "";
        return render();
      }
      const label = (v) => `${v.name} (${[v.own ? `${v.own} yours` : "", v.db ? `${v.db} in DB` : ""].filter(Boolean).join(", ")})`;
      const mineV = res.vendors.filter((v) => v.own);
      const dbV = res.vendors.filter((v) => !v.own);
      const opt = (v) => `<option value="${esc(v.name)}"${v.name === vendor ? " selected" : ""}>${esc(label(v))}</option>`;
      $("#nf-vendor").innerHTML =
        `<option value="">All vendors</option>` +
        (mineV.length ? `<optgroup label="In your Spoolman">${mineV.map(opt).join("")}</optgroup>` : "") +
        (dbV.length ? `<optgroup label="SpoolmanDB">${dbV.map(opt).join("")}</optgroup>` : "");
    }
    items = res.items;
    $("#nf-count").textContent =
      res.total > res.items.length ? `${res.total} filaments, showing ${res.items.length}: search to narrow down` : `${res.total} filament${res.total === 1 ? "" : "s"}`;
    let lastSource = null;
    $("#nf-list").innerHTML =
      items
        .map((f) => {
          const head = f.source !== lastSource ? `<div class="section-label">${f.source === "db" ? "SpoolmanDB" : "In your Spoolman"}</div>` : "";
          lastSource = f.source;
          const sub = [f.vendor, f.material, f.finish, f.weight ? grams(f.weight) : null].filter(Boolean).join(" · ");
          return `${head}<button class="item" data-key="${esc(f.key)}">${swatch(f.color_hex)}
            <div class="grow"><div class="title">${esc(f.name || f.material || "Filament")}</div>
            <div class="sub">${esc(sub)}</div></div></button>`;
        })
        .join("") || `<div class="empty-state">No filaments found</div>`;
  };
  $("#nf-vendor").onchange = () => {
    vendor = $("#nf-vendor").value;
    try {
      localStorage.setItem("ns-vendor", vendor);
    } catch (e) {}
    render();
  };
  $("#nf-search").oninput = debounce(render, 250);
  $("#nf-list").onclick = (e) => {
    const b = e.target.closest("[data-key]");
    if (b) newSpoolForm({ filament: items.find((f) => f.key === b.dataset.key) }).catch((err) => toast(err.message, true));
  };
  $("#nf-bambu").onclick = () =>
    groupPicker(
      "New spool from a Bambu tag",
      `<p class="muted small" style="margin-top:0">Pick the tag variant. The spool is added to Spoolman as that Bambu Lab filament.</p>`,
      {},
      (groupId) => newSpoolForm({ groupId }).catch((err) => toast(err.message, true))
    );
  render();
}

/** New spool, step 2: which Bambu tag to write (suggested from the filament), size and how full. */
async function newSpoolForm({ filament = null, groupId = null, suggestions = null }) {
  if (filament && !suggestions) {
    const params = new URLSearchParams({
      material: filament.material || "",
      name: [filament.finish, filament.name].filter(Boolean).join(" "),
      limit: "4",
    });
    if (filament.color_hex) params.set("color", filament.color_hex);
    suggestions = (await api(`/api/tag-suggestions?${params}`)).groups;
  }
  let group = null;
  if (groupId) {
    group = (suggestions || []).find((g) => g.id === groupId);
    if (!group) {
      group = await api(`/api/groups/${encodeURIComponent(groupId)}?limit=1`);
      if (suggestions) suggestions = [group, ...suggestions]; // keep a tag picked via "Other tag…" in the list
    }
  } else if (suggestions && suggestions.length) {
    group = suggestions[0];
  }
  const tagWeight = group && group.items && group.items[0] ? group.items[0].weight_g : null;
  const full = (filament && filament.weight) || tagWeight || 1000;
  const fracs = [
    [100, "Full"],
    [75, "¾"],
    [50, "½"],
    [25, "¼"],
  ];
  let pct = 100;
  const head = filament
    ? `<div class="row">${swatch(filament.color_hex, "lg")}<div class="grow"><strong>${esc(filament.name || filament.material)}</strong>
         <div class="muted small">${esc([filament.vendor, filament.material, filament.finish].filter(Boolean).join(" · "))}${
           filament.source === "db" ? ` <span class="pill">SpoolmanDB: added to Spoolman on create</span>` : ""}</div></div>
         <button class="btn ghost small" id="ns-back">Change</button></div>`
    : `<div class="row">${swatch(group.color_hex, "lg")}<div class="grow"><strong>Bambu Lab ${esc(group.label)}</strong>
         <div class="muted small">Added to Spoolman as this Bambu filament (created if missing)</div></div>
         <button class="btn ghost small" id="ns-back">Change</button></div>`;
  openSheet(
    "New spool",
    `<div class="stack">
      ${head}
      <div><div class="section-label" style="margin-top:4px">Bambu tag to write ${filament ? "(suggested)" : ""}</div>
        <div class="muted small" style="margin-bottom:6px">The AMS shows the material and color stored on the tag.</div>
        <div id="ns-tags" class="list"></div></div>
      <div class="form-grid">
        <label>Full spool (g)<input id="ns-initial" type="number" inputmode="decimal" min="1" value="${full}"></label>
        <label>Empty spool (g)<input id="ns-empty" type="number" inputmode="decimal" min="0"
          value="${(filament && filament.spool_weight) || ""}" placeholder="optional"></label>
      </div>
      <div><div class="section-label" style="margin-top:4px">How full is it?</div>
        <div class="chips" id="ns-pct" style="margin:0">${fracs
          .map(([v, l]) => `<button class="chip" data-pct="${v}" aria-pressed="${v === 100}">${l}</button>`)
          .join("")}</div>
        <input id="ns-grams" type="number" inputmode="decimal" min="0" placeholder="…or grams left" style="margin-top:8px"></div>
      <label class="field">Location<input id="ns-location" type="text" placeholder="optional, e.g. Shelf 2"></label>
      <button class="btn" id="ns-go"></button>
      <div id="ns-hint" class="muted small"></div>
    </div>`
  );

  const renderTags = () => {
    let rows;
    if (filament) {
      const list = suggestions || [];
      rows =
        list.map((g) => groupRow(g, `data-tag="${esc(g.id)}"`, group && g.id === group.id)).join("") +
        `<button class="item" id="ns-other"><span class="swatch"></span><div class="grow"><div class="title">Other tag…</div>
           <div class="sub">Search all Bambu tag variants</div></div></button>
         <button class="item${group ? "" : " selected"}" data-tag=""><span class="swatch"></span><div class="grow">
           <div class="title">No tag</div><div class="sub">Just add the spool; write a tag later</div></div></button>`;
    } else {
      rows = groupRow(group, `data-tag="${esc(group.id)}"`, true);
    }
    $("#ns-tags").innerHTML = rows;
    $("#ns-go").textContent = group && canWrite() ? "Add to Spoolman & write tags" : "Add to Spoolman";
    $("#ns-hint").textContent =
      group && !canWrite() ? "Write the tags later from the Android app: open the spool → Write a tag." : "";
    if ($("#ns-other"))
      $("#ns-other").onclick = () =>
        groupPicker(
          "Which tag should it get?",
          `<p class="muted small" style="margin-top:0">Pick the Bambu variant closest to
             <strong>${esc(filament.name || filament.material)}</strong>.</p>`,
          { material: filament.material, color: filament.color_hex, name: [filament.finish, filament.name].filter(Boolean).join(" ") },
          (gid) => newSpoolForm({ filament, groupId: gid, suggestions }).catch((e) => toast(e.message, true))
        );
  };
  renderTags();
  $("#ns-tags").onclick = (e) => {
    const b = e.target.closest("[data-tag]");
    if (!b || !filament) return;
    group = b.dataset.tag ? (suggestions || []).find((g) => g.id === b.dataset.tag) : null;
    renderTags();
  };
  $("#ns-back").onclick = newSpool;
  $("#ns-pct").onclick = (e) => {
    const b = e.target.closest("[data-pct]");
    if (!b) return;
    pct = Number(b.dataset.pct);
    $("#ns-grams").value = "";
    $("#ns-pct").querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", c === b));
  };
  $("#ns-grams").oninput = () =>
    $("#ns-pct").querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", !$("#ns-grams").value && c.dataset.pct == pct));
  $("#ns-go").onclick = async () => {
    const num = (id) => {
      const v = parseFloat($(id).value);
      return isNaN(v) ? null : v;
    };
    const body = {
      group_id: group ? group.id : null,
      filament_id: filament && filament.source !== "db" ? filament.filament_id || filament.id : null,
      external_id: filament && filament.source === "db" ? filament.external_id : null,
      initial_weight: num("#ns-initial"),
      spool_weight: num("#ns-empty"),
      location: $("#ns-location").value.trim() || null,
    };
    if (num("#ns-grams") != null) body.remaining_weight = num("#ns-grams");
    else body.percent = pct;
    $("#ns-go").disabled = true;
    try {
      const res = await api("/api/spools/new", { json: body });
      toast(`Spool #${res.spool.id} added to Spoolman`);
      state.spools = await api("/api/spools");
      if (state.tab === "spools") renderSpools();
      if (res.group_id && canWrite()) writeNextFromGroup(res.group_id, res.spool.id);
      else openSpool(res.spool.id);
    } catch (e) {
      $("#ns-go").disabled = false;
      toast(e.message, true);
    }
  };
}

/** Rotation: ask the server for the next unused dump of a filament variant and open the write sheet. */
async function writeNextFromGroup(groupId, spoolId, skip = []) {
  try {
    const params = new URLSearchParams({ skip: skip.join(",") });
    const d = await api(`/api/groups/${encodeURIComponent(groupId)}/next?${params}`);
    openWrite(d, spoolId, { groupId, skip });
  } catch (e) {
    toast(e.message, true);
  }
}

// ---------------------------------------------------------------------------
// Dumps / tags
// ---------------------------------------------------------------------------
let dumpSeq = 0;
async function loadDumps() {
  const mine = ++dumpSeq;
  const params = new URLSearchParams({ q: $("#dump-search").value.trim(), material: state.material, limit: String(state.dumpLimit) });
  try {
    const res = await api(`/api/groups?${params}`);
    if (mine !== dumpSeq) return; // a newer search is on its way
    state.dumpRes = res;
    renderDumps();
  } catch (e) {
    $("#dump-list").innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
  }
  loadLibrary();
}

function groupRow(g, attrs = "", selected = false) {
  const free = g.unused > 0
    ? `<span class="pill ok">${g.unused} unused</span>`
    : `<span class="pill warn" title="Every dump is on a spool or was written before">all used</span>`;
  return `<button class="item${selected ? " selected" : ""}" ${attrs}>${swatch(g.color_hex)}
    <div class="grow"><div class="title">${esc(g.label)}</div>
    <div class="sub">${esc([g.material, g.material_id, `${g.dumps} dump${g.dumps === 1 ? "" : "s"}`].filter(Boolean).join(" · "))}</div></div>
    <div class="side">${free}${g.on_spools ? `<span class="muted small">${g.on_spools} on spools</span>` : ""}</div></button>`;
}

async function openGroup(id, all = false) {
  let g;
  try {
    g = await api(`/api/groups/${encodeURIComponent(id)}${all ? "?limit=2000" : ""}`);
  } catch (e) {
    return toast(e.message, true);
  }
  const rows = g.items
    .map((d) => dumpRow(d, `data-act="dump" data-id="${esc(d.id)}"`, d.id === g.next))
    .join("");
  openSheet(
    g.label,
    `<div class="stack">
      <div class="row">${swatch(g.color_hex, "lg")}<div class="grow"><strong>${esc(g.label)}</strong>
        <div class="muted small">${esc([g.material, g.material_id].filter(Boolean).join(" · "))}</div></div></div>
      <div class="muted small">${g.dumps} dumps · ${g.pairs} complete spool pairs · ${g.unused} unused · ${g.on_spools} taken</div>
      ${g.next
        ? `<button class="btn" id="group-write">Write next tag</button>
           <p class="muted small" style="margin:0">Uses a dump that isn't on any spool and hasn't been written yet,
           so every tag you make for this filament gets its own UID.${g.unused ? "" : " All dumps have been used, so the least recently written one comes next."}</p>`
        : `<div class="notice danger">None of these dumps can be written.</div>`}
      <div><div class="section-label">Dumps, in rotation order</div><div class="list">${rows}</div>
        ${g.items.length < g.items_total ? `<div class="row center" style="margin-top:10px"><button class="btn secondary small" id="group-all">Show all ${g.items_total}</button></div>` : ""}</div>
    </div>`
  );
  if ($("#group-write")) $("#group-write").onclick = () => writeNextFromGroup(g.id, null);
  if ($("#group-all")) $("#group-all").onclick = () => openGroup(g.id, true);
}

function dumpSource(d) {
  if (d.path.startsWith("bambu-library/")) return "Bambu library";
  if (d.path.startsWith("uploads/")) return "uploaded";
  return d.path;
}

function dumpRow(d, attrs = "", isNext = false) {
  const badges = [];
  if (!d.writable) badges.push(`<span class="pill danger">can't write</span>`);
  else if (d.used_by && d.used_by.length) badges.push(`<span class="pill warn" title="Spools: ${d.used_by.join(", ")}">on #${d.used_by.join(", #")}</span>`);
  else if (d.written) badges.push(`<span class="pill" title="Written ${esc(timeAgo(d.written.time))}">written</span>`);
  if (d.partner) badges.push(`<span class="pill" title="The other tag of the same real spool is in the library too">pair</span>`);
  if (isNext) badges.push(`<span class="pill accent">next</span>`);
  const title = d.color_name ? `${d.name} · ${d.color_name}` : d.name;
  return `<button class="item" ${attrs}>${swatch(d.color_hex)}
    <div class="grow"><div class="title">${esc(title)}</div>
    <div class="sub">${esc([d.material_id, d.weight_g ? d.weight_g + " g" : "", dumpSource(d)].filter(Boolean).join(" · "))}</div></div>
    <div class="side"><span class="mono small">${esc(d.uid)}</span>${badges.join("")}</div></button>`;
}

const MIN_APP_VERSION = "1.1"; // bump when the web UI needs new Android bridge features

function versionOlder(a, b) {
  const pa = String(a || "0").split(".").map(Number), pb = String(b).split(".").map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) < (pb[i] || 0);
  }
  return false;
}

function renderBanner() {
  const banner = $("#app-banner");
  if (nfc && versionOlder(nfcInfo.version, MIN_APP_VERSION)) {
    banner.innerHTML = `<div class="notice danger" style="margin-bottom:12px">This Android app is outdated
      (${esc(nfcInfo.version || "?")}, needs ${MIN_APP_VERSION}). Reusing tags won't work until you update.
      <a href="/app.apk">Download the new APK</a>. If Android says "App not installed", uninstall the old app first.</div>`;
    return;
  }
  if (!nfc) {
    banner.innerHTML = `<div class="notice info" style="margin-bottom:12px">Writing tags needs the Android app
      (this page inside it).${state.info && state.info.apk_available ? ` <a href="/app.apk">Download the APK</a>.` : " Build it as described in the README."}
      In a normal browser you can still download dumps for MIFARE Classic Tool.</div>`;
  } else if (!nfcInfo.mifareClassic) {
    banner.innerHTML = `<div class="notice danger" style="margin-bottom:12px">This phone's NFC chip can't talk to MIFARE
      Classic tags (needs an NXP chip), so it can't write Bambu tags. Scanning UIDs still works.</div>`;
  } else if (!nfcInfo.enabled) {
    banner.innerHTML = `<div class="notice warn" style="margin-bottom:12px">NFC is turned off in Android settings.</div>`;
  } else banner.innerHTML = "";
}

function renderDumps() {
  renderBanner();
  const res = state.dumpRes;
  if (!res) return;
  $("#material-chips").innerHTML = `<select id="material-select" aria-label="Material">${["", ...res.materials]
    .map((m) => `<option value="${esc(m)}"${state.material === m ? " selected" : ""}>${esc(m || "All materials")}</option>`)
    .join("")}</select>`;

  const filtered = $("#dump-search").value.trim() || state.material;
  $("#dump-count").textContent = res.count
    ? filtered
      ? `${res.total.toLocaleString()} of ${res.count.toLocaleString()} filaments`
      : `${res.count.toLocaleString()} filaments · ${res.dump_count.toLocaleString()} dumps`
    : "";
  $("#dump-list").innerHTML = res.groups.length
    ? res.groups.map((g) => groupRow(g, `data-act="group" data-id="${esc(g.id)}"`)).join("")
    : res.scanning && !res.count
      ? `<div class="card empty-state"><h3>Indexing dumps…</h3>This takes a few seconds the first time.</div>`
      : `<div class="card empty-state"><h3>${res.count ? "No match" : "No dumps yet"}</h3>
       ${res.count ? "" : `Download the Bambu library above, upload .bin / .json / .nfc dumps, or copy them into the <span class="mono">dumps/</span> folder on the server.`}</div>`;
  const more = $("#dump-more");
  more.hidden = res.groups.length >= res.total;
  more.textContent = `Show more (${(res.total - res.groups.length).toLocaleString()} left)`;

  const errs = Object.entries(res.errors || {});
  const det = $("#dump-errors");
  det.hidden = !res.error_count;
  det.querySelector("summary").textContent = `${res.error_count} file(s) could not be read`;
  det.querySelector("ul").innerHTML = errs.map(([f, e]) => `<li><span class="mono">${esc(f)}</span>: ${esc(e)}</li>`).join("");
}

// Community dump library ---------------------------------------------------
let libraryPoll = null;
async function loadLibrary() {
  let lib;
  try {
    lib = await api("/api/library");
  } catch (e) {
    return;
  }
  const el = $("#library-card");
  if (!lib.enabled) {
    el.innerHTML = "";
    return;
  }
  let text, btn;
  if (lib.updating) {
    text = lib.present ? "Checking for new dumps…" : "Downloading the library (about 35 MB)…";
    btn = `<button class="btn secondary small" disabled>Working…</button>`;
  } else if (lib.present) {
    const when = lib.commit ? new Date(lib.commit.date).toLocaleDateString(undefined, { dateStyle: "medium" }) : "";
    text = `Bambu RFID Library${when ? ` · last change ${when}` : ""}${lib.scanning ? " · indexing…" : ""}`;
    btn = `<button class="btn secondary small" id="lib-update">Update</button>`;
  } else {
    text = "Bambu RFID Library: thousands of real tag dumps from the community.";
    btn = `<button class="btn small" id="lib-update">Download</button>`;
  }
  el.innerHTML = `<div class="card row" style="margin-bottom:12px;padding:10px 12px">
    <div class="grow small"><a href="${esc(lib.url.replace(/\.git$/, ""))}" target="_blank" rel="noopener">${esc(text)}</a>
    ${lib.error ? `<div class="notice danger" style="margin-top:6px">${esc(lib.error)}</div>` : ""}</div>${btn}</div>`;
  const b = $("#lib-update");
  if (b)
    b.onclick = async () => {
      try {
        await api("/api/library/update", { method: "POST" });
      } catch (e) {
        toast(e.message, true);
      }
      loadLibrary();
    };
  // While a download or the indexing runs, poll and refresh the list when it's done.
  const busy = lib.updating || lib.scanning;
  if (busy && !libraryPoll) {
    libraryPoll = setInterval(async () => {
      const s = await api("/api/library").catch(() => null);
      if (s && !s.updating && !s.scanning) {
        clearInterval(libraryPoll);
        libraryPoll = null;
        if (state.tab === "tags") loadDumps();
        else loadLibrary();
      }
    }, 3000);
  }
}

async function openDump(id) {
  const d = await api(`/api/dumps/${encodeURIComponent(id)}`);
  const i = d.info;
  const used = d.used_by || [];
  const problems = d.problems.length
    ? `<div class="notice danger">${d.problems.map(esc).join("<br>")}</div>`
    : "";
  const label = d.color_name ? `${d.name} · ${d.color_name}` : d.name;
  openSheet(
    label,
    `<div class="stack">
      <div class="row">${swatch(d.color_hex, "lg")}<div class="grow"><strong>${esc(label)}</strong>
        <div class="muted small">${esc(i.filament_type)} · ${esc(i.material_id)} · ${esc(i.variant_id)}</div></div></div>
      ${problems}
      ${!used.length && d.written ? `<div class="notice warn">Already written to a tag (${esc(timeAgo(d.written.time))}). Writing it again gives two tags the same UID.</div>` : ""}
      ${used.length ? `<div class="notice warn">Already on spool(s) ${used.map((u) => "#" + u).join(", ")}. If you write it again, the AMS can't tell those spools apart, and you'll have to confirm which one is loaded.</div>` : ""}
      <dl class="kv">
        <dt>UID</dt><dd class="mono">${esc(d.uid)}</dd>
        <dt>Color</dt><dd class="mono">#${esc(i.color_rgba)}</dd>
        <dt>Spool weight</dt><dd>${i.spool_weight_g} g${i.length_m ? ` · ${i.length_m} m` : ""}</dd>
        <dt>Nozzle</dt><dd>${i.hotend_min_c}–${i.hotend_max_c} °C</dd>
        <dt>Bed</dt><dd>${i.bed_temp_c} °C</dd>
        <dt>Drying</dt><dd>${i.drying_temp_c} °C · ${i.drying_time_h} h</dd>
        <dt>Produced</dt><dd>${esc(i.production_date || "–")}</dd>
        <dt>File</dt><dd class="mono">${d.files.map(esc).join("<br>")}</dd>
      </dl>
      <div class="row">
        <button class="btn" id="dump-write" ${d.writable ? "" : "disabled"}>Write to tag…</button>
        <a class="btn secondary" href="/api/dumps/${esc(d.id)}/download.mct">.mct</a>
        <a class="btn secondary" href="/api/dumps/${esc(d.id)}/download.bin">.bin</a>
      </div></div>`
  );
  $("#dump-write").onclick = () => openWrite(d, null);
}

async function openWrite(dump, spoolId, ctx = null) {
  await ensureSpools();
  const d = typeof dump === "string" ? await api(`/api/dumps/${encodeURIComponent(dump)}`) : dump;
  const usedBy = (d.used_by || []).filter((u) => u !== spoolId);
  const label = d.color_name ? `${d.name} · ${d.color_name}` : d.name;
  let chosen = spoolId;

  const render = () => {
    const sp = state.spools.find((s) => s.id === chosen);
    openSheet(
      "Write tag",
      `<div class="stack">
        <div class="row">${swatch(d.color_hex, "lg")}<div class="grow"><strong>${esc(label)}</strong>
          <div class="muted small mono">UID ${esc(d.uid)}</div></div>
          ${ctx ? `<button class="btn ghost small" id="w-other" title="Pick the next dump in rotation instead">Use another</button>` : ""}</div>
        ${ctx && d.group ? `<div class="muted small">Rotating through ${esc(d.group.label)}: ${d.group.unused} unused dump${d.group.unused === 1 ? "" : "s"} left.</div>` : ""}
        <div>
          <div class="section-label">Link to spool</div>
          ${sp ? spoolRow(sp, 'id="w-spool"') : `<button class="item" id="w-spool"><span class="swatch"></span><div class="grow"><div class="title">No spool</div><div class="sub">Tap to choose (optional)</div></div></button>`}
        </div>
        ${!usedBy.length && d.written ? `<div class="notice warn">This dump was already written to a tag (${esc(timeAgo(d.written.time))}). Every dump of this filament has been used, so a UID will repeat.</div>` : ""}
        ${usedBy.length ? `<div class="notice warn">This dump is already on spool(s) ${usedBy.map((u) => "#" + u).join(", ")}. Both tags will have the same UID, so the AMS can't tell them apart. You'll be asked to confirm which spool is loaded.</div>` : ""}
        <div class="notice info">You'll write <strong>two</strong> blank <strong>Gen2 / CUID</strong> tags, one for each side of
          the spool. ${d.partner_id ? "The second one gets the partner dump: the other tag of the same real Bambu spool." : "The second one gets the same dump (this one has no partner in the library), which works just as well."}
          Gen1a tags can't be written from a phone.</div>
        <div class="muted small">Tags written by this app before can be reused: the app unlocks and wipes them first.
          If a tag isn't a magic tag, the app stops before anything is written.</div>
        ${canWrite() ? `<button class="btn" id="w-go">Write tag</button>` : `<div class="notice danger">${nfc ? "This phone can't write MIFARE Classic tags." : "Open this page in the Android app to write tags."}</div>`}
      </div>`
    );
    $("#w-spool").onclick = () =>
      spoolPicker("Link to spool", state.spools, (id) => {
        chosen = id;
        render();
      });
    if ($("#w-go")) $("#w-go").onclick = () => startWrite(d, chosen);
    if ($("#w-other")) $("#w-other").onclick = () => writeNextFromGroup(ctx.groupId, chosen, [...ctx.skip, d.uid]);
  };
  render();
}

// ---------------------------------------------------------------------------
// NFC bridge (Android app)
// ---------------------------------------------------------------------------
let nfcHandler = null;
window.nfcEvent = (ev) => {
  if (nfcHandler) nfcHandler(ev);
};

function overlay({ title, text = "", progress = null, mode = "", next = null }) {
  const nb = $("#nfc-next");
  nb.hidden = !next;
  if (next) {
    nb.textContent = next.label;
    nb.onclick = next.onClick;
  }
  $("#nfc-overlay").hidden = false;
  $("#nfc-title").textContent = title;
  $("#nfc-text").textContent = text;
  $(".nfc-card").className = "nfc-card " + mode;
  $(".progress").hidden = progress === null;
  if (progress !== null) $("#nfc-progress").style.width = `${progress}%`;
  $("#nfc-cancel").hidden = mode === "done" || mode === "failed";
  $("#nfc-done").hidden = !(mode === "done" || mode === "failed");
}

function closeOverlay() {
  $("#nfc-overlay").hidden = true;
  nfcHandler = null;
}

/** Writes one tag. A spool gets two (one per side), so after side 1 the app offers side 2:
 *  the partner dump (other tag of the same real spool) when the library has it, else the same dump. */
function startWrite(dump, spoolId, side = 1) {
  const job = { name: dump.name, uid: dump.uid, blocks: dump.blocks };
  const which = side === 1 ? "first" : "second";
  overlay({
    title: side === 1 ? "Hold the tag to the phone" : "Now the tag for the other side",
    text: `Hold a blank Gen2/CUID tag (the ${which} one) against the back of the phone and keep it still.`,
    progress: 0,
  });
  nfcHandler = async (ev) => {
    if (ev.type === "progress") {
      overlay({ title: `Writing tag ${side} of 2…`, text: ev.message || "Don't move the tag", progress: Math.round((ev.step / ev.total) * 100) });
    } else if (ev.type === "written") {
      try {
        await api(`/api/dumps/${encodeURIComponent(dump.id)}/written`, { json: { spool_id: spoolId || null } });
        state.spools = [];
      } catch (e) {
        toast("Written, but saving it on the server failed: " + e.message, true);
      }
      if (state.tab === "tags") loadDumps();
      overlay({ title: `Tag ${side} written ✓, now verify`, text: "Take the tag away, then hold it to the phone again to check it.", progress: 100 });
      nfc.verifyTag(JSON.stringify(job));
    } else if (ev.type === "verified") {
      if (!ev.ok) {
        overlay({ title: "Verification failed", text: ev.message || "The tag doesn't match the dump. Try writing again.", mode: "failed" });
      } else if (side === 1) {
        overlay({
          title: "Tag 1 verified ✓",
          text: "Spools have a tag on each side, so the AMS reads them whichever way round they sit. Write the second tag now?",
          mode: "done",
          next: { label: "Write tag 2 (other side)", onClick: () => writeSecondSide(dump, spoolId) },
        });
      } else {
        overlay({
          title: "Both tags written ✓",
          text: spoolId ? `Linked to spool #${spoolId}. Stick one tag on each side of the spool and load it into the AMS.` : "Stick one tag on each side of the spool.",
          mode: "done",
        });
      }
    } else if (ev.type === "error") {
      overlay({ title: "Couldn't write the tag", text: ev.message, mode: "failed" });
    } else if (ev.type === "cancelled") {
      closeOverlay();
    }
  };
  nfc.writeTag(JSON.stringify(job));
}

async function writeSecondSide(dump, spoolId) {
  let second = dump;
  if (dump.partner_id) {
    try {
      second = await api(`/api/dumps/${encodeURIComponent(dump.partner_id)}`);
    } catch (e) {
      second = dump; // fall back to the same dump: identical tags work just as well
    }
  }
  startWrite(second, spoolId, 2);
}

function scanTag(onUid) {
  overlay({ title: "Scan a tag", text: "Hold any tag or spool to the phone." });
  nfcHandler = (ev) => {
    if (ev.type === "scanned") {
      closeOverlay();
      onUid(ev.uid, ev);
    } else if (ev.type === "error") {
      overlay({ title: "Scan failed", text: ev.message, mode: "failed" });
    } else if (ev.type === "cancelled") closeOverlay();
  };
  nfc.scanTag();
}

async function showScanResult(uid) {
  const res = await api(`/api/tags/${encodeURIComponent(uid)}`);
  const spools = res.spools.map((s) => spoolRow(s, `data-act="spool" data-id="${s.id}"`)).join("");
  const dumps = res.dumps.map((d) => dumpRow(d, `data-act="dump" data-id="${esc(d.id)}"`)).join("");
  openSheet(
    "Tag " + (res.uid || uid),
    `<div class="stack">
      ${spools ? `<div><div class="section-label">Spools</div><div class="list">${spools}</div></div>` : `<div class="notice warn">No spool is linked to this tag.</div>`}
      ${dumps ? `<div><div class="section-label">Matching dump</div><div class="list">${dumps}</div></div>` : ""}
      ${spools ? "" : `<button class="btn" id="scan-link">Link to a spool…</button>`}
    </div>`
  );
  if ($("#scan-link"))
    $("#scan-link").onclick = async () => {
      await ensureSpools();
      spoolPicker("Link tag to spool", state.spools, (id) => linkTag(id, { uid }));
    };
}

// ---------------------------------------------------------------------------
// History
// ---------------------------------------------------------------------------
let historyCache = [];
async function loadHistory() {
  try {
    const hist = await api("/api/history");
    historyCache = hist;
    await ensureSpools();
    const byId = Object.fromEntries(state.spools.map((s) => [s.id, s]));
    $("#history-list").innerHTML = hist.length
      ? hist.map((h) => renderHistory(h, byId)).join("")
      : `<div class="card empty-state"><h3>No prints recorded yet</h3>Usage appears here after a print finishes.</div>`;
  } catch (e) {
    $("#history-list").innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
  }
}

function renderHistory(h, byId) {
  const cls = h.status === "FINISH" ? "ok" : "warn";
  const total = h.items.reduce((a, i) => a + i.grams, 0);
  const items = h.items
    .map((i) => {
      const s = byId[i.spool_id];
      return `<li>${swatch(s?.color_hex)}<span class="grow">${esc(i.label)} → ${i.spool_id ? esc(s ? spoolTitle(s) : "#" + i.spool_id) : "<em>no spool</em>"}</span>
        <strong>${i.grams} g</strong>${i.manual ? `<span class="pill">by hand</span>` : ""}${i.error ? `<span class="pill danger" title="${esc(i.error)}">not booked</span>` : ""}</li>`;
    })
    .join("");
  const un = (h.unattributed || []).map((u) => `<li class="muted">${esc(u.type)} #${esc(u.color)}: ${u.grams} g not matched to a slot</li>`).join("");
  const measured = h.items.filter((i) => !i.manual).length;
  const source = measured ? (h.source === "3mf" ? "from the sliced file" : "from the AMS remaining %") : "";
  const empty = !h.items.length;
  const note = !h.note || h.source === "3mf"
    ? ""
    : empty
      ? `<div class="notice warn" style="margin-top:8px">Usage couldn't be measured: ${esc(h.note)}.</div>`
      : measured
        ? `<div class="notice info" style="margin-top:8px">Not exact: ${esc(h.note)}.</div>`
        : `<div class="muted small" style="margin-top:6px">Not measured automatically: ${esc(h.note)}.</div>`;
  return `<div class="card">
    <div class="row"><strong class="grow">${esc(h.job || "Print")}</strong>
      <span class="pill ${cls}">${esc(h.status.toLowerCase())}${h.status !== "FINISH" && h.percent != null ? ` @ ${h.percent}%` : ""}</span></div>
    <div class="muted small">${esc([h.printer, timeAgo(h.time), `${Math.round(total)} g`, source].filter(Boolean).join(" · "))}</div>
    <ul class="hist-items">${items || '<li class="muted">No usage booked</li>'}${un}</ul>
    ${note}
    <div class="row" style="margin-top:8px"><button class="btn ${empty ? "" : "ghost "}small" data-act="hist-usage" data-id="${esc(h.id)}">${empty ? "Enter usage" : "Add usage"}</button></div></div>`;
}

/** Book grams by hand for a print the tracker couldn't measure. */
async function openManualUsage(id) {
  const h = historyCache.find((x) => x.id === id);
  if (!h) return;
  await ensureSpools();
  const rows = (h.slots_used && h.slots_used.length ? h.slots_used : [{ slot: "", label: "", spool_id: null }]).map((r) => ({ ...r }));
  const options = (sel) =>
    `<option value="">Choose spool…</option>` +
    state.spools
      .map((s) => `<option value="${s.id}"${s.id === sel ? " selected" : ""}>${esc(spoolTitle(s))}${s.location ? " · " + esc(s.location) : ""} (${grams(s.remaining_weight)})</option>`)
      .join("");
  const render = () => {
    $("#mu-rows").innerHTML = rows
      .map(
        (r, i) => `<div class="mu-row" data-i="${i}">
          ${r.label ? `<div class="section-label" style="margin:0 0 4px">${esc(r.label)}${r.tray_type ? " · " + esc(r.tray_type) : ""}</div>` : ""}
          <div class="row" style="gap:8px;flex-wrap:nowrap">
            <select class="mu-spool grow" style="min-width:0">${options(r.spool_id)}</select>
            <input class="mu-grams" type="number" inputmode="decimal" min="0" step="0.1" placeholder="g" style="width:90px" value="${r.grams ?? ""}">
          </div></div>`
      )
      .join("");
  };
  openSheet(
    `Usage · ${h.job || "Print"}`,
    `<p class="muted small" style="margin-top:0">Enter the grams this print used. Bambu Studio shows them in the slice
       preview, per filament. They're deducted from the spools in Spoolman.</p>
     <div id="mu-rows" class="stack"></div>
     <div class="row" style="margin-top:10px"><button class="btn ghost small" id="mu-add">+ Another spool</button></div>
     <div class="row" style="margin-top:14px"><button class="btn" id="mu-save">Book usage</button></div>`
  );
  render();
  const collect = () =>
    [...$("#mu-rows").querySelectorAll(".mu-row")].forEach((el) => {
      const r = rows[Number(el.dataset.i)];
      r.spool_id = Number(el.querySelector(".mu-spool").value) || null;
      const g = parseFloat(el.querySelector(".mu-grams").value);
      r.grams = isNaN(g) ? null : g;
    });
  $("#mu-add").onclick = () => {
    collect();
    rows.push({ slot: "", label: "", spool_id: null });
    render();
  };
  $("#mu-save").onclick = async () => {
    collect();
    const items = rows
      .filter((r) => r.grams > 0)
      .map((r) => ({ spool_id: r.spool_id, grams: r.grams, slot: r.slot || null, label: r.label || null }));
    if (!items.length) return toast("Enter the grams used", true);
    if (items.some((i) => !i.spool_id)) return toast("Choose a spool for each row", true);
    try {
      await api(`/api/history/${encodeURIComponent(id)}/usage`, { json: { items } });
      closeSheet();
      toast(`Booked ${Math.round(items.reduce((a, i) => a + i.grams, 0))} g`);
      state.spools = [];
      loadHistory();
    } catch (e) {
      toast(e.message, true);
    }
  };
}

// ---------------------------------------------------------------------------
// Printer view: everything the printer reports over MQTT
// ---------------------------------------------------------------------------
const SPEED_LEVELS = { 1: "Silent", 2: "Standard", 3: "Sport", 4: "Ludicrous" };
const STAGES = {
  0: "Printing", 1: "Auto bed leveling", 2: "Heatbed preheating", 3: "Vibration compensation", 4: "Changing filament",
  5: "M400 pause", 6: "Paused: filament ran out", 7: "Heating nozzle", 8: "Calibrating extrusion", 9: "Scanning bed surface",
  10: "Inspecting first layer", 11: "Identifying build plate", 12: "Calibrating micro lidar", 13: "Homing toolhead",
  14: "Cleaning nozzle tip", 15: "Checking extruder temperature", 16: "Paused by user", 17: "Paused: front cover fell",
  18: "Calibrating micro lidar", 19: "Calibrating extrusion flow", 20: "Paused: nozzle temperature error",
  21: "Paused: bed temperature error", 22: "Unloading filament", 23: "Paused: skipped step", 24: "Loading filament",
  25: "Calibrating motor noise", 26: "Paused: AMS lost", 27: "Paused: heatbreak fan too slow",
  28: "Paused: chamber temperature error", 29: "Cooling chamber", 30: "Paused by G-code", 31: "Motor noise showoff",
  32: "Paused: nozzle clumping", 33: "Paused: cutter error", 34: "Paused: first layer error", 35: "Paused: nozzle clog",
};
const printerView = { data: null, open: new Set(["root"]), query: "", busy: false };

const num = (v) => (v === null || v === undefined || v === "" || isNaN(Number(v)) ? null : Number(v));
/** Multi-nozzle printers pack target << 16 | current into one number. */
function packedTemp(v) {
  const n = num(v);
  if (n === null) return null;
  return n > 0xffff ? { cur: n & 0xffff, tar: n >>> 16 } : { cur: n, tar: null };
}
const deg = (v) => (v === null || v === undefined ? "–" : `${Math.round(v * 10) / 10} °C`);
const fanPct = (v) => (num(v) === null ? null : Math.round((num(v) / 15) * 100));
const hex4 = (n) => (n >>> 0).toString(16).toUpperCase().padStart(8, "0").replace(/^(.{4})/, "$1_");
function hmsCode(h) {
  const a = (num(h.attr) || 0) >>> 0, c = (num(h.code) || 0) >>> 0;
  const p = (x) => x.toString(16).toUpperCase().padStart(4, "0");
  return `HMS_${p(a >>> 16)}_${p(a & 0xffff)}_${p(c >>> 16)}_${p(c & 0xffff)}`;
}
function slotLabelFor(code) {
  const v = num(code);
  if (v === null || v < 0 || v === 255 || v === 65535) return null;
  let ams, tray;
  if (v >= 256) {
    ams = v >> 8;
    tray = v & 0xff;
    if (ams === 255) return null;
    if (ams === 254) return "External";
  } else {
    if (v === 254) return "External";
    if (v >= 128) return `HT${v - 127}`;
    ams = Math.floor(v / 4);
    tray = v % 4;
  }
  return ams >= 128 ? `HT${ams - 127}` : `${String.fromCharCode(65 + ams)}${tray + 1}`;
}
function ipFromInt(n) {
  const v = num(n);
  if (!v) return null;
  return [v & 255, (v >>> 8) & 255, (v >>> 16) & 255, (v >>> 24) & 255].join(".");
}
function minutes(m) {
  const v = num(m);
  if (v === null) return "–";
  const h = Math.floor(v / 60);
  return h ? `${h} h ${v % 60} min` : `${v} min`;
}
const yesNo = (v) => (v === true || v === "enable" || v === "on" ? "on" : v === false || v === "disable" || v === "off" ? "off" : String(v ?? "–"));
const kvRows = (rows) =>
  `<dl class="kv">${rows.filter((r) => r && r[1] !== null && r[1] !== undefined && r[1] !== "").map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>`;
const pcard = (title, body, extra = "") => (body ? `<div class="card pcard ${extra}"><h3>${esc(title)}</h3>${body}</div>` : "");

async function loadPrinterView() {
  if (printerView.busy) return;
  printerView.busy = true;
  try {
    if (!state.info || !state.info.printers) state.info = await api("/api/info");
    const printers = state.info.printers || [];
    if (!printers.length) {
      $("#printer-view").innerHTML = `<div class="card empty-state"><h3>No printer configured</h3></div>`;
      return;
    }
    const data = await Promise.all(printers.map((p) => api(`/api/printers/${encodeURIComponent(p.serial)}/report`)));
    printerView.data = data;
    renderPrinterView();
  } catch (e) {
    $("#printer-view").innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
  } finally {
    printerView.busy = false;
  }
}

function renderPrinterView() {
  const view = $("#printer-view");
  if (!view || !printerView.data) return;
  // Keep the raw-data search box and tree state across refreshes.
  if (!$("#pv-cards")) {
    view.innerHTML = `<div id="pv-cards"></div>
      <div class="card pcard" id="pv-raw"><div class="row"><h3 class="grow">All data</h3>
        <button class="btn ghost small" id="pv-copy">Copy JSON</button></div>
        <input type="search" id="pv-search" placeholder="Search any field, e.g. humidity, temp, fan…" style="margin:8px 0">
        <div id="pv-tree" class="tree mono"></div></div>`;
    $("#pv-search").oninput = () => {
      printerView.query = $("#pv-search").value.trim().toLowerCase();
      renderRawTree();
    };
    $("#pv-copy").onclick = async () => {
      try {
        await navigator.clipboard.writeText(JSON.stringify(printerView.data, null, 2));
        toast("Copied");
      } catch (e) {
        toast("Couldn't copy", true);
      }
    };
    $("#pv-cards").addEventListener("toggle", (e) => {
      const d = e.target;
      if (d.dataset && d.dataset.path) d.open ? printerView.open.add(d.dataset.path) : printerView.open.delete(d.dataset.path);
    }, true);
    $("#pv-tree").addEventListener("toggle", (e) => {
      const d = e.target;
      if (d.dataset && d.dataset.path) d.open ? printerView.open.add(d.dataset.path) : printerView.open.delete(d.dataset.path);
    }, true);
  }
  $("#pv-cards").innerHTML = printerView.data.map(printerCards).join("");
  renderRawTree();
}

function printerCards(d) {
  const r = d.report || {};
  const dev = r.device || {};
  const versions = d.versions || [];
  const ota = versions.find((m) => m.name === "ota") || {};
  const model = ota.product_name || "";
  const ams = r.ams || {};
  const units = ams.ams || [];
  const trays = {};
  units.forEach((u) => (u.tray || []).forEach((t) => {
    const a = num(u.id), id = num(t.id);
    trays[a >= 128 ? `HT${a - 127}` : `${String.fromCharCode(65 + a)}${id + 1}`] = t;
  }));
  const traySwatch = (label) => {
    const t = trays[label];
    return t ? swatch((t.tray_color || "").slice(0, 6)) : "";
  };
  const gs = (r.gcode_state || "").toUpperCase();
  const pillCls = { RUNNING: "accent", PREPARE: "accent", PAUSE: "warn", FAILED: "danger", FINISH: "ok" }[gs] || "";
  const updated = d.last_update ? `updated ${Math.max(0, Math.round(Date.now() / 1000 - d.last_update))} s ago` : "no data yet";

  // Overview
  const head = `<div class="card pcard"><div class="row"><div class="grow"><h2 style="margin:0">${esc(d.name)}</h2>
      <div class="muted small">${esc([model, d.serial, ota.sw_ver ? "firmware " + ota.sw_ver : ""].filter(Boolean).join(" · "))}</div></div>
      <span class="pill ${pillCls}">${esc((r.gcode_state || (d.connected ? "connected" : "offline")).toLowerCase())}</span></div>
      <div class="muted small" style="margin-top:6px">${d.connected ? "Connected" : "Not connected"} · ${updated}${d.error ? " · " + esc(d.error) : ""}</div></div>`;

  // Job
  const pct = num(r.mc_percent);
  const stage = num(r.stg_cur);
  const stageName = stage !== null && stage >= 0 && stage !== 255 ? STAGES[stage] || `Stage ${stage}` : null;
  const mapping = (r.mapping || []).map((c, i) => {
    const l = slotLabelFor(c);
    return l ? `${traySwatch(l)} Filament ${i + 1} → ${esc(l)}` : null;
  }).filter(Boolean);
  const errs = [];
  if (num(r.print_error)) errs.push(`Print error ${hex4(num(r.print_error))}`);
  if (r.mc_print_error_code && r.mc_print_error_code !== "0") errs.push(`Error code ${esc(r.mc_print_error_code)}`);
  (r.hms || []).forEach((h) => errs.push(hmsCode(h)));
  const remaining = num(r.mc_remaining_time);
  const eta = remaining && ["RUNNING", "PREPARE", "PAUSE"].includes(gs)
    ? new Date(Date.now() + remaining * 60000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : null;
  const planned = (r.stg || []).map((x) => STAGES[x] || `Stage ${x}`);
  const job = r.subtask_name || gs ? pcard("Print job",
    `${r.subtask_name ? `<div class="row"><strong class="grow">${esc(r.subtask_name)}</strong><span class="muted small">${pct ?? 0}%</span></div>
      <div class="bar" style="margin:6px 0 10px"><div style="width:${pct || 0}%"></div></div>` : ""}
     ${kvRows([
       ["Stage", stageName ? esc(stageName) : null],
       ["Layer", num(r.total_layer_num) ? `${r.layer_num ?? 0} / ${r.total_layer_num}` : null],
       ["Remaining", remaining ? esc(minutes(remaining)) + (eta ? ` · done ≈ ${eta}` : "") : null],
       ["Speed", num(r.spd_lvl) ? `${esc(SPEED_LEVELS[r.spd_lvl] || r.spd_lvl)} (${r.spd_mag ?? 100}%)` : null],
       ["Plate", num(r.plate_idx) ? `${r.plate_idx}${num(r.plate_cnt) > 1 ? " of " + r.plate_cnt : ""}` : null],
       ["Source", r.print_type ? esc(r.print_type) : null],
       ["File", r.gcode_file ? esc(r.gcode_file) : null],
       ["Filaments", mapping.length ? mapping.join("<br>") : null],
       ["Errors", errs.length ? `<span class="danger-text">${errs.map(esc).join("<br>")}</span>` : "none"],
     ])}
     ${planned.length ? `<details class="small" style="margin-top:8px" data-path="planned-${esc(d.serial)}"${printerView.open.has(`planned-${d.serial}`) ? " open" : ""}><summary class="muted">Planned stages (${planned.length})</summary><ol>${planned.map((x) => `<li>${esc(x)}</li>`).join("")}</ol></details>` : ""}`) : "";

  // Temperatures
  const temps = [];
  const ext = (dev.extruder && dev.extruder.info) || [];
  ext.forEach((e) => {
    const t = packedTemp(e.temp);
    const name = ext.length > 1 ? (num(e.id) === 0 ? "Right nozzle" : "Left nozzle") : "Nozzle";
    if (t) temps.push([name, t.cur, t.tar]);
  });
  if (!ext.length && num(r.nozzle_temper) !== null) temps.push(["Nozzle", num(r.nozzle_temper), num(r.nozzle_target_temper)]);
  const bed = packedTemp(dev.bed && dev.bed.info && dev.bed.info.temp);
  if (bed) temps.push(["Bed", bed.cur, bed.tar ?? num(r.bed_target_temper)]);
  else if (num(r.bed_temper) !== null) temps.push(["Bed", num(r.bed_temper), num(r.bed_target_temper)]);
  const ch = packedTemp(dev.ctc && dev.ctc.info && dev.ctc.info.temp);
  if (ch) temps.push(["Chamber", ch.cur, ch.tar]);
  else if (num(r.chamber_temper) !== null) temps.push(["Chamber", num(r.chamber_temper), null]);
  const tempCard = pcard("Temperatures", `<div class="stats">${temps.map(([n, c, t]) =>
    `<div class="stat"><div class="muted small">${esc(n)}</div><div class="stat-v">${deg(c)}</div>
      <div class="muted small">${t ? "→ " + deg(t) : "off"}</div></div>`).join("")}</div>`);

  // Fans
  const fans = [["Part cooling", r.cooling_fan_speed], ["Aux", r.big_fan1_speed], ["Chamber", r.big_fan2_speed], ["Heatbreak", r.heatbreak_fan_speed]]
    .map(([n, v]) => [n, fanPct(v)]).filter(([, v]) => v !== null);
  const duct = dev.airduct ? { 0: "cooling", 1: "heating" }[dev.airduct.modeCur] ?? `mode ${dev.airduct.modeCur}` : null;
  const fanCard = pcard("Fans", `${fans.map(([n, v]) => `<div class="row small" style="margin:4px 0"><span style="width:96px">${esc(n)}</span>
      <div class="bar grow"><div style="width:${v}%"></div></div><span style="width:40px;text-align:right">${v}%</span></div>`).join("")}
    ${duct ? `<div class="muted small" style="margin-top:6px">Air duct: ${esc(duct)}</div>` : ""}`);

  // Nozzles
  const noz = (dev.nozzle && dev.nozzle.info) || [];
  const nozCard = noz.length ? pcard("Nozzles", noz.map((n) => {
    const e = ext.find((x) => num(x.id) === num(n.id)) || {};
    const loaded = slotLabelFor(e.snow);
    const t = loaded ? trays[loaded] : null;
    const name = noz.length > 1 ? (num(n.id) === 0 ? "Right" : "Left") : "Nozzle";
    return `<div style="margin-bottom:8px"><strong>${esc(name)}</strong>${kvRows([
      ["Type", esc(n.type || "–")],
      ["Diameter", n.diameter ? `${n.diameter} mm` : null],
      ["Wear", num(n.wear) !== null ? `${n.wear}` : null],
      ["Loaded", loaded ? `${traySwatch(loaded)} ${esc(loaded)}${t ? " · " + esc(t.tray_sub_brands || t.tray_type || "") : ""}` : "nothing"],
    ])}</div>`;
  }).join("")) : (r.nozzle_type ? pcard("Nozzle", kvRows([["Type", esc(r.nozzle_type)], ["Diameter", `${esc(r.nozzle_diameter)} mm`]])) : "");

  // AMS units
  const amsNames = versions.filter((m) => /^n3f|^n3s|^ams/i.test(m.name || ""));
  const amsCards = units.map((u, i) => {
    const a = num(u.id);
    const label = a >= 128 ? `AMS HT ${a - 127}` : `AMS ${String.fromCharCode(65 + a)}`;
    const ver = amsNames[i];
    const dry = num(u.dry_time);
    const ds = u.dry_setting || {};
    const trayRows = (u.tray || []).map((t) => {
      const l = a >= 128 ? `HT${a - 127}` : `${String.fromCharCode(65 + a)}${num(t.id) + 1}`;
      if (!t.tray_type) return `<li><span class="slot-label">${esc(l)}</span><span class="muted">empty</span></li>`;
      const rem = num(t.remain);
      const bbl = t.tray_uuid && !/^0+$/.test(t.tray_uuid);
      return `<li>${swatch((t.tray_color || "").slice(0, 6))}<span class="slot-label">${esc(l)}</span>
        <span class="grow">${esc(t.tray_sub_brands || t.tray_type)}<span class="muted small"> · ${esc(t.nozzle_temp_min || "?")}–${esc(t.nozzle_temp_max || "?")} °C${num(t.drying_temp) ? ` · dry ${esc(t.drying_temp)} °C ${esc(t.drying_time)} h` : ""}${bbl ? " · tag" : ""}</span></span>
        <strong>${rem !== null && rem >= 0 ? rem + "%" : "–"}</strong></li>`;
    }).join("");
    return pcard(`${label}${ver && ver.product_name ? " · " + ver.product_name : ""}`,
      `${kvRows([
        ["Humidity", u.humidity_raw ? `${esc(u.humidity_raw)}%${u.humidity ? ` (level ${esc(u.humidity)})` : ""}` : u.humidity ? `level ${esc(u.humidity)}` : null],
        ["Temperature", u.temp ? deg(num(u.temp)) : null],
        ["Dryer", dry ? `drying, ${esc(minutes(dry))} left${num(ds.dry_temperature) > 0 ? ` at ${ds.dry_temperature} °C` : ""}${ds.dry_filament ? " · " + esc(ds.dry_filament) : ""}` : u.dry_setting ? "off" : null],
        ["Firmware", ver ? esc(ver.sw_ver) : null],
      ])}
      <ul class="hist-items pv-trays">${trayRows}</ul>`);
  }).join("");

  // External spools
  const vir = (r.vir_slot || []).filter((t) => t.tray_type);
  const extCard = vir.length ? pcard("External spools", `<ul class="hist-items">${vir.map((t) =>
    `<li>${swatch((t.tray_color || "").slice(0, 6))}<span class="grow">${esc(t.tray_sub_brands || t.tray_type)}</span>
     <span class="muted small">${esc(t.nozzle_temp_min)}–${esc(t.nozzle_temp_max)} °C</span></li>`).join("")}</ul>`) : "";

  // Camera & AI
  const cam = r.ipcam || {};
  const xc = r.xcam || {};
  const kb = (free, total) => (num(total) ? `${(num(free) / 1048576).toFixed(1)} of ${(num(total) / 1048576).toFixed(1)} GB free` : null);
  const camCard = r.ipcam || r.xcam ? pcard("Camera & AI", kvRows([
    ["Resolution", cam.resolution ? esc(cam.resolution) : null],
    ["Recording", cam.ipcam_record ? yesNo(cam.ipcam_record) : null],
    ["Timelapse", cam.timelapse ? yesNo(cam.timelapse) : null],
    ["Storage", kb(cam.tl_internal_free_kb, cam.tl_internal_total_kb)],
    ["Spaghetti detection", xc.spaghetti_detector !== undefined ? yesNo(xc.spaghetti_detector) : null],
    ["First layer inspection", xc.first_layer_inspector !== undefined ? yesNo(xc.first_layer_inspector) : null],
    ["Plate marker detection", xc.buildplate_marker_detector !== undefined ? yesNo(xc.buildplate_marker_detector) : null],
    ["Pause on problems", xc.print_halt !== undefined ? `${yesNo(xc.print_halt)}${xc.halt_print_sensitivity ? " (" + esc(xc.halt_print_sensitivity) + ")" : ""}` : null],
    ["Skip parts", xc.allow_skip_parts !== undefined ? yesNo(xc.allow_skip_parts) : null],
  ])) : "";

  // System
  const lights = (r.lights_report || []).map((l) => `${esc((l.node || "").replace(/_/g, " "))}: ${esc(l.mode)}`).join("<br>");
  const up = r.upgrade_state || {};
  const newVer = [up.ota_new_version_number, up.ams_new_version_number, up.ahb_new_version_number, up.ext_new_version_number].filter(Boolean);
  const sysCard = pcard("System", kvRows([
    ["Wi-Fi", r.wifi_signal ? esc(r.wifi_signal) : null],
    ["IP address", r.net && r.net.info && r.net.info[0] ? esc(ipFromInt(r.net.info[0].ip)) : null],
    ["Lights", lights || null],
    ["SD card", r.sdcard === undefined ? null : r.sdcard ? "inserted" : `<span class="warn-text">none</span>`],
    ["Build plate", dev.plate && dev.plate.cur_id ? esc(dev.plate.cur_id) : null],
    ["Updates", newVer.length ? `<span class="warn-text">available: ${newVer.map(esc).join(", ")}</span>` : up.status ? "up to date" : null],
  ]));

  // Firmware
  const fwCard = versions.length ? pcard("Firmware", `<table class="pv-table"><tr><th>Module</th><th>Version</th><th>Hardware</th></tr>${versions.map((m) =>
    `<tr><td>${esc(m.product_name || m.name)}</td><td class="mono">${esc(m.sw_ver || "–")}</td><td class="mono">${esc(m.hw_ver || "")}</td></tr>`).join("")}</table>`) : "";

  return `${head}<div class="pgrid">${job}${tempCard}${fanCard}${nozCard}${amsCards}${extCard}${camCard}${sysCard}${fwCard}</div>`;
}

/** Every field, as a collapsible tree; with a search query, a flat list of matching paths. */
function renderRawTree() {
  const tree = $("#pv-tree");
  if (!tree || !printerView.data) return;
  const root = printerView.data.length === 1 ? printerView.data[0] : printerView.data;
  const q = printerView.query;
  const fmt = (v) => (typeof v === "string" ? `"${esc(v)}"` : esc(JSON.stringify(v)));
  if (q) {
    const out = [];
    const walk = (v, path) => {
      if (out.length > 400) return;
      if (v && typeof v === "object") Object.entries(v).forEach(([k, x]) => walk(x, path ? `${path}.${k}` : k));
      else if (path.toLowerCase().includes(q) || String(v).toLowerCase().includes(q)) out.push(`<div><span class="tk">${esc(path)}</span> = ${fmt(v)}</div>`);
    };
    walk(root, "");
    tree.innerHTML = out.join("") || `<div class="muted">Nothing matches</div>`;
    return;
  }
  const node = (k, v, path) => {
    if (v && typeof v === "object") {
      const entries = Object.entries(v);
      const open = printerView.open.has(path) ? " open" : "";
      const summary = `<span class="tk">${esc(k)}</span> <span class="muted">${Array.isArray(v) ? `[${entries.length}]` : `{${entries.length}}`}</span>`;
      return `<details data-path="${esc(path)}"${open}><summary>${summary}</summary>${entries.map(([ck, cv]) => node(ck, cv, `${path}.${ck}`)).join("")}</details>`;
    }
    return `<div><span class="tk">${esc(k)}</span>: ${fmt(v)}</div>`;
  };
  tree.innerHTML = node("report", root, "root");
}

// ---------------------------------------------------------------------------
// Sheet
// ---------------------------------------------------------------------------
function openSheet(title, html) {
  $("#sheet-title").textContent = title;
  $("#sheet-body").innerHTML = html;
  $("#sheet").hidden = false;
  $("#sheet-backdrop").hidden = false;
  $("#sheet").scrollTop = 0;
}

function closeSheet() {
  $("#sheet").hidden = true;
  $("#sheet-backdrop").hidden = true;
}

// ---------------------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------------------
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-act]");
  if (!t) return;
  const { act, id, serial, key } = t.dataset;
  if (act === "pick") openSlotPicker(serial, key);
  else if (act === "assign") assignSlot(serial, key, Number(id));
  else if (act === "spool") openSpool(Number(id));
  else if (act === "dump") openDump(id).catch((err) => toast(err.message, true));
  else if (act === "group") openGroup(id);
  else if (act === "sync") openSync(serial);
  else if (act === "hist-usage") openManualUsage(id).catch((err) => toast(err.message, true));
});

$(".tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-tab]");
  if (b) showTab(b.dataset.tab);
});
$("#sheet-close").onclick = closeSheet;
$("#sheet-backdrop").onclick = closeSheet;
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeSheet();
});
$("#spool-search").oninput = renderSpools;
$("#new-spool-btn").onclick = newSpool;
$("#dump-search").oninput = debounce(() => {
  state.dumpLimit = 100;
  loadDumps();
}, 250);
$("#dump-more").onclick = () => {
  state.dumpLimit += 100;
  loadDumps();
};
$("#material-chips").onchange = (e) => {
  if (e.target.id !== "material-select") return;
  state.material = e.target.value;
  state.dumpLimit = 100;
  loadDumps();
};
$("#upload").onchange = async (e) => {
  const files = [...e.target.files];
  if (!files.length) return;
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f));
  try {
    const res = await api("/api/dumps/upload", { method: "POST", body: fd });
    const ok = res.filter((r) => r.ok).length;
    const bad = res.filter((r) => !r.ok);
    toast(`${ok} dump(s) added` + (bad.length ? `, ${bad.length} rejected: ${bad[0].error}` : ""), bad.length > 0);
    loadDumps();
  } catch (err) {
    toast(err.message, true);
  }
  e.target.value = "";
};
$("#nfc-cancel").onclick = () => {
  if (nfc) nfc.cancel();
  closeOverlay();
};
$("#nfc-done").onclick = () => {
  if (nfc) nfc.cancel();
  closeOverlay();
  closeSheet();
};
if (nfc) {
  $("#scan-btn").hidden = false;
  $("#scan-btn").onclick = () => scanTag((uid) => showScanResult(uid).catch((e) => toast(e.message, true)));
  if (typeof nfc.changeServer === "function") {
    $("#server-btn").hidden = false;
    $("#server-btn").onclick = () => nfc.changeServer();
  }
}

(async function init() {
  try {
    state.info = await api("/api/info");
  } catch (e) {
    state.info = {};
  }
  $("#spoolman-link").href = spoolmanUrl();
  if (nfc && versionOlder(nfcInfo.version, MIN_APP_VERSION)) toast(`Android app ${nfcInfo.version} is outdated: get the new one on the Tags tab`, true);
  let tab = "ams";
  try {
    tab = localStorage.getItem("tab") || "ams";
  } catch (e) {}
  showTab(tab);
  setInterval(() => {
    if (state.tab === "ams" && document.visibilityState === "visible" && $("#sheet").hidden) loadStatus();
  }, 5000);
  setInterval(() => {
    if (state.tab === "printer" && document.visibilityState === "visible") loadPrinterView();
  }, 3000);
})();
