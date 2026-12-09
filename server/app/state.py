from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

HISTORY_LIMIT = 300


class StateStore:
    """Small JSON file holding slot assignments, running jobs and usage history."""

    def __init__(self, data_dir: str):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "state.json")
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {"slots": {}, "jobs": {}, "history": [], "written": {}}
        if os.path.isfile(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    loaded = json.load(f)
                self.data.update(loaded)
            except (OSError, ValueError):
                pass

    def save(self) -> None:
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=1)
            os.replace(tmp, self.path)

    # Slots ------------------------------------------------------------------
    def slots(self, serial: str) -> dict[str, dict]:
        with self.lock:
            return self.data["slots"].setdefault(serial, {})

    # Jobs -------------------------------------------------------------------
    def job(self, serial: str) -> dict | None:
        with self.lock:
            return self.data["jobs"].get(serial)

    def set_job(self, serial: str, job: dict | None) -> None:
        with self.lock:
            if job is None:
                self.data["jobs"].pop(serial, None)
            else:
                self.data["jobs"][serial] = job
            self.save()

    # History ----------------------------------------------------------------
    def add_history(self, entry: dict) -> None:
        with self.lock:
            hist = self.data["history"]
            hist.insert(0, entry)
            del hist[HISTORY_LIMIT:]
            self.save()

    def remember_printer_name(self, serial: str, name: str) -> None:
        """Keeps every name a printer has had, so locations like "P1S A1" are still known after a rename."""
        with self.lock:
            names = self.data.setdefault("printer_names", {}).setdefault(serial, [])
            if name not in names:
                names.append(name)
                self.save()

    def printer_names(self, serial: str) -> list[str]:
        with self.lock:
            return list((self.data.get("printer_names") or {}).get(serial, []))

    def update_history(self, entry_id: str, fn) -> dict | None:
        """Changes one history entry (found by id, or by time for entries from before ids) and saves."""
        with self.lock:
            for h in self.data["history"]:
                if h.get("id") == entry_id or (not h.get("id") and f"t{h.get('time')}" == entry_id):
                    fn(h)
                    self.save()
                    return dict(h)
            return None

    def history(self) -> list[dict]:
        with self.lock:
            return list(self.data["history"])

    # Written tags (for dump rotation) ----------------------------------------------
    def mark_written(self, uid: str, dump_id: str, spool_id: int | None, tray_uuid: str | None = None) -> None:
        with self.lock:
            w = self.data.setdefault("written", {})
            prev = w.get(uid) or {}
            w[uid] = {"time": time.time(), "dump_id": dump_id, "spool_id": spool_id, "tray_uuid": tray_uuid,
                      "count": prev.get("count", 0) + 1}
            self.save()

    def import_written(self, records: dict[str, dict]) -> int:
        """Merge written-tag records from another instance (newest record per UID wins)."""
        added = 0
        with self.lock:
            w = self.data.setdefault("written", {})
            for uid, rec in records.items():
                if not isinstance(rec, dict):
                    continue
                if uid not in w or rec.get("time", 0) > w[uid].get("time", 0):
                    w[uid] = rec
                    added += 1
            self.save()
        return added

    def written(self) -> dict[str, dict]:
        with self.lock:
            return dict(self.data.get("written") or {})
