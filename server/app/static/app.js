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
    <div class="printer-head"><div><h2>${esc(p.name)}</h2><div class="muted small mono">${esc(p.serial)}</div></div>${statePill}</div>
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
     <div class="row" style="margin-top:16px">
       <button class="btn" id="spool-write">Write a tag for this spool</button>
       ${scanBtn}
       <a class="btn secondary" href="${esc(spoolmanUrl(`/spool/show/${s.id}`))}" target="_blank" rel="noopener">Edit in Spoolman ↗</a>
       ${s.tag_uid ? `<button class="btn ghost" id="spool-untag">Unlink tag</button>` : ""}
     </div>`
  );
  $("#spool-write").onclick = () => chooseDumpForSpool(s);
  if ($("#spool-scan")) $("#spool-scan").onclick = () => scanTag((uid) => linkTag(s.id, { uid }));
  if ($("#spool-untag")) $("#spool-untag").onclick = () => linkTag(s.id, { uid: null, dump_id: null });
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

async function chooseDumpForSpool(spool) {
  openSheet(
    "Pick a dump to write",
    `<p class="muted small" style="margin-top:0">The AMS shows the material/color stored in the dump, so pick one that
       matches <strong>${esc(spool.name || spool.material)}</strong>. Unused dumps are listed first, so every spool keeps
       its own UID.</p>
     <input type="search" id="dp-search" placeholder="Search dumps…" style="margin-bottom:12px">
     <div id="dp-list" class="list"></div>`
  );
  let seq = 0;
  const render = async () => {
    const mine = ++seq;
    const params = new URLSearchParams({ q: $("#dp-search").value.trim(), writable: "true", limit: "60" });
    if (spool.material) params.set("prefer_material", spool.material);
    if (spool.color_hex) params.set("color", spool.color_hex);
    let res;
    try {
      res = await api(`/api/dumps?${params}`);
    } catch (e) {
      return toast(e.message, true);
    }
    if (mine !== seq || !$("#dp-list")) return;
    $("#dp-list").innerHTML =
      res.dumps.map((d) => dumpRow(d, `data-pick="${esc(d.id)}"`)).join("") ||
      `<div class="empty-state">No writable dumps. Download the library or upload dumps on the Tags tab.</div>`;
  };
  $("#dp-search").oninput = debounce(render, 250);
  $("#dp-list").onclick = (e) => {
    const b = e.target.closest("[data-pick]");
    if (b) openWrite(b.dataset.pick, spool.id);
  };
  render();
}

// ---------------------------------------------------------------------------
// Dumps / tags
// ---------------------------------------------------------------------------
let dumpSeq = 0;
async function loadDumps() {
  const mine = ++dumpSeq;
  const params = new URLSearchParams({ q: $("#dump-search").value.trim(), material: state.material, limit: String(state.dumpLimit) });
  try {
    const res = await api(`/api/dumps?${params}`);
    if (mine !== dumpSeq) return; // a newer search is on its way
    state.dumpRes = res;
    renderDumps();
  } catch (e) {
    $("#dump-list").innerHTML = `<div class="notice danger">${esc(e.message)}</div>`;
  }
  loadLibrary();
}

function dumpSource(d) {
  if (d.path.startsWith("bambu-library/")) return "Bambu library";
  if (d.path.startsWith("uploads/")) return "uploaded";
  return d.path;
}

function dumpRow(d, attrs = "") {
  const badges = [];
  if (!d.writable) badges.push(`<span class="pill danger">can't write</span>`);
  else if (d.used_by.length) badges.push(`<span class="pill warn" title="Spools: ${d.used_by.join(", ")}">used ×${d.used_by.length}</span>`);
  const title = d.color_name ? `${d.name} · ${d.color_name}` : d.name;
  return `<button class="item" ${attrs}>${swatch(d.color_hex)}
    <div class="grow"><div class="title">${esc(title)}</div>
    <div class="sub">${esc([d.material_id, d.weight_g ? d.weight_g + " g" : "", dumpSource(d)].filter(Boolean).join(" · "))}</div></div>
    <div class="side"><span class="mono small">${esc(d.uid)}</span>${badges.join("")}</div></button>`;
}

function renderBanner() {
  const banner = $("#app-banner");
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
    ? filtered ? `${res.total.toLocaleString()} of ${res.count.toLocaleString()} dumps` : `${res.count.toLocaleString()} dumps`
    : "";
  $("#dump-list").innerHTML = res.dumps.length
    ? res.dumps.map((d) => dumpRow(d, `data-act="dump" data-id="${esc(d.id)}"`)).join("")
    : res.scanning && !res.count
      ? `<div class="card empty-state"><h3>Indexing dumps…</h3>This takes a few seconds the first time.</div>`
      : `<div class="card empty-state"><h3>${res.count ? "No match" : "No dumps yet"}</h3>
       ${res.count ? "" : `Download the Bambu library above, upload .bin / .json / .nfc dumps, or copy them into the <span class="mono">dumps/</span> folder on the server.`}</div>`;
  const more = $("#dump-more");
  more.hidden = res.dumps.length >= res.total;
  more.textContent = `Show more (${(res.total - res.dumps.length).toLocaleString()} left)`;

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
  openSheet(
    d.name,
    `<div class="stack">
      <div class="row">${swatch(d.color_hex, "lg")}<div class="grow"><strong>${esc(d.name)}</strong>
        <div class="muted small">${esc(i.filament_type)} · ${esc(i.material_id)} · ${esc(i.variant_id)}</div></div></div>
      ${problems}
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
  $("#dump-write").onclick = () => openWrite(d.id, null);
}

async function openWrite(dumpId, spoolId) {
  await ensureSpools();
  const d = await api(`/api/dumps/${encodeURIComponent(dumpId)}`);
  const usedBy = (d.used_by || []).filter((u) => u !== spoolId);
  let chosen = spoolId;

  const render = () => {
    const sp = state.spools.find((s) => s.id === chosen);
    openSheet(
      "Write tag",
      `<div class="stack">
        <div class="row">${swatch(d.color_hex, "lg")}<div class="grow"><strong>${esc(d.name)}</strong>
          <div class="muted small mono">UID ${esc(d.uid)}</div></div></div>
        <div>
          <div class="section-label">Link to spool</div>
          ${sp ? spoolRow(sp, 'id="w-spool"') : `<button class="item" id="w-spool"><span class="swatch"></span><div class="grow"><div class="title">No spool</div><div class="sub">Tap to choose (optional)</div></div></button>`}
        </div>
        ${usedBy.length ? `<div class="notice warn">This dump is already on spool(s) ${usedBy.map((u) => "#" + u).join(", ")}. Both tags will have the same UID, so the AMS can't tell them apart. You'll be asked to confirm which spool is loaded.</div>` : ""}
        <div class="notice info">Use a blank <strong>Gen2 / CUID</strong> magic tag. Gen1a tags can't be written from a phone.</div>
        <div class="notice warn">Writing is <strong>permanent</strong>: Bambu's access bits make every sector read-only,
          so a tag can't be rewritten with a different dump afterwards. If the tag isn't a magic tag, the app stops
          before anything is written.</div>
        ${canWrite() ? `<button class="btn" id="w-go">Write tag</button>` : `<div class="notice danger">${nfc ? "This phone can't write MIFARE Classic tags." : "Open this page in the Android app to write tags."}</div>`}
      </div>`
    );
    $("#w-spool").onclick = () =>
      spoolPicker("Link to spool", state.spools, (id) => {
        chosen = id;
        render();
      });
    if ($("#w-go")) $("#w-go").onclick = () => startWrite(d, chosen);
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

function overlay({ title, text = "", progress = null, mode = "" }) {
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

function startWrite(dump, spoolId) {
  const job = { name: dump.name, uid: dump.uid, blocks: dump.blocks };
  overlay({ title: "Hold the tag to the phone", text: "Hold a blank Gen2/CUID tag against the back of the phone and keep it still.", progress: 0 });
  nfcHandler = async (ev) => {
    if (ev.type === "progress") {
      overlay({ title: "Writing…", text: ev.message || "Don't move the tag", progress: Math.round((ev.step / ev.total) * 100) });
    } else if (ev.type === "written") {
      if (spoolId) {
        try {
          await api(`/api/spools/${spoolId}/tag`, { json: { dump_id: dump.id } });
          state.spools = [];
        } catch (e) {
          toast("Written, but linking to the spool failed: " + e.message, true);
        }
      }
      loadDumps();
      overlay({ title: "Written ✓, now verify", text: "Take the tag away, then hold it to the phone again to check it.", progress: 100 });
      nfc.verifyTag(JSON.stringify(job));
    } else if (ev.type === "verified") {
      overlay(
        ev.ok
          ? { title: "Tag verified ✓", text: spoolId ? `Linked to spool #${spoolId}. Put it on the spool and load it into the AMS.` : "The tag matches the dump.", mode: "done" }
          : { title: "Verification failed", text: ev.message || "The tag doesn't match the dump. Try writing again.", mode: "failed" }
      );
    } else if (ev.type === "error") {
      overlay({ title: "Couldn't write the tag", text: ev.message, mode: "failed" });
    } else if (ev.type === "cancelled") {
      closeOverlay();
    }
  };
  nfc.writeTag(JSON.stringify(job));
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
async function loadHistory() {
  try {
    const hist = await api("/api/history");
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
        <strong>${i.grams} g</strong>${i.error ? `<span class="pill danger" title="${esc(i.error)}">not booked</span>` : ""}</li>`;
    })
    .join("");
  const un = (h.unattributed || []).map((u) => `<li class="muted">${esc(u.type)} #${esc(u.color)}: ${u.grams} g not matched to a slot</li>`).join("");
  return `<div class="card">
    <div class="row"><strong class="grow">${esc(h.job || "Print")}</strong>
      <span class="pill ${cls}">${esc(h.status.toLowerCase())}${h.status !== "FINISH" && h.percent != null ? ` @ ${h.percent}%` : ""}</span></div>
    <div class="muted small">${esc(h.printer)} · ${timeAgo(h.time)} · ${Math.round(total)} g · from ${h.source === "3mf" ? "sliced file" : "AMS remaining %"}</div>
    <ul class="hist-items">${items || '<li class="muted">No usage detected</li>'}${un}</ul></div>`;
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
  let tab = "ams";
  try {
    tab = localStorage.getItem("tab") || "ams";
  } catch (e) {}
  showTab(tab);
  setInterval(() => {
    if (state.tab === "ams" && document.visibilityState === "visible" && $("#sheet").hidden) loadStatus();
  }, 5000);
})();
