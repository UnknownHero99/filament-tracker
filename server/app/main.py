from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import load_config
from .dumps import DumpError, DumpLibrary, pick_next, rotation_order, to_bin, to_mct, written_info
from .library import LibrarySync
from .spoolman import Spoolman, empty_spool_weight, extra_value, filament_summary, spool_summary
from .state import StateStore
from .tracker import Tracker
from .util import FuzzyQuery, norm_hex_color, norm_uid, uid_variants

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("filament-tracker")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
APK_NAME = "filament-tracker.apk"

cfg = load_config()
spoolman = Spoolman(cfg.spoolman_url)
store = StateStore(cfg.data_dir)
dumps = DumpLibrary(cfg.dumps_dir)
tracker = Tracker(cfg, spoolman, store, dumps)
library = LibrarySync(cfg.dump_library_url, cfg.dumps_dir, on_change=lambda: dumps.scan(force=True, wait=True))


def _connect_spoolman() -> None:
    delay = 2
    while True:
        try:
            spoolman.ensure_fields()
            log.info("Connected to Spoolman at %s", cfg.spoolman_url)
            # Re-run slot matching now that spools can be looked up.
            for c in tracker.clients.values():
                tracker._on_update(c)
            return
        except httpx.HTTPError as e:
            log.warning("Spoolman not reachable yet (%s), retrying in %ss", e, delay)
            time.sleep(delay)
            delay = min(delay * 2, 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not cfg.printers:
        log.warning("No printers configured - add them to config.yaml")
    tracker.start()
    threading.Thread(target=_connect_spoolman, daemon=True).start()
    # Index the dumps folder in the background (thousands of files with the library).
    threading.Thread(target=lambda: dumps.scan(force=True, wait=True), daemon=True).start()
    if library.enabled and cfg.dump_library_auto_download and not library.present:
        library.update()
    yield


app = FastAPI(title="Filament Tracker", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def no_cache_static(request, call_next):
    # The Android WebView caches aggressively; always revalidate the UI files.
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(httpx.HTTPError)
async def spoolman_error(_, exc: httpx.HTTPError):
    return JSONResponse({"detail": f"Spoolman request failed: {exc}"}, status_code=502)


# Status ----------------------------------------------------------------------
@app.get("/api/info")
def info():
    apk = os.path.join(cfg.dist_dir, APK_NAME)
    return {
        "version": os.environ.get("APP_VERSION", "dev")[:12],
        "spoolman_ready": spoolman.ready,
        "spoolman_public_url": cfg.spoolman_public_url,
        "printers": [{"serial": p.serial, "name": p.name} for p in tracker.printers.values()],
        "apk_available": os.path.isfile(apk),
    }


@app.get("/api/status")
def status():
    return {"printers": tracker.status(), "spoolman_ready": spoolman.ready}


class AssignBody(BaseModel):
    spool_id: int


@app.post("/api/slots/{serial}/{key}/assign")
def assign_slot(serial: str, key: str, body: AssignBody):
    if serial not in tracker.printers:
        raise HTTPException(404, "unknown printer")
    try:
        tracker.assign(serial, key, body.spool_id)
    except KeyError as e:
        raise HTTPException(409, str(e)) from None
    return {"ok": True}


@app.post("/api/slots/{serial}/{key}/unassign")
def unassign_slot(serial: str, key: str):
    if serial not in tracker.printers:
        raise HTTPException(404, "unknown printer")
    tracker.unassign(serial, key)
    return {"ok": True}


class WrittenImport(BaseModel):
    written: dict[str, dict]


@app.get("/api/written")
def written_records():
    """Tags written by this instance (UID -> dump, time). Use with POST to move to another server."""
    return {"written": store.written()}


@app.post("/api/written/import")
def import_written(body: WrittenImport):
    records = {norm_uid(k): v for k, v in body.written.items() if norm_uid(k)}
    return {"imported": store.import_written(records)}


@app.get("/api/history")
def history():
    return [{**h, "id": h.get("id") or f"t{h.get('time')}"} for h in store.history()]


class UsageItem(BaseModel):
    spool_id: int
    grams: float
    slot: str | None = None
    label: str | None = None


class ManualUsageBody(BaseModel):
    items: list[UsageItem]


@app.post("/api/history/{entry_id}/usage")
def add_manual_usage(entry_id: str, body: ManualUsageBody):
    """Books usage by hand for a print the tracker couldn't measure (or measured wrong)."""
    items = [i for i in body.items if i.grams > 0]
    if not items:
        raise HTTPException(400, "Enter the grams used")
    if not any(h.get("id") == entry_id or f"t{h.get('time')}" == entry_id for h in store.history()):
        raise HTTPException(404, "unknown print")
    booked = []
    for i in items:
        try:
            spoolman.use(i.spool_id, i.grams)
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Spoolman refused usage for spool #{i.spool_id}: {e}")
        booked.append({"slot": i.slot or "", "label": i.label or "Manual", "spool_id": i.spool_id,
                       "grams": round(i.grams, 2), "manual": True})
    entry = store.update_history(entry_id, lambda h: h["items"].extend(booked))
    log.info("Manual usage for %s: %s", entry_id, booked)
    return {**entry, "id": entry.get("id") or entry_id}


# Spools ----------------------------------------------------------------------
@app.get("/api/spools")
def spools():
    return [spool_summary(s) for s in spoolman.spools(force=True)]


class TagLinkBody(BaseModel):
    uid: str | None = None
    dump_id: str | None = None


@app.post("/api/spools/{spool_id}/tag")
def link_tag(spool_id: int, body: TagLinkBody):
    if body.uid is None and body.dump_id is None:  # unlink everything
        spoolman.set_extra(spool_id, tag_uid=None, tag_dump=None, tray_uuid=None)
        return spool_summary(spoolman.get_spool(spool_id))
    uid = norm_uid(body.uid)
    known = dumps.get(body.dump_id) if body.dump_id else (dumps.by_uid(uid) or [None])[0]
    if body.dump_id and not known:
        raise HTTPException(404, "unknown dump")
    values: dict = {"tag_uid": uid or (known.uid if known else None)}
    if known:
        values["tray_uuid"] = known.tray_uuid
        if body.dump_id:
            values["tag_dump"] = f"{known.name} ({known.path})"
    spoolman.set_extra(spool_id, **values)
    return spool_summary(spoolman.get_spool(spool_id))


class RemainingBody(BaseModel):
    grams: float | None = None  # filament left
    gross: float | None = None  # spool + filament on a scale
    empty_weight: float | None = None  # empty spool weight; saved on the spool when given
    percent: float | None = None  # rough estimate, of the initial weight


@app.post("/api/spools/{spool_id}/remaining")
def set_remaining(spool_id: int, body: RemainingBody):
    spool = spoolman.get_spool(spool_id)
    update: dict = {}
    if body.gross is not None:
        empty = body.empty_weight if body.empty_weight is not None else empty_spool_weight(spool)
        if empty is None:
            raise HTTPException(400, "Enter the weight of the empty spool")
        if body.empty_weight is not None and body.empty_weight != spool.get("spool_weight"):
            update["spool_weight"] = body.empty_weight
        grams = body.gross - empty
    elif body.percent is not None:
        initial = spool.get("initial_weight") or (spool.get("filament") or {}).get("weight")
        if not initial:
            raise HTTPException(400, "This spool has no initial weight; enter grams instead")
        grams = initial * body.percent / 100
    elif body.grams is not None:
        grams = body.grams
    else:
        raise HTTPException(400, "Nothing to set")
    initial = spool.get("initial_weight")
    if initial and grams > initial:
        if body.gross is None:
            grams = initial
        else:  # the scale says there's more than we thought: raise the initial weight too
            update["initial_weight"] = round(grams, 1)
    update["remaining_weight"] = round(max(grams, 0), 1)
    spoolman.patch_spool(spool_id, update)
    log.info("Spool %s: remaining set to %.0f g", spool_id, update["remaining_weight"])
    return spool_summary(spoolman.get_spool(spool_id))


@app.get("/api/filaments")
def filaments():
    return [filament_summary(f) for f in spoolman.filaments()]


def _catalog_items() -> list[dict]:
    """Your Spoolman filaments, then SpoolmanDB ones (1.75 mm) that aren't in Spoolman yet."""
    own = [filament_summary(f) for f in spoolman.filaments()]
    items = [{**f, "key": f"f:{f['id']}", "source": "spoolman", "filament_id": f["id"]} for f in own]
    have = {f["external_id"] for f in own if f.get("external_id")}
    try:
        external = spoolman.external_filaments()
    except httpx.HTTPError as e:
        log.warning("SpoolmanDB not available: %s", e)
        external = []
    for x in external:
        if x["id"] in have or abs((x.get("diameter") or 1.75) - 1.75) > 0.1:
            continue
        color = x.get("color_hex") or ((x.get("color_hexes") or [None])[0])
        items.append({
            "key": f"x:{x['id']}", "source": "db", "external_id": x["id"], "vendor": x["manufacturer"],
            "name": x["name"], "material": x["material"], "finish": x.get("finish"),
            "color_hex": norm_hex_color(color), "weight": x.get("weight"), "spool_weight": x.get("spool_weight"),
        })
    return items


@app.get("/api/catalog")
def catalog(q: str = "", vendor: str = "", limit: int = 150):
    """Search filaments to make a spool from: yours first, then SpoolmanDB."""
    items = _catalog_items()
    vendors: dict[str, dict] = {}
    for it in items:
        name = it["vendor"] or "No vendor"
        v = vendors.setdefault(name.lower(), {"name": name, "own": 0, "db": 0})
        v["own" if it["source"] == "spoolman" else "db"] += 1
    fq = FuzzyQuery(q)
    vl = vendor.lower()
    scored = []
    for it in items:
        if vl and (it["vendor"] or "No vendor").lower() != vl:
            continue
        score = fq.score(" ".join(str(it.get(k) or "") for k in ("vendor", "name", "material", "finish"))) if fq else 0
        if score is not None:
            scored.append((score, it))
    # Best matches first (typos rank below exact words), then your own filaments before SpoolmanDB.
    scored.sort(key=lambda x: (-x[0], x[1]["source"] != "spoolman", (x[1]["vendor"] or "").lower(),
                               (x[1]["name"] or "").lower(), x[1].get("weight") or 0))
    res = [it for _, it in scored]
    return {
        "total": len(res),
        "items": res[: max(0, min(limit, 500))],
        "vendors": sorted(vendors.values(), key=lambda v: v["name"].lower()),
    }


@app.get("/api/tag-suggestions")
def tag_suggestions(material: str = "", name: str = "", color: str | None = None, limit: int = 4):
    """Bambu tag variants that best match a filament described by material, name and color."""
    used, written = _used_index(), _written_index()
    groups = dumps.suggest_groups(material, name, color, used, written, max(1, min(limit, 20)))
    return {"groups": [g.summary(used, written) for g in groups]}


@app.get("/api/filaments/{filament_id}/tags")
def suggest_tags(filament_id: int, limit: int = 5):
    """Bambu tag variants that best match a Spoolman filament (for writing its tags)."""
    f = filament_summary(spoolman._req("GET", f"/filament/{filament_id}"))
    used, written = _used_index(), _written_index()
    groups = dumps.suggest_groups(f["material"], f["name"], f["color_hex"], used, written, max(1, min(limit, 20)))
    return {"filament": f, "groups": [g.summary(used, written) for g in groups]}


class NewSpoolBody(BaseModel):
    group_id: str | None = None  # tag library variant the tags will be written from (optional)
    filament_id: int | None = None  # existing Spoolman filament; default: the Bambu filament of the variant
    external_id: str | None = None  # or a SpoolmanDB filament, added to Spoolman first
    initial_weight: float | None = None  # filament on a full spool (g)
    percent: float | None = None  # how full it is now; default 100
    remaining_weight: float | None = None  # or grams left
    spool_weight: float | None = None  # empty spool (g)
    location: str | None = None


@app.post("/api/spools/new")
def new_spool(body: NewSpoolBody):
    """Adds a spool to Spoolman (a Spoolman filament and/or a tag-library variant); the UI then writes its tags."""
    if body.external_id and not body.filament_id:
        try:
            body.filament_id = spoolman.import_external(body.external_id)
        except KeyError:
            raise HTTPException(404, "Filament not found in SpoolmanDB")
    if not body.group_id and not body.filament_id:
        raise HTTPException(400, "Pick a filament or a tag")
    g = _group_or_404(body.group_id) if body.group_id else None
    if g and not g.writable:
        raise HTTPException(400, "None of this filament's dumps can be written")
    info = g.writable[0].info if g else {}
    initial = body.initial_weight or info.get("spool_weight_g") or 1000
    if body.filament_id:
        filament_id = body.filament_id
    else:
        filament_id = spoolman.find_or_create_bambu_filament(
            material=g.material or info["filament_type"],
            name=f"{g.type_name} {g.color_name}" if g.color_name else g.type_name,
            color_hex=g.color_hex,
            info_idx=g.material_id or None,
            weight=initial,
        )
    if body.remaining_weight is not None:
        remaining = body.remaining_weight
    else:
        remaining = initial * (body.percent if body.percent is not None else 100) / 100
    spool = spoolman.create_spool(
        filament_id,
        initial_weight=initial,
        remaining_weight=round(min(max(remaining, 0), initial), 1),
        spool_weight=body.spool_weight or None,
        location=body.location or None,
        comment="Added in Filament Tracker",
    )
    log.info("New spool #%s (%s)", spool["id"], g.label if g else f"filament {filament_id}")
    return {"spool": spool_summary(spoolman.get_spool(spool["id"])), "group_id": g.id if g else None}


@app.get("/api/printers/{serial}/report")
def printer_report(serial: str):
    """Everything the printer reports over MQTT (merged), plus its firmware versions."""
    p = tracker.printers.get(serial)
    c = tracker.clients.get(serial)
    if not p or not c:
        raise HTTPException(404, "unknown printer")
    return {
        "serial": serial,
        "name": p.name,
        "connected": c.connected,
        "error": c.last_error,
        "last_update": c.last_update,
        "report": c.snapshot(),
        "versions": list(getattr(c, "versions", []) or []),
    }


class SyncBody(BaseModel):
    keys: list[str] | None = None  # slot keys; default: every slot with a reading


@app.post("/api/printers/{serial}/sync")
def sync_from_ams(serial: str, body: SyncBody):
    """Sets the remaining weight of loaded spools from the AMS's remaining % estimate."""
    spoolman.invalidate()
    printer = next((p for p in tracker.status() if p["serial"] == serial), None)
    if not printer:
        raise HTTPException(404, "unknown printer")
    changed = []
    for slot in printer["slots"]:
        sp = slot.get("spool")
        if not sp or slot.get("remain") is None or (body.keys is not None and slot["key"] not in body.keys):
            continue
        initial = sp.get("initial_weight") or slot.get("tray_weight")
        if not initial:
            continue
        grams = round(initial * slot["remain"] / 100, 1)
        update = {"remaining_weight": grams}
        if not sp.get("initial_weight"):
            update["initial_weight"] = initial
        spoolman.patch_spool(sp["id"], update)
        changed.append({"key": slot["key"], "label": slot["label"], "spool_id": sp["id"],
                        "before": sp.get("remaining_weight"), "after": grams})
    log.info("AMS sync on %s: %s", serial, changed)
    return {"changed": changed}


# Tags & dumps ------------------------------------------------------------------
def _used_index() -> dict[str, list[int]]:
    """Tag UID / tray UUID -> ids of spools carrying it."""
    used: dict[str, list[int]] = {}
    for s in spoolman.spools() if spoolman.ready else []:
        summary = spool_summary(s)
        keys = set(uid_variants(summary["tag_uid"]))
        if norm_uid(summary["tray_uuid"]):
            keys.add(norm_uid(summary["tray_uuid"]))
        for k in keys:
            used.setdefault(k, []).append(s["id"])
    return used


def _written_index() -> dict[str, dict]:
    """Written tags by UID and by tray UUID (so the partner tag of a written dump counts as taken)."""
    out: dict[str, dict] = {}
    for uid, info in store.written().items():
        out[uid] = info
        if info.get("tray_uuid"):
            prev = out.get(info["tray_uuid"])
            if not prev or prev.get("time", 0) < info.get("time", 0):
                out[info["tray_uuid"]] = info
    return out


@app.get("/api/dumps")
def list_dumps(
    q: str = "",
    material: str = "",
    color: str | None = None,
    prefer_material: str | None = None,
    writable: bool = False,
    offset: int = 0,
    limit: int = 100,
):
    used = _used_index()
    total, page = dumps.query(
        q=q, material=material, color=color, prefer_material=prefer_material, used=used,
        writable_only=writable, offset=max(0, offset), limit=max(1, min(limit, 500)),
    )
    errors = dumps.errors
    return {
        "total": total,
        "count": dumps.dump_count(),
        "dumps": [{**d.summary(), "used_by": used.get(d.uid, [])} for d in page],
        "materials": dumps.materials(),
        "scanning": dumps.scanning,
        "error_count": len(errors),
        "errors": dict(list(errors.items())[:50]),
    }


def _dump_or_404(dump_id: str):
    d = dumps.get(dump_id)
    if not d:
        raise HTTPException(404, "unknown dump")
    return d


def _dump_detail(d, used: dict, written: dict) -> dict:
    g = dumps.group_of(d)
    partner = dumps.partner(d)
    return {
        **d.detail(),
        "used_by": used.get(d.uid, []) or (used.get(d.tray_uuid, []) if d.tray_uuid else []),
        "written": written_info(d, written),
        "group": g.summary(used, written) if g else None,
        "partner_id": partner.id if partner else None,
    }


@app.get("/api/dumps/{dump_id}")
def get_dump(dump_id: str):
    return _dump_detail(_dump_or_404(dump_id), _used_index(), _written_index())


class WrittenBody(BaseModel):
    spool_id: int | None = None


@app.post("/api/dumps/{dump_id}/written")
def dump_written(dump_id: str, body: WrittenBody):
    """Called by the app after a tag was written: remembers it for rotation and links the spool."""
    d = _dump_or_404(dump_id)
    store.mark_written(d.uid, d.id, body.spool_id, d.tray_uuid)
    if body.spool_id:
        spool = spoolman.get_spool(body.spool_id)
        link = {"tray_uuid": d.tray_uuid, "tag_dump": f"{d.name}{' · ' + d.color_name if d.color_name else ''} ({d.path})"}
        # Keep the first tag's UID when the second side is written; the tray UUID covers both.
        if not extra_value(spool, "tag_uid") or norm_uid(extra_value(spool, "tray_uuid")) != d.tray_uuid:
            link["tag_uid"] = d.uid
        spoolman.set_extra(body.spool_id, **link)
    return {"ok": True}


# Filament variants (dumps grouped by material + type + color) -----------------
def _group_or_404(group_id: str):
    g = dumps.group(group_id)
    if not g:
        raise HTTPException(404, "unknown group")
    return g


@app.get("/api/groups")
def list_groups(
    q: str = "",
    material: str = "",
    color: str | None = None,
    prefer_material: str | None = None,
    prefer_name: str | None = None,
    offset: int = 0,
    limit: int = 100,
):
    used, written = _used_index(), _written_index()
    total, page = dumps.query_groups(
        q=q, material=material, color=color, prefer_material=prefer_material, used=used, written=written,
        offset=max(0, offset), limit=max(1, min(limit, 500)), prefer_name=prefer_name,
    )
    errors = dumps.errors
    return {
        "total": total,
        "count": dumps.group_count(),
        "dump_count": dumps.dump_count(),
        "groups": [g.summary(used, written) for g in page],
        "materials": dumps.materials(),
        "scanning": dumps.scanning,
        "error_count": len(errors),
        "errors": dict(list(errors.items())[:50]),
    }


@app.get("/api/groups/{group_id}")
def get_group(group_id: str, limit: int = 60):
    """A filament variant with its dumps in rotation order (the next one to be written first)."""
    g = _group_or_404(group_id)
    used, written = _used_index(), _written_index()
    order = rotation_order(g, used, written)
    taken_or_broken = [d for d in g.dumps if d.problems]
    listed = order + taken_or_broken
    return {
        **g.summary(used, written),
        "next": order[0].id if order else None,
        "items_total": len(listed),
        "items": [
            {
                "id": d.id, "uid": d.uid, "name": d.name, "color_name": d.color_name, "color_hex": d.info["color_hex"],
                "material_id": d.info["material_id"], "weight_g": d.info["spool_weight_g"], "path": d.path,
                "writable": not d.problems, "partner": g.has_partner(d), "written": written_info(d, written),
                "used_by": used.get(d.uid, []) or (used.get(d.tray_uuid, []) if d.tray_uuid else []),
            }
            for d in listed[: max(1, min(limit, 2000))]
        ],
    }


@app.get("/api/groups/{group_id}/next")
def next_in_group(group_id: str, skip: str = ""):
    """The dump to write next for this variant (rotation). `skip` = comma-separated UIDs to pass over."""
    g = _group_or_404(group_id)
    used, written = _used_index(), _written_index()
    d = pick_next(g, used, written, {u for u in skip.split(",") if u})
    if not d:
        raise HTTPException(404, "No writable dump left in this group")
    return _dump_detail(d, used, written)


@app.get("/api/library")
def library_status():
    return {**library.status(), "scanning": dumps.scanning}


@app.post("/api/library/update")
def library_update():
    if not library.enabled:
        raise HTTPException(400, "dump_library_url is not set in config.yaml")
    started = library.update()
    return {"started": started, **library.status()}


@app.get("/api/dumps/{dump_id}/download.{fmt}")
def download_dump(dump_id: str, fmt: str):
    d = _dump_or_404(dump_id)
    base = f"{d.name.replace(' ', '_')}-{d.uid}"
    if fmt == "mct":
        return Response(to_mct(d.blocks), media_type="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="{base}.mct"'})
    if fmt == "bin":
        return Response(to_bin(d.blocks), media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{base}.bin"'})
    raise HTTPException(404, "format must be mct or bin")


@app.post("/api/dumps/upload")
async def upload_dumps(files: list[UploadFile] = File(...)):
    results = []
    for f in files:
        content = await f.read()
        try:
            entry = dumps.save_upload(f.filename or "dump.bin", content)
            results.append({"file": f.filename, "ok": True, "dump": entry.summary()})
        except DumpError as e:
            results.append({"file": f.filename, "ok": False, "error": str(e)})
    return results


def _spools_for_uid(uid: str) -> list[dict]:
    found = {s["id"]: s for s in spoolman.spools_by_uid(uid)}
    # A scanned tag only gives its UID; if it's a known dump, its tray UUID finds the spool too.
    for d in dumps.by_uid(uid):
        for s in spoolman.spools_by_tray_uuid(d.tray_uuid):
            found.setdefault(s["id"], s)
    return list(found.values())


@app.get("/api/tags/{uid}/keys")
def tag_keys(uid: str):
    """Sector keys of a tag this app wrote earlier, so the Android app can unlock and reuse it.

    Only UIDs recorded as written by this app are served: unlocking a genuine Bambu tag by accident
    would damage it (its block 0 can't be rewritten).
    """
    u = norm_uid(uid)
    written = store.written()
    if not u or u not in written:
        raise HTTPException(404, "This tag wasn't written by Filament Tracker, so its keys are unknown")
    entry = dumps.get(written[u].get("dump_id") or "") or next((d for d in dumps.by_uid(u) if d.uid == u), None)
    if not entry:
        raise HTTPException(404, "The dump that was written to this tag is no longer in the library")
    keys = []
    for sector in range(16):
        t = entry.blocks[sector * 4 + 3]
        keys.append({"a": t[0:6].hex().upper(), "b": t[10:16].hex().upper()})
    return {"uid": u, "dump_id": entry.id, "keys": keys}


@app.get("/api/tags/{uid}")
def lookup_tag(uid: str):
    return {
        "uid": norm_uid(uid),
        "spools": [spool_summary(s) for s in _spools_for_uid(uid)] if spoolman.ready else [],
        "dumps": [d.summary() for d in dumps.by_uid(uid)],
    }


# App download + static UI ----------------------------------------------------
@app.get("/app.apk")
def apk():
    path = os.path.join(cfg.dist_dir, APK_NAME)
    if not os.path.isfile(path):
        raise HTTPException(404, "APK not built yet - see README")
    return FileResponse(path, media_type="application/vnd.android.package-archive", filename=APK_NAME)


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
