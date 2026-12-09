"""Keeps Spoolman in sync with what is loaded in the AMS and books filament usage."""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
import uuid

import httpx

from .bambu import job_mapping, PrinterClient, active_slot, extract_slots, label_for_key, slot_signature
from .config import Config, PrinterConfig
from .dumps import DumpLibrary
from .ftps import fetch_3mf
from .spoolman import Spoolman, extra_value, spool_summary
from .state import StateStore
from .threemf import filaments_from_3mf, plate_from_gcode_file
from .usage import compute_usage
from .util import color_distance

log = logging.getLogger(__name__)

RUNNING_STATES = {"RUNNING", "PAUSE", "PREPARE", "SLICING"}
ENDED_STATES = {"FINISH", "FAILED", "IDLE"}


class Tracker:
    def __init__(self, cfg: Config, spoolman: Spoolman, store: StateStore, dumps: DumpLibrary):
        self.cfg = cfg
        self.sm = spoolman
        self.store = store
        self.dumps = dumps
        self.printers = {p.serial: p for p in cfg.printers}
        self.clients: dict[str, PrinterClient] = {}
        self.lock = threading.RLock()
        self._queue: queue.Queue[str] = queue.Queue()
        self._pending: set[str] = set()
        self._plock = threading.Lock()
        self._locations_checked: set[str] = set()
        for pc in cfg.printers:
            store.remember_printer_name(pc.serial, pc.name)

    # Lifecycle --------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._worker, daemon=True, name="tracker").start()
        for p in self.cfg.printers:
            c = PrinterClient(p, self._on_update)
            self.clients[p.serial] = c
            c.start()

    def _on_update(self, client: PrinterClient) -> None:
        # Coalesce bursts of reports: only the newest state per printer gets processed.
        with self._plock:
            if client.serial in self._pending:
                return
            self._pending.add(client.serial)
        self._queue.put(client.serial)

    def _worker(self) -> None:
        while True:
            serial = self._queue.get()
            with self._plock:
                self._pending.discard(serial)
            client = self.clients.get(serial)
            if not client:
                continue
            try:
                self.process(client.cfg, client.snapshot())
            except httpx.HTTPError as e:
                log.warning("Spoolman request failed: %s", e)
            except Exception:
                log.exception("processing report failed")

    # Locations --------------------------------------------------------------
    def slot_location(self, p: PrinterConfig, label: str) -> str:
        return f"{p.name} {label}"

    def is_slot_location(self, loc: str | None) -> bool:
        """A location this tracker set for a loaded spool ("X2D A1"), also under a printer's earlier names."""
        if not loc:
            return False
        names = {p.name for p in self.cfg.printers}
        for serial in self.printers:
            names.update(self.store.printer_names(serial))
        for name in names:
            if loc.startswith(name + " "):
                rest = loc[len(name) + 1 :]
                if rest == "External" or rest.startswith("HT") or (len(rest) == 2 and rest[0] in "ABCD" and rest[1] in "1234"):
                    return True
        return False

    def _load(self, p: PrinterConfig, label: str, spool_id: int) -> None:
        spool = self.sm.get_spool(spool_id)
        cur = spool.get("location")
        target = self.slot_location(p, label)
        if cur == target:
            return
        body: dict = {"location": target}
        if cur and not self.is_slot_location(cur):
            extra = dict(spool.get("extra") or {})
            extra["home_location"] = json.dumps(cur)
            body["extra"] = extra
        self.sm.patch_spool(spool_id, body)

    def _unload(self, p: PrinterConfig, label: str, spool_id: int) -> None:
        try:
            spool = self.sm.get_spool(spool_id)
        except httpx.HTTPStatusError:
            return  # deleted in Spoolman
        loc = spool.get("location") or ""
        # Also under an earlier name of this printer ("P1S A2" after renaming it to X2D).
        if loc == self.slot_location(p, label) or (loc.endswith(" " + label) and self.is_slot_location(loc)):
            self.sm.patch_spool(spool_id, {"location": extra_value(spool, "home_location") or None})

    # Slot syncing -----------------------------------------------------------
    def _loaded_spools(self, exclude: tuple[str, str] | None = None) -> set[int]:
        out = set()
        for serial, slots in self.store.data["slots"].items():
            for key, e in slots.items():
                if e.get("spool_id") and (serial, key) != exclude:
                    out.add(e["spool_id"])
        return out

    def _candidates(self, slot: dict, exclude: set[int]) -> list[int]:
        mat = (slot.get("tray_type") or "").upper()
        spools = [s for s in self.sm.spools() if s["id"] not in exclude]
        same = [s for s in spools if ((s.get("filament") or {}).get("material") or "").upper() == mat]
        same.sort(key=lambda s: color_distance((s.get("filament") or {}).get("color_hex"), slot.get("color")))
        return [s["id"] for s in same[:20]]

    def _resolve(self, p: PrinterConfig, slot: dict, sig: str) -> dict:
        entry = {"sig": sig, "spool_id": None, "status": "pending", "candidates": [], "reason": ""}
        elsewhere = self._loaded_spools(exclude=(p.serial, slot["key"]))
        uid, tu = slot.get("tag_uid"), slot.get("tray_uuid")
        if uid or tu:
            # Both tags of a spool share the tray UUID, so it recognises the spool whichever side faces
            # the AMS reader. The UID is the fallback (tags linked before the tray UUID was known).
            matches = self.sm.spools_by_tray_uuid(tu) if tu else []
            if not matches and uid:
                matches = self.sm.spools_by_uid(uid)
            if len(matches) == 1:
                entry.update(spool_id=matches[0]["id"], status="auto")
            elif len(matches) > 1:
                ids = [s["id"] for s in matches]
                free = [i for i in ids if i not in elsewhere]
                entry["candidates"] = ids
                if len(free) == 1:
                    entry.update(spool_id=free[0], status="guessed",
                                 reason=f"{len(ids)} spools share this tag - picked the only one not loaded elsewhere")
                else:
                    entry["reason"] = f"{len(ids)} spools share this tag - which one is it?"
            else:
                dumps = self.dumps.by_uid(uid) or self.dumps.by_tray_uuid(tu)
                if dumps:
                    entry["reason"] = f"Copied tag ({dumps[0].name}) not linked to a spool yet - which spool is it?"
                    entry["candidates"] = self._candidates(slot, elsewhere)
                elif self.cfg.auto_create_bambu_spools and slot.get("tray_type"):
                    spool = self._create_bambu_spool(p, slot)
                    entry.update(spool_id=spool["id"], status="created", reason="New Bambu spool added to Spoolman")
                else:
                    entry["reason"] = "Unknown tag - which spool is it?"
                    entry["candidates"] = self._candidates(slot, elsewhere)
        else:
            entry["reason"] = "No RFID tag - which spool is it?"
            entry["candidates"] = self._candidates(slot, elsewhere)
        return entry

    def _create_bambu_spool(self, p: PrinterConfig, slot: dict) -> dict:
        weight = slot.get("tray_weight")
        filament_id = self.sm.find_or_create_bambu_filament(
            material=slot["tray_type"],
            name=slot.get("sub_brand") or slot["tray_type"],
            color_hex=slot.get("color"),
            info_idx=slot.get("info_idx"),
            weight=weight,
        )
        remaining = weight * slot["remain"] / 100 if weight and slot.get("remain") is not None else None
        log.info("Auto-creating Bambu spool for tag %s", slot.get("tag_uid"))
        return self.sm.create_spool(
            filament_id,
            initial_weight=weight,
            remaining_weight=remaining,
            location=self.slot_location(p, slot["label"]),
            comment="Added automatically from the AMS",
            extra={"tag_uid": slot.get("tag_uid"), "tray_uuid": slot.get("tray_uuid")},
        )

    def _sync_slots(self, p: PrinterConfig, slots: list[dict]) -> None:
        stored = self.store.slots(p.serial)
        changed = False
        for slot in slots:
            key, sig = slot["key"], slot_signature(slot)
            cur = stored.get(key)
            if cur and cur.get("sig") == sig:
                continue
            changed = True
            if cur and cur.get("spool_id"):
                self._unload(p, slot["label"], cur["spool_id"])
            if not slot["present"]:
                stored.pop(key, None)
                continue
            entry = self._resolve(p, slot, sig)
            stored[key] = entry
            if entry["spool_id"]:
                self._load(p, slot["label"], entry["spool_id"])
        if changed:
            self.store.save()

    def process(self, p: PrinterConfig, state: dict) -> None:
        with self.lock:
            slots = extract_slots(state)
            if self.sm.ready:
                self._sync_slots(p, slots)
                # Once AMS data has arrived (the first reports after connecting can be partial).
                if p.serial not in self._locations_checked and any(s["present"] for s in slots):
                    self._locations_checked.add(p.serial)
                    self._refresh_locations(p, slots)
            self._track_job(p, state, slots)

    def _refresh_locations(self, p: PrinterConfig, slots: list[dict]) -> None:
        """Once per start: loaded spools get this printer's current name (after a rename in the config)."""
        stored = self.store.slots(p.serial)
        for slot in slots:
            spool_id = (stored.get(slot["key"]) or {}).get("spool_id")
            if not spool_id:
                continue
            target = self.slot_location(p, slot["label"])
            try:
                spool = self.sm.get_spool(spool_id)
                cur = spool.get("location") or ""
                if cur == target:
                    continue
                suffix = " " + slot["label"]
                if cur.endswith(suffix) and cur[: -len(suffix)].strip():
                    # Set by this tracker under the printer's old name ("P1S A1" -> "X2D A1").
                    self.store.remember_printer_name(p.serial, cur[: -len(suffix)])
                    self.sm.patch_spool(spool_id, {"location": target})
                    log.info("Spool #%s: location %s -> %s", spool_id, cur, target)
                else:
                    self._load(p, slot["label"], spool_id)
            except httpx.HTTPError as e:
                log.warning("Could not update the location of spool #%s: %s", spool_id, e)
        # Spools still showing a slot location (e.g. under an old printer name) but no longer loaded:
        # send them home.
        loaded = self._loaded_spools()
        try:
            for spool in self.sm.spools(force=True):
                loc = spool.get("location")
                if spool["id"] not in loaded and self.is_slot_location(loc):
                    home = extra_value(spool, "home_location") or None
                    self.sm.patch_spool(spool["id"], {"location": home})
                    log.info("Spool #%s isn't loaded: location %s -> %s", spool["id"], loc, home)
        except httpx.HTTPError as e:
            log.warning("Could not check spool locations: %s", e)

    # Manual actions (from the UI) --------------------------------------------
    def _slot_info(self, serial: str, key: str) -> dict | None:
        c = self.clients.get(serial)
        if not c:
            return None
        return next((s for s in extract_slots(c.snapshot()) if s["key"] == key), None)

    def assign(self, serial: str, key: str, spool_id: int, link_tag: bool = True) -> None:
        p = self.printers[serial]
        with self.lock:
            slot = self._slot_info(serial, key)
            stored = self.store.slots(serial)
            entry = stored.get(key)
            if not slot or not entry:
                raise KeyError("slot is empty or unknown")
            for s_serial, s_slots in self.store.data["slots"].items():
                for k, e in s_slots.items():
                    if e.get("spool_id") == spool_id and (s_serial, k) != (serial, key):
                        e.update(spool_id=None, status="pending", reason="Spool was assigned to another slot")
            if entry.get("spool_id") and entry["spool_id"] != spool_id:
                self._unload(p, slot["label"], entry["spool_id"])
            entry.update(spool_id=spool_id, status="manual", candidates=[], reason="")
            self._load(p, slot["label"], spool_id)
            if link_tag and (slot.get("tag_uid") or slot.get("tray_uuid")):
                spool = self.sm.get_spool(spool_id)
                link = {}
                if slot.get("tag_uid") and not extra_value(spool, "tag_uid"):
                    link["tag_uid"] = slot["tag_uid"]
                if slot.get("tray_uuid") and not extra_value(spool, "tray_uuid"):
                    link["tray_uuid"] = slot["tray_uuid"]
                if link:
                    self.sm.set_extra(spool_id, **link)
            # A job running on this slot should book usage on the chosen spool.
            job = self.store.job(serial)
            if job and key in job["slots"]:
                job["slots"][key]["spool_id"] = spool_id
            self.store.save()

    def unassign(self, serial: str, key: str) -> None:
        p = self.printers[serial]
        with self.lock:
            entry = self.store.slots(serial).get(key)
            if not entry:
                return
            if entry.get("spool_id"):
                self._unload(p, label_for_key(key), entry["spool_id"])
            entry.update(spool_id=None, status="pending", reason="Unassigned - which spool is it?")
            self.store.save()

    # Print jobs -------------------------------------------------------------
    def _track_job(self, p: PrinterConfig, state: dict, slots: list[dict]) -> None:
        gs = (state.get("gcode_state") or "").upper()
        if not gs:
            return
        job = self.store.job(p.serial)
        job_key = str(state.get("task_id") or state.get("subtask_id") or state.get("subtask_name") or "")

        if job and gs in RUNNING_STATES and job_key and job.get("key") and job_key != job["key"]:
            if job["slots"]:
                self._finish_job(p, job, "INTERRUPTED", slots)
            job = None
            self.store.set_job(p.serial, None)

        if gs in RUNNING_STATES:
            if job is None:
                job = {
                    "key": job_key,
                    "name": state.get("subtask_name") or "",
                    "gcode_file": state.get("gcode_file") or "",
                    "started": time.time(),
                    "percent": 0,
                    "slots": {},
                }
                log.info("[%s] print started: %s", p.name, job["name"])
                self.store.set_job(p.serial, job)
            job["name"] = job["name"] or state.get("subtask_name") or ""
            job["gcode_file"] = job["gcode_file"] or state.get("gcode_file") or ""
            pct = state.get("mc_percent")
            if isinstance(pct, (int, float)):
                job["percent"] = pct
            mapping = job_mapping(state)
            if mapping and not job.get("mapping"):
                job["mapping"] = mapping
            # Slots this print uses: from the printer's filament map, plus whatever slot is feeding
            # (auto refill can switch to another slot mid-print).
            keys = [k for k in (job.get("mapping") or []) if k] + [active_slot(state)]
            for key in keys:
                info = next((s for s in slots if s["key"] == key), None) if key else None
                if info and key not in job["slots"]:
                    job["slots"][key] = {
                        "label": info["label"],
                        "tray_type": info["tray_type"],
                        "color": info["color"],
                        "info_idx": info["info_idx"],
                        "remain_start": info["remain"],
                        "tray_weight": info["tray_weight"],
                        "spool_id": (self.store.slots(p.serial).get(key) or {}).get("spool_id"),
                    }
                    self.store.save()
                elif info and job["slots"][key].get("spool_id") is None:
                    job["slots"][key]["spool_id"] = (self.store.slots(p.serial).get(key) or {}).get("spool_id")
        elif gs in ENDED_STATES and job:
            self._finish_job(p, job, gs, slots)
            self.store.set_job(p.serial, None)

    def _finish_job(self, p: PrinterConfig, job: dict, status: str, slots: list[dict]) -> None:
        factor = 1.0 if status == "FINISH" else max(0.0, min(float(job.get("percent") or 0), 100.0)) / 100
        filaments = None
        note = ""
        if not self.cfg.fetch_3mf:
            note = "reading the print file is turned off (fetch_3mf)"
        elif factor > 0 and (job.get("gcode_file") or job.get("name")):
            data, note = fetch_3mf(p.host, p.access_code, job.get("gcode_file"), job.get("name"))
            if data:
                try:
                    filaments = filaments_from_3mf(data, plate_from_gcode_file(job.get("gcode_file")))
                except Exception as e:
                    log.warning("Could not read .3mf: %s", e)
                    note = f"couldn't read the print file ({e})"
        # Fill in spools assigned during the print.
        stored = self.store.slots(p.serial)
        for key, info in job["slots"].items():
            if not info.get("spool_id"):
                info["spool_id"] = (stored.get(key) or {}).get("spool_id")
        current_remain = {s["key"]: s["remain"] for s in slots}
        items, unattributed, source = compute_usage(job["slots"], filaments, current_remain, factor, job.get("mapping"))

        for it in items:
            if not it["spool_id"]:
                it["error"] = "no spool assigned to this slot"
                continue
            try:
                self.sm.use(it["spool_id"], it["grams"])
            except httpx.HTTPError as e:
                it["error"] = str(e)
        if source == "remain" and not items and job["slots"]:
            note = (note + ". " if note else "") + (
                "The AMS remaining % didn't change; it only moves in 1 % steps (about 10 g on a 1 kg spool)"
            )
        entry = {
            "id": uuid.uuid4().hex[:12],
            "time": time.time(),
            "started": job.get("started"),
            "printer": p.name,
            "serial": p.serial,
            "job": job.get("name"),
            "status": status,
            "percent": job.get("percent"),
            "source": source,
            "items": items,
            "unattributed": unattributed,
            "note": note if source != "3mf" else "",
            "slots_used": [
                {"slot": k, "label": i.get("label", k), "spool_id": i.get("spool_id"), "color": i.get("color"),
                 "tray_type": i.get("tray_type")}
                for k, i in job["slots"].items()
            ],
        }
        log.info("[%s] print %s (%s): %s", p.name, status, source, items)
        self.store.add_history(entry)

    # Status for the UI ------------------------------------------------------
    def status(self) -> list[dict]:
        spools = {s["id"]: s for s in self.sm.spools()} if self.sm.ready else {}
        out = []
        for serial, p in self.printers.items():
            c = self.clients.get(serial)
            state = c.snapshot() if c else {}
            stored = self.store.slots(serial)
            act = active_slot(state)
            slot_list = []
            for s in extract_slots(state):
                e = stored.get(s["key"]) or {}
                dumps = self.dumps.by_uid(s["tag_uid"]) if s["tag_uid"] else []
                slot_list.append(
                    {
                        **s,
                        "active": s["key"] == act,
                        "status": e.get("status") if s["present"] else "empty",
                        "reason": e.get("reason", ""),
                        "spool": spool_summary(spools.get(e.get("spool_id"))) if e.get("spool_id") else None,
                        "candidates": [spool_summary(spools[i]) for i in e.get("candidates", []) if i in spools],
                        "dump": {"id": dumps[0].id, "name": dumps[0].name} if dumps else None,
                    }
                )
            job = self.store.job(serial)
            out.append(
                {
                    "serial": serial,
                    "name": p.name,
                    "connected": bool(c and c.connected),
                    "error": c.last_error if c else None,
                    "last_update": c.last_update if c else None,
                    "gcode_state": state.get("gcode_state"),
                    "job": {
                        "name": state.get("subtask_name"),
                        "percent": state.get("mc_percent"),
                        "layer": state.get("layer_num"),
                        "total_layers": state.get("total_layer_num"),
                        "remaining_min": state.get("mc_remaining_time"),
                        "tracked_slots": list((job or {}).get("slots", {}).keys()),
                    }
                    if (state.get("gcode_state") or "").upper() in RUNNING_STATES
                    else None,
                    "slots": slot_list,
                }
            )
        return out
