from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import load_config
from .dumps import DumpError, DumpLibrary, to_bin, to_mct
from .library import LibrarySync
from .spoolman import Spoolman, spool_summary
from .state import StateStore
from .tracker import Tracker
from .util import norm_uid, uid_variants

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
        "spoolman_ready": spoolman.ready,
        "spoolman_public_url": cfg.spoolman_public_url,
        "printers": [{"serial": p.serial, "name": p.name} for p in cfg.printers],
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


@app.get("/api/history")
def history():
    return store.history()


# Spools ----------------------------------------------------------------------
@app.get("/api/spools")
def spools():
    return [spool_summary(s) for s in spoolman.spools(force=True)]


class TagLinkBody(BaseModel):
    uid: str | None = None
    dump_id: str | None = None


@app.post("/api/spools/{spool_id}/tag")
def link_tag(spool_id: int, body: TagLinkBody):
    uid = norm_uid(body.uid)
    dump_name = None
    if body.dump_id:
        d = dumps.get(body.dump_id)
        if not d:
            raise HTTPException(404, "unknown dump")
        dump_name = f"{d.name} ({d.path})"
        uid = uid or d.uid
    spoolman.set_extra(spool_id, tag_uid=uid, tag_dump=dump_name)
    return spool_summary(spoolman.get_spool(spool_id))


# Tags & dumps ------------------------------------------------------------------
def _used_index() -> dict[str, list[int]]:
    """Tag UID -> ids of spools carrying it."""
    used: dict[str, list[int]] = {}
    for s in spoolman.spools() if spoolman.ready else []:
        for v in uid_variants(spool_summary(s)["tag_uid"]):
            used.setdefault(v, []).append(s["id"])
    return used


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
        "count": len(dumps.list()),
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


@app.get("/api/dumps/{dump_id}")
def get_dump(dump_id: str):
    d = _dump_or_404(dump_id)
    return {**d.detail(), "used_by": _used_index().get(d.uid, [])}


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


@app.get("/api/tags/{uid}")
def lookup_tag(uid: str):
    return {
        "uid": norm_uid(uid),
        "spools": [spool_summary(s) for s in spoolman.spools_by_uid(uid)] if spoolman.ready else [],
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
