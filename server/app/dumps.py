"""MIFARE Classic 1K dump parsing + Bambu Lab tag decoding.

Supported formats: Proxmark3 .bin/.json/.eml, MIFARE Classic Tool .mct, Flipper .nfc.
Bambu data layout per https://github.com/Bambu-Research-Group/RFID-Tag-Guide
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import struct
import threading
import time
from dataclasses import dataclass, field

from .util import color_distance, norm_hex_color, uid_variants

log = logging.getLogger(__name__)

NUM_BLOCKS = 64
BLOCK_SIZE = 16
DUMP_EXTS = (".bin", ".mfd", ".dump", ".json", ".eml", ".mct", ".nfc")
UPLOAD_SUBDIR = "uploads"


class DumpError(ValueError):
    pass


# Parsing ---------------------------------------------------------------------
def _hex_block(s: str) -> bytes | None:
    s = re.sub(r"\s+", "", s)
    if "?" in s or "-" in s:
        return None  # unknown bytes (no key for that sector)
    if not re.fullmatch(r"[0-9a-fA-F]{32}", s):
        raise DumpError(f"invalid block data: {s[:40]!r}")
    return bytes.fromhex(s)


def _parse_pm3_json(content: bytes) -> list[bytes | None]:
    try:
        data = json.loads(content)
    except ValueError as e:
        raise DumpError(f"invalid JSON: {e}") from None
    blocks = data.get("blocks")
    if not isinstance(blocks, dict):
        raise DumpError("JSON has no 'blocks' object (not a Proxmark3 dump?)")
    out: list[bytes | None] = [None] * NUM_BLOCKS
    for k, v in blocks.items():
        i = int(k)
        if i >= NUM_BLOCKS:
            raise DumpError("more than 64 blocks: only MIFARE Classic 1K is supported")
        out[i] = _hex_block(v)
    return out


def _parse_hex_lines(content: bytes) -> list[bytes | None]:
    out = []
    for line in content.decode("ascii", "replace").splitlines():
        line = line.strip()
        if not line or line.startswith(("+", "#")):
            continue
        out.append(_hex_block(line))
    return out


def _parse_flipper(content: bytes) -> list[bytes | None]:
    text = content.decode("utf-8", "replace")
    m = re.search(r"^Mifare Classic type:\s*(\S+)", text, re.M)
    if m and m.group(1).upper() != "1K":
        raise DumpError(f"Flipper dump is MIFARE Classic {m.group(1)}, only 1K is supported")
    out: list[bytes | None] = [None] * NUM_BLOCKS
    found = False
    for m in re.finditer(r"^Block (\d+):\s*(.+)$", text, re.M):
        i = int(m.group(1))
        if i >= NUM_BLOCKS:
            raise DumpError("more than 64 blocks: only MIFARE Classic 1K is supported")
        out[i] = _hex_block(m.group(2))
        found = True
    if not found:
        raise DumpError("no 'Block N:' lines found (not a Flipper MIFARE Classic dump?)")
    return out


def parse_dump(content: bytes, filename: str) -> list[bytes | None]:
    name = filename.lower()
    if name.endswith(".json"):
        blocks = _parse_pm3_json(content)
    elif name.endswith((".eml", ".mct")):
        blocks = _parse_hex_lines(content)
    elif name.endswith(".nfc"):
        blocks = _parse_flipper(content)
    else:
        if len(content) != NUM_BLOCKS * BLOCK_SIZE:
            raise DumpError(f"binary dump must be 1024 bytes (MIFARE Classic 1K), got {len(content)}")
        blocks = [content[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE] for i in range(NUM_BLOCKS)]
    if len(blocks) != NUM_BLOCKS:
        raise DumpError(f"expected 64 blocks (MIFARE Classic 1K), got {len(blocks)}")
    return blocks


def apply_key_file(blocks: list[bytes | None], keydata: bytes) -> list[bytes | None]:
    """Fill in sector keys from a Proxmark3 *-key.bin (16x keyA then 16x keyB) where the dump has none."""
    if len(keydata) != 192:
        return blocks
    out = list(blocks)
    for s in range(16):
        t = s * 4 + 3
        trailer = out[t]
        if trailer is None:
            continue
        key_a, key_b = keydata[s * 6 : s * 6 + 6], keydata[96 + s * 6 : 96 + s * 6 + 6]
        if trailer[0:6] == b"\0" * 6:
            trailer = key_a + trailer[6:]
        if trailer[10:16] == b"\0" * 6:
            trailer = trailer[:10] + key_b
        out[t] = trailer
    return out


# Validation ------------------------------------------------------------------
def access_bits_valid(trailer: bytes) -> bool:
    b6, b7, b8 = trailer[6], trailer[7], trailer[8]
    c1, c2, c3 = b7 >> 4, b8 & 0x0F, b8 >> 4
    return c1 == (~b6 & 0x0F) and c2 == ((~b6 >> 4) & 0x0F) and c3 == (~b7 & 0x0F)


def validate(blocks: list[bytes | None]) -> list[str]:
    """Problems that make a dump unsafe or pointless to write. Empty list = OK."""
    problems = []
    missing = [i for i, b in enumerate(blocks) if b is None]
    if missing:
        problems.append(f"incomplete dump, unknown blocks: {', '.join(map(str, missing[:10]))}")
    b0 = blocks[0]
    if b0 is not None and (b0[0] ^ b0[1] ^ b0[2] ^ b0[3]) != b0[4]:
        problems.append("block 0 has a wrong BCC byte - writing it would brick the tag")
    for s in range(16):
        t = blocks[s * 4 + 3]
        if t is None:
            continue
        if not access_bits_valid(t):
            problems.append(f"sector {s} has invalid access bits - writing it would lock the sector")
        if t[0:6] == b"\0" * 6:
            problems.append(f"sector {s} has no key A in the dump (dumped without keys?)")
    return problems


# Bambu decoding --------------------------------------------------------------
def _ascii(b: bytes) -> str:
    return b.split(b"\0")[0].decode("ascii", "replace").strip()


def _u16(b: bytes, off: int) -> int:
    return struct.unpack_from("<H", b, off)[0]


def decode_bambu(blocks: list[bytes | None]) -> dict:
    def blk(i):
        return blocks[i] if blocks[i] is not None else bytes(16)

    info = {
        "variant_id": _ascii(blk(1)[0:8]),
        "material_id": _ascii(blk(1)[8:16]),
        "filament_type": _ascii(blk(2)),
        "detailed_type": _ascii(blk(4)),
        "color_rgba": blk(5)[0:4].hex().upper(),
        "spool_weight_g": _u16(blk(5), 4),
        "diameter_mm": round(struct.unpack_from("<f", blk(5), 8)[0], 2),
        "drying_temp_c": _u16(blk(6), 0),
        "drying_time_h": _u16(blk(6), 2),
        "bed_temp_c": _u16(blk(6), 6),
        "hotend_max_c": _u16(blk(6), 8),
        "hotend_min_c": _u16(blk(6), 10),
        "tray_uuid": blk(9).hex().upper(),
        "production_date": _ascii(blk(12)),
        "length_m": _u16(blk(14), 4),
    }
    info["color_hex"] = norm_hex_color(info["color_rgba"])
    info["is_bambu"] = bool(info["filament_type"]) and info["material_id"].startswith("GF")
    return info


def to_mct(blocks: list[bytes | None]) -> str:
    lines = []
    for s in range(16):
        lines.append(f"+Sector: {s}")
        for i in range(4):
            b = blocks[s * 4 + i]
            lines.append(b.hex().upper() if b is not None else "-" * 32)
    return "\n".join(lines) + "\n"


def to_bin(blocks: list[bytes | None]) -> bytes:
    return b"".join(b if b is not None else bytes(16) for b in blocks)


# Library ---------------------------------------------------------------------
SCAN_INTERVAL = 120  # seconds between automatic rescans of the dumps folder
_PM3_NAME = re.compile(r"^hf-mf-([0-9A-Fa-f]{8,14})")


def path_meta(rel: str, uid: str) -> tuple[str | None, str | None]:
    """(type, color name) from library-style paths: <Material>/<Type>/<Color>/<UID>/<file>."""
    parts = rel.replace("\\", "/").split("/")[:-1]
    if len(parts) >= 3 and uid and parts[-1].upper() == uid.upper():
        return parts[-3], parts[-2]
    return None, None


@dataclass
class DumpEntry:
    id: str
    path: str  # relative to library root
    blocks: list[bytes | None]
    uid: str
    info: dict
    problems: list[str]
    files: list[str] = field(default_factory=list)
    type_name: str | None = None
    color_name: str | None = None
    search: str = ""

    @property
    def name(self) -> str:
        i = self.info
        return i["detailed_type"] or self.type_name or i["filament_type"] or os.path.basename(self.path)

    def summary(self) -> dict:
        i = self.info
        return {
            "id": self.id,
            "path": self.path,
            "files": self.files,
            "uid": self.uid,
            "name": self.name,
            "color_name": self.color_name,
            "material": i["filament_type"],
            "material_id": i["material_id"],
            "color_hex": i["color_hex"],
            "weight_g": i["spool_weight_g"],
            "is_bambu": i["is_bambu"],
            "writable": not self.problems,
            "problems": self.problems,
        }

    def detail(self) -> dict:
        d = self.summary()
        d["info"] = self.info
        d["blocks"] = [b.hex().upper() if b is not None else None for b in self.blocks]
        return d


def _dump_id(blocks: list[bytes | None]) -> str:
    h = hashlib.sha1()
    for b in blocks:
        h.update(b if b is not None else b"?" * 16)
    return h.hexdigest()[:12]


class DumpLibrary:
    """Index of all dumps below `root`. Rescans at most every SCAN_INTERVAL seconds;
    unchanged files are not parsed again."""

    def __init__(self, root: str):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self._lock = threading.RLock()  # guards the published index
        self._scan_lock = threading.Lock()  # one scan at a time
        self._parsed: dict[str, tuple[tuple, DumpEntry | None, str | None]] = {}  # path -> (sig, entry, error)
        self._entries: dict[str, DumpEntry] = {}
        self._sorted: list[DumpEntry] = []
        self._by_uid: dict[str, list[DumpEntry]] = {}
        self._materials: list[str] = []
        self._last_scan = 0.0
        self.scanning = False
        self.errors: dict[str, str] = {}

    def _load_file(self, full: str, rel: str) -> DumpEntry:
        with open(full, "rb") as f:
            content = f.read()
        blocks = parse_dump(content, full)
        stem, _ = os.path.splitext(full)
        key_path = re.sub(r"-dump(-\d+)?$", "-key", stem) + ".bin"
        if key_path != full and os.path.isfile(key_path):
            with open(key_path, "rb") as f:
                blocks = apply_key_file(blocks, f.read())
        b0 = blocks[0]
        uid = b0[0:4].hex().upper() if b0 is not None else ""
        return DumpEntry(
            id=_dump_id(blocks), path=rel, blocks=blocks, uid=uid, info=decode_bambu(blocks), problems=validate(blocks)
        )

    def _walk(self) -> set[str]:
        seen = set()
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            # Proxmark folders hold the same tag as -dump.bin, -dump.json and .nfc: read the .bin only.
            with_bin = {m.group(1).upper() for fn in filenames
                        if fn.lower().endswith("-dump.bin") and (m := _PM3_NAME.match(fn))}
            for fn in filenames:
                low = fn.lower()
                if not low.endswith(DUMP_EXTS) or low.endswith("-key.bin") or fn.startswith("."):
                    continue
                if not low.endswith(".bin") and (m := _PM3_NAME.match(fn)) and m.group(1).upper() in with_bin:
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                if low.endswith((".bin", ".mfd", ".dump")) and st.st_size != 1024:
                    continue  # key files, other card types
                rel = os.path.relpath(full, self.root)
                seen.add(rel)
                sig = (st.st_mtime, st.st_size)
                cached = self._parsed.get(rel)
                if cached and cached[0] == sig:
                    continue
                try:
                    self._parsed[rel] = (sig, self._load_file(full, rel), None)
                except (DumpError, OSError, UnicodeError, ValueError) as e:
                    self._parsed[rel] = (sig, None, str(e))
        return seen

    def scan(self, force: bool = False, wait: bool = False) -> None:
        if not force and self._last_scan and time.time() - self._last_scan < SCAN_INTERVAL:
            return
        if not self._scan_lock.acquire(blocking=wait):
            return  # another thread is scanning; keep serving the current index
        try:
            self.scanning = True
            seen = self._walk()
            for rel in list(self._parsed):
                if rel not in seen:
                    del self._parsed[rel]

            entries: dict[str, DumpEntry] = {}
            errors = {}
            # Prefer .bin over other formats when the same dump exists several times.
            order = sorted(self._parsed.items(), key=lambda kv: (not kv[0].lower().endswith(".bin"), kv[0]))
            for rel, (_, entry, err) in order:
                if err:
                    errors[rel] = err
                    continue
                assert entry is not None
                if entry.id in entries:
                    entries[entry.id].files.append(rel)
                    continue
                entry.files = [rel]
                entry.type_name, entry.color_name = path_meta(rel, entry.uid)
                i = entry.info
                entry.search = " ".join(
                    str(x) for x in (entry.name, entry.type_name, entry.color_name, i["filament_type"], i["material_id"],
                                     entry.uid, i["color_hex"], rel) if x
                ).lower()
                entries[entry.id] = entry

            ordered = sorted(entries.values(), key=lambda e: (e.info["filament_type"], e.name, e.color_name or "", e.info["color_hex"] or ""))
            by_uid: dict[str, list[DumpEntry]] = {}
            for e in ordered:
                by_uid.setdefault(e.uid, []).append(e)
            with self._lock:
                self._entries = entries
                self._sorted = ordered
                self._by_uid = by_uid
                self._materials = sorted({e.info["filament_type"] for e in ordered if e.info["filament_type"]})
                self.errors = errors
            self._last_scan = time.time()
        finally:
            self.scanning = False
            self._scan_lock.release()

    def list(self) -> list[DumpEntry]:
        self.scan()
        with self._lock:
            return list(self._sorted)

    def materials(self) -> list[str]:
        self.scan()
        with self._lock:
            return list(self._materials)

    def get(self, dump_id: str) -> DumpEntry | None:
        self.scan()
        with self._lock:
            return self._entries.get(dump_id)

    def by_uid(self, uid: str | None) -> list[DumpEntry]:
        self.scan()
        with self._lock:
            return [e for v in uid_variants(uid) for e in self._by_uid.get(v, [])]

    def query(
        self,
        q: str = "",
        material: str = "",
        color: str | None = None,
        prefer_material: str | None = None,
        used: dict[str, list[int]] | None = None,
        writable_only: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> tuple[int, list[DumpEntry]]:
        """Filter + page the index. With `color`/`prefer_material` the best matches for a spool come
        first: same material, not yet used on another spool, closest color."""
        tokens = q.lower().split()
        res = [
            e for e in self.list()
            if (not material or e.info["filament_type"] == material)
            and (not writable_only or not e.problems)
            and all(t in e.search for t in tokens)
        ]
        if color or prefer_material:
            pm = (prefer_material or "").upper()
            used = used or {}
            res.sort(key=lambda e: (
                bool(pm) and (e.info["filament_type"] or "").upper() != pm,
                bool(used.get(e.uid)),
                color_distance(e.info["color_hex"], color) if color else 0,
            ))
        return len(res), res[offset : offset + limit]

    def save_upload(self, filename: str, content: bytes) -> DumpEntry:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(filename)).strip("._") or "dump.bin"
        blocks = parse_dump(content, safe)  # raises DumpError on garbage
        folder = os.path.join(self.root, UPLOAD_SUBDIR)
        os.makedirs(folder, exist_ok=True)
        base, ext = os.path.splitext(safe)
        target = os.path.join(folder, safe)
        n = 1
        while os.path.exists(target):
            target = os.path.join(folder, f"{base}_{n}{ext}")
            n += 1
        with open(target, "wb") as f:
            f.write(content)
        self.scan(force=True, wait=True)
        entry = self.get(_dump_id(blocks))
        if entry is None:  # key file merge changed the id; fall back to path lookup
            rel = os.path.relpath(target, self.root)
            entry = next(e for e in self.list() if rel in e.files)
        return entry
