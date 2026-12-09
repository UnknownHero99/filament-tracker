from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

import httpx

from .util import density_for, norm_hex_color, norm_uid, uid_variants

log = logging.getLogger(__name__)

# Custom ("extra") fields this app adds to Spoolman.
EXTRA_FIELDS = [
    ("spool", "tag_uid", "Tag UID"),
    ("spool", "tag_dump", "Tag dump"),
    ("spool", "home_location", "Home location"),
    ("spool", "tray_uuid", "Bambu tray UUID"),
    ("filament", "bambu_info_idx", "Bambu filament ID"),
]

BAMBU_VENDOR = "Bambu Lab"


def extra_value(obj: dict, key: str) -> Any:
    raw = (obj.get("extra") or {}).get(key)
    if raw in (None, ""):
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


class Spoolman:
    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/") + "/api/v1"
        self.http = httpx.Client(timeout=15)
        self._cache: list[dict] | None = None
        self._cache_at = 0.0
        self._lock = threading.RLock()
        self.ready = False
        self._ext: list[dict] | None = None
        self._ext_at = 0.0

    # Low level --------------------------------------------------------------
    def _req(self, method: str, path: str, **kw) -> Any:
        r = self.http.request(method, self.base + path, **kw)
        r.raise_for_status()
        if r.content:
            return r.json()
        return None

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None

    # Setup ------------------------------------------------------------------
    def ensure_fields(self) -> None:
        for entity, key, name in EXTRA_FIELDS:
            existing = {f["key"] for f in self._req("GET", f"/field/{entity}")}
            if key not in existing:
                log.info("Creating Spoolman extra field %s.%s", entity, key)
                self._req("POST", f"/field/{entity}/{key}", json={"name": name, "field_type": "text"})
        self.ready = True

    def info(self) -> dict:
        return self._req("GET", "/info")

    # Spools -----------------------------------------------------------------
    def spools(self, force: bool = False) -> list[dict]:
        with self._lock:
            if force or self._cache is None or time.time() - self._cache_at > 20:
                self._cache = self._req("GET", "/spool", params={"allow_archived": "false"})
                self._cache_at = time.time()
            return list(self._cache)

    def get_spool(self, spool_id: int) -> dict:
        return self._req("GET", f"/spool/{spool_id}")

    def patch_spool(self, spool_id: int, data: dict) -> dict:
        res = self._req("PATCH", f"/spool/{spool_id}", json=data)
        self.invalidate()
        return res

    def set_extra(self, spool_id: int, **values: Any) -> dict:
        spool = self.get_spool(spool_id)
        extra = dict(spool.get("extra") or {})
        for k, v in values.items():
            if v is None or v == "":
                extra.pop(k, None)
            else:
                extra[k] = json.dumps(v)
        return self.patch_spool(spool_id, {"extra": extra})

    def use(self, spool_id: int, grams: float) -> dict:
        res = self._req("PUT", f"/spool/{spool_id}/use", json={"use_weight": round(grams, 2)})
        self.invalidate()
        return res

    def spools_by_uid(self, uid: str | None) -> list[dict]:
        variants = uid_variants(uid)
        if not variants:
            return []
        out = []
        for s in self.spools():
            for v in uid_variants(extra_value(s, "tag_uid")):
                if v in variants:
                    out.append(s)
                    break
        return out

    def spools_by_tray_uuid(self, tray_uuid: str | None) -> list[dict]:
        """Both tags of a Bambu spool share this ID (block 9), so it identifies the spool on either side."""
        tu = norm_uid(tray_uuid)
        if not tu:
            return []
        return [s for s in self.spools() if norm_uid(extra_value(s, "tray_uuid")) == tu]

    # Auto-create genuine Bambu spools --------------------------------------
    def _vendor_id(self, name: str) -> int:
        for v in self._req("GET", "/vendor"):
            if (v.get("name") or "").lower() == name.lower():
                return v["id"]
        return self._req("POST", "/vendor", json={"name": name})["id"]

    def find_or_create_bambu_filament(
        self, material: str, name: str, color_hex: str | None, info_idx: str | None, weight: float | None
    ) -> int:
        vendor_id = self._vendor_id(BAMBU_VENDOR)
        color = norm_hex_color(color_hex)
        for f in self._req("GET", "/filament", params={"vendor.id": vendor_id}):
            if (f.get("material") or "").upper() != material.upper():
                continue
            if color and (f.get("color_hex") or "").upper()[:6] != color:
                continue
            if f.get("name") == name or (info_idx and extra_value(f, "bambu_info_idx") == info_idx):
                return f["id"]
        body: dict[str, Any] = {
            "name": name,
            "vendor_id": vendor_id,
            "material": material,
            "density": density_for(material),
            "diameter": 1.75,
        }
        if color:
            body["color_hex"] = color
        if weight:
            body["weight"] = weight
        if info_idx:
            body["extra"] = {"bambu_info_idx": json.dumps(info_idx)}
        return self._req("POST", "/filament", json=body)["id"]

    def filaments(self) -> list[dict]:
        return self._req("GET", "/filament")

    # SpoolmanDB (community filament database, served by Spoolman) ----------
    def external_filaments(self) -> list[dict]:
        with self._lock:
            if self._ext is None or time.time() - self._ext_at > 6 * 3600:
                self._ext = self._req("GET", "/external/filament")
                self._ext_at = time.time()
            return self._ext

    def external_filament(self, external_id: str) -> dict | None:
        return next((f for f in self.external_filaments() if f["id"] == external_id), None)

    def import_external(self, external_id: str) -> int:
        """Adds a SpoolmanDB filament (and its vendor) to Spoolman, or returns the one already there."""
        for f in self.filaments():
            if f.get("external_id") == external_id:
                return f["id"]
        ext = self.external_filament(external_id)
        if not ext:
            raise KeyError(external_id)
        maker = ext["manufacturer"]
        vendor_id = next(
            (v["id"] for v in self._req("GET", "/vendor")
             if v.get("external_id") == maker or (v.get("name") or "").lower() == maker.lower()),
            None,
        )
        if vendor_id is None:
            vendor_id = self._req("POST", "/vendor", json={"name": maker, "external_id": maker})["id"]
        body: dict[str, Any] = {
            "name": ext["name"],
            "vendor_id": vendor_id,
            "material": ext["material"],
            "density": ext["density"],
            "diameter": ext["diameter"],
            "weight": ext.get("weight"),
            "spool_weight": ext.get("spool_weight"),
            "settings_extruder_temp": ext.get("extruder_temp"),
            "settings_bed_temp": ext.get("bed_temp"),
            "external_id": external_id,
        }
        if ext.get("color_hexes"):
            body["multi_color_hexes"] = ",".join(ext["color_hexes"])
            body["multi_color_direction"] = ext.get("multi_color_direction") or "coaxial"
        elif ext.get("color_hex"):
            body["color_hex"] = ext["color_hex"]
        return self._req("POST", "/filament", json={k: v for k, v in body.items() if v is not None})["id"]

    def create_spool(self, filament_id: int, **fields: Any) -> dict:
        extra = {k: json.dumps(v) for k, v in (fields.pop("extra", None) or {}).items() if v}
        body = {"filament_id": filament_id, **{k: v for k, v in fields.items() if v is not None}}
        if extra:
            body["extra"] = extra
        res = self._req("POST", "/spool", json=body)
        self.invalidate()
        return res


def empty_spool_weight(s: dict) -> float | None:
    """Weight of the empty spool: set on the spool, else on the filament, else on the vendor."""
    f = s.get("filament") or {}
    for v in (s.get("spool_weight"), f.get("spool_weight"), (f.get("vendor") or {}).get("empty_spool_weight")):
        if v:
            return v
    return None


def filament_summary(f: dict) -> dict:
    v = f.get("vendor") or {}
    color = f.get("color_hex") or ((f.get("multi_color_hexes") or "").split(",")[0] or None)
    return {
        "id": f["id"],
        "name": f.get("name"),
        "vendor": v.get("name"),
        "material": f.get("material"),
        "color_hex": norm_hex_color(color),
        "weight": f.get("weight"),
        "spool_weight": f.get("spool_weight") or v.get("empty_spool_weight"),
        "bambu_info_idx": extra_value(f, "bambu_info_idx"),
        "external_id": f.get("external_id"),
    }


def spool_summary(s: dict | None) -> dict | None:
    if not s:
        return None
    f = s.get("filament") or {}
    v = f.get("vendor") or {}
    color = f.get("color_hex") or ((f.get("multi_color_hexes") or "").split(",")[0] or None)
    return {
        "id": s["id"],
        "name": f.get("name"),
        "material": f.get("material"),
        "vendor": v.get("name"),
        "color_hex": norm_hex_color(color),
        "remaining_weight": s.get("remaining_weight"),
        "initial_weight": s.get("initial_weight") or f.get("weight"),
        "spool_weight": empty_spool_weight(s),
        "location": s.get("location"),
        "comment": s.get("comment"),
        "filament_id": f.get("id"),
        "tag_uid": extra_value(s, "tag_uid"),
        "tag_dump": extra_value(s, "tag_dump"),
        "home_location": extra_value(s, "home_location"),
        "tray_uuid": extra_value(s, "tray_uuid"),
    }
