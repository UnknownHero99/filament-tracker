"""Bambu Lab printer connection over LAN MQTT + helpers to read the AMS state."""
from __future__ import annotations

import copy
import json
import logging
import random
import ssl
import threading
import time
from typing import Callable

import paho.mqtt.client as mqtt

from .config import PrinterConfig
from .util import norm_hex_color, norm_uid

log = logging.getLogger(__name__)

PUSHALL_INTERVAL = 600  # seconds; P1/A1 printers don't like frequent pushall requests
EXTERNAL_SLOT = "ext"


def deep_merge(dst: dict, src: dict) -> dict:
    """Merge a (possibly partial) report into the accumulated state.

    Lists of dicts with an "id" (AMS units, trays) are merged item by item. An item that
    only contains its id (= empty tray) replaces the previous one.
    """
    for k, v in src.items():
        cur = dst.get(k)
        if isinstance(v, dict) and isinstance(cur, dict):
            deep_merge(cur, v)
        elif (
            isinstance(v, list)
            and isinstance(cur, list)
            and all(isinstance(i, dict) and "id" in i for i in v)
            and all(isinstance(i, dict) and "id" in i for i in cur)
        ):
            by_id = {i["id"]: i for i in cur}
            for item in v:
                old = by_id.get(item["id"])
                if old is None:
                    cur.append(item)
                elif set(item) == {"id"}:
                    old.clear()
                    old.update(item)
                else:
                    deep_merge(old, item)
        else:
            dst[k] = copy.deepcopy(v)
    return dst


def slot_label(ams_id: int, tray_id: int) -> str:
    if ams_id >= 128:  # AMS HT units
        return f"HT{ams_id - 127}"
    return f"{chr(65 + ams_id)}{tray_id + 1}"


def label_for_key(key: str) -> str:
    if key == EXTERNAL_SLOT:
        return "External"
    ams_id, tray_id = (int(x) for x in key.split("-"))
    return slot_label(ams_id, tray_id)


def _int(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _tray(tray: dict, key: str, label: str) -> dict:
    tray_type = tray.get("tray_type") or ""
    remain = _int(tray.get("remain"), -1)
    return {
        "key": key,
        "label": label,
        "present": bool(tray_type),
        "tray_type": tray_type,
        "sub_brand": tray.get("tray_sub_brands") or "",
        "color": norm_hex_color(tray.get("tray_color")),
        "remain": remain if remain is not None and remain >= 0 else None,
        "tray_weight": _int(tray.get("tray_weight"), 0) or None,
        "tag_uid": norm_uid(tray.get("tag_uid")),
        "tray_uuid": norm_uid(tray.get("tray_uuid")),
        "info_idx": tray.get("tray_info_idx") or "",
    }


def extract_slots(state: dict) -> list[dict]:
    slots = []
    for unit in (state.get("ams") or {}).get("ams") or []:
        ams_id = _int(unit.get("id"), 0)
        for tray in unit.get("tray") or []:
            tray_id = _int(tray.get("id"), 0)
            slots.append(_tray(tray, f"{ams_id}-{tray_id}", slot_label(ams_id, tray_id)))
    vt = state.get("vt_tray")
    if isinstance(vt, dict):
        slots.append(_tray(vt, EXTERNAL_SLOT, "External"))
    return slots


def slot_from_code(code) -> str | None:
    """AMS slot key from a slot code as the printer reports it.

    Older printers use a global tray index (AMS * 4 + tray; 254 = external, 255 = none; 128+ = AMS HT).
    Multi-nozzle printers (H2D, X2D) use AMS id << 8 | tray (0xFF.. = none, 0xFE.. = external).
    """
    v = _int(code)
    if v is None or v < 0 or v in (255, 65535):
        return None
    if v >= 256:
        ams, tray = v >> 8, v & 0xFF
        if ams == 255:
            return None
        if ams == 254:
            return EXTERNAL_SLOT
        return f"{ams}-{0 if ams >= 128 else tray}"
    if v == 254:
        return EXTERNAL_SLOT
    if v >= 128:
        return f"{v}-0"  # AMS HT: one slot per unit
    return f"{v // 4}-{v % 4}"


def nozzle_slots(state: dict) -> list[str]:
    """Slots loaded into the nozzles of a multi-nozzle printer (device.extruder.info[].snow)."""
    infos = ((state.get("device") or {}).get("extruder") or {}).get("info") or []
    out = []
    for e in infos:
        key = slot_from_code(e.get("snow"))
        if key:
            out.append(key)
    return out


def active_slot(state: dict) -> str | None:
    key = slot_from_code((state.get("ams") or {}).get("tray_now"))
    if key:
        return key
    # Multi-nozzle printers keep tray_now at 255; use the nozzle's slot if only one is loaded.
    loaded = nozzle_slots(state)
    return loaded[0] if len(loaded) == 1 else None


def job_mapping(state: dict) -> list[str | None] | None:
    """The print's filament -> AMS slot map (filament 1 is the first entry), if the printer reports it."""
    m = state.get("mapping")
    if not isinstance(m, list) or not m:
        return None
    return [slot_from_code(v) for v in m]


def slot_signature(slot: dict) -> str:
    """Identifies the physical spool in a slot (ignores remaining %)."""
    return "|".join(
        str(slot.get(k) or "") for k in ("present", "tag_uid", "tray_uuid", "tray_type", "sub_brand", "color")
    )


class PrinterClient:
    def __init__(self, cfg: PrinterConfig, on_update: Callable[["PrinterClient"], None]):
        self.cfg = cfg
        self.on_update = on_update
        self.state: dict = {}
        self.connected = False
        self.last_update: float | None = None
        self.last_error: str | None = None
        self._lock = threading.Lock()
        self._client: mqtt.Client | None = None
        self._last_pushall = 0.0
        self.versions: list[dict] = []  # firmware modules (get_version)
        self._last_version = 0.0

    @property
    def serial(self) -> str:
        return self.cfg.serial

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self.state)

    def start(self) -> None:
        c = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"filament-tracker-{self.serial[-6:]}-{random.randint(0, 99999)}",
        )
        c.username_pw_set("bblp", self.cfg.access_code)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # self-signed printer certificate
        c.tls_set_context(ctx)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_connect_fail = self._on_connect_fail
        c.on_message = self._on_message
        c.reconnect_delay_set(2, 60)
        self._client = c
        c.connect_async(self.cfg.host, 8883, keepalive=60)
        c.loop_start()
        threading.Thread(target=self._pushall_loop, daemon=True).start()

    def stop(self) -> None:
        if self._client:
            self._client.loop_stop()
            self._client.disconnect()

    def request_pushall(self) -> None:
        if self._client and self.connected:
            self._last_pushall = time.time()
            payload = {"pushing": {"sequence_id": str(int(time.time())), "command": "pushall"}}
            self._client.publish(f"device/{self.serial}/request", json.dumps(payload))

    def request_versions(self) -> None:
        if self._client and self.connected:
            self._last_version = time.time()
            payload = {"info": {"sequence_id": str(int(time.time())), "command": "get_version"}}
            self._client.publish(f"device/{self.serial}/request", json.dumps(payload))

    def _pushall_loop(self) -> None:
        while True:
            time.sleep(30)
            if self.connected and time.time() - self._last_pushall > PUSHALL_INTERVAL:
                self.request_pushall()
            if self.connected and time.time() - self._last_version > 6 * 3600:
                self.request_versions()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.last_error = f"MQTT connect failed: {reason_code}"
            log.warning("[%s] %s", self.cfg.name, self.last_error)
            return
        log.info("[%s] connected to %s", self.cfg.name, self.cfg.host)
        self.connected = True
        self.last_error = None
        client.subscribe(f"device/{self.serial}/report")
        self.request_pushall()
        self.request_versions()

    def _on_connect_fail(self, client, userdata):
        self.connected = False
        self.last_error = f"Can't reach the printer at {self.cfg.host}:8883 - check the IP and that it's powered on"
        log.warning("[%s] %s", self.cfg.name, self.last_error)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected = False
        if reason_code != 0:
            self.last_error = f"disconnected: {reason_code}"
            log.warning("[%s] %s", self.cfg.name, self.last_error)

    def _on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
        except ValueError:
            return
        info = data.get("info")
        if isinstance(info, dict) and info.get("command") == "get_version" and isinstance(info.get("module"), list):
            with self._lock:
                self.versions = info["module"]
        report = data.get("print")
        if not isinstance(report, dict):
            return
        with self._lock:
            deep_merge(self.state, report)
            self.last_update = time.time()
        try:
            self.on_update(self)
        except Exception:
            log.exception("update handler failed")
