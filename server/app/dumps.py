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
from functools import cached_property

from .util import FuzzyQuery, color_distance, norm_hex_color, norm_uid, uid_variants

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
SCAN_INTERVAL = 600  # seconds between background rescans (picks up files copied into dumps/ by hand)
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

    @cached_property
    def tray_uuid(self) -> str | None:
        """Shared by both tags of a real spool (block 9). Cached: it's looked up a lot."""
        return norm_uid(self.info.get("tray_uuid"))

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
            "tray_uuid": self.tray_uuid,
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


@dataclass
class DumpGroup:
    """All dumps of one filament variant (material + type + color)."""

    id: str
    material: str
    type_name: str
    color_name: str | None
    color_hex: str | None
    material_id: str
    dumps: list[DumpEntry] = field(default_factory=list)
    search: str = ""
    writable: list[DumpEntry] = field(default_factory=list)
    partnered: set[str] = field(default_factory=set)
    pair_count: int = 0

    @property
    def label(self) -> str:
        color = self.color_name or (f"#{self.color_hex}" if self.color_hex else "unknown color")
        return f"{self.type_name} · {color}"

    def matches(self, tokens: list[str]) -> bool:
        return all(t in self.search or any(t in d.uid.lower() for d in self.dumps) for t in tokens)

    def finalize(self) -> None:
        """Precompute what doesn't change between requests (called once per scan)."""
        self.writable = [d for d in self.dumps if not d.problems]
        uids_by_tray: dict[str, set[str]] = {}
        for d in self.writable:
            if d.tray_uuid:
                uids_by_tray.setdefault(d.tray_uuid, set()).add(d.uid)
        self.partnered = {d.id for d in self.writable if d.tray_uuid and len(uids_by_tray[d.tray_uuid]) > 1}
        self.pair_count = sum(1 for v in uids_by_tray.values() if len(v) > 1)

    def has_partner(self, d: DumpEntry) -> bool:
        """The other tag of the same real spool is in this group too."""
        return d.id in self.partnered

    def counts(self, used: dict[str, list[int]], written: dict[str, dict]) -> dict:
        if not used and not written:
            on_spools, unused = 0, len(self.writable)
        else:
            on_spools = sum(1 for d in self.dumps if is_used(d, used))
            unused = sum(1 for d in self.writable if not is_used(d, used) and not written_info(d, written))
        return {
            "dumps": len(self.dumps),
            "writable": len(self.writable),
            "pairs": self.pair_count,
            "on_spools": on_spools,
            "unused": unused,
        }

    def summary(self, used: dict[str, list[int]], written: dict[str, dict]) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "material": self.material,
            "type": self.type_name,
            "color_name": self.color_name,
            "color_hex": self.color_hex,
            "material_id": self.material_id,
            **self.counts(used, written),
        }


# Finish keywords in a filament's name -> words in a Bambu type name that mean the same.
FINISHES = {
    "matte": ("matte",),
    "silk": ("silk",),
    "wood": ("wood",),
    "marble": ("marble",),
    "glitter": ("sparkle", "galaxy"),
    "sparkle": ("sparkle", "galaxy"),
    "galaxy": ("galaxy", "sparkle"),
    "metal": ("metal",),
    "metallic": ("metal",),
    "translucent": ("translucent",),
    "transparent": ("translucent",),
    "glow": ("glow",),
    "luminescent": ("glow",),
    "cf": ("cf",),
    "carbon": ("cf",),
    "gf": ("gf",),
    "glass": ("gf",),
    "high speed": ("hf",),
    "hs": ("hf",),
    "hf": ("hf",),
    "tough": ("tough",),
    "aero": ("aero",),
}
SPECIAL_TYPES = {"matte", "silk", "wood", "marble", "sparkle", "galaxy", "metal", "translucent", "glow", "cf", "gf",
                 "aero", "gradient", "multi-color", "palette", "tough", "lite"}
# Materials the library doesn't have -> the closest one it does.
MATERIAL_ALIASES = {"PCTG": "PETG", "PET": "PETG", "PA12": "PA", "PA6": "PA", "NYLON": "PA", "PC/ABS": "PC",
                    "HIPS": "ABS", "PLA+": "PLA", "PETG+": "PETG", "ABS+": "ABS", "ASA+": "ASA"}


# Color families: a word in the filament's name -> words in Bambu color names of that family.
COLOR_WORDS = {
    "black": ("black", "charcoal", "onyx", "obsidian"),
    "white": ("white", "ivory", "bone"),
    "ivory": ("ivory", "beige", "bone", "white"),
    "grey": ("gray", "grey", "silver", "ash", "charcoal"),
    "gray": ("gray", "grey", "silver", "ash", "charcoal"),
    "anthracite": ("charcoal", "gray", "grey", "titan"),
    "silver": ("silver", "gray", "grey"),
    "red": ("red", "scarlet", "crimson", "maroon"),
    "blue": ("blue", "navy", "cobalt", "azure", "cyan", "ice"),
    "green": ("green", "jade", "mint", "olive", "lime"),
    "lime": ("lime", "green"),
    "olive": ("olive", "green"),
    "yellow": ("yellow", "lemon", "gold"),
    "orange": ("orange", "pumpkin", "mandarin"),
    "purple": ("purple", "violet", "lilac", "lavender", "indigo"),
    "pink": ("pink", "magenta", "rose", "sakura"),
    "magenta": ("magenta", "pink"),
    "brown": ("brown", "chocolate", "cocoa", "latte", "caramel"),
    "beige": ("beige", "latte", "desert", "tan", "sand", "bone", "ivory"),
    "gold": ("gold",),
    "bronze": ("bronze", "copper"),
    "copper": ("copper", "bronze"),
    "transparent": ("clear", "transparent", "translucent"),
    "natural": ("natural", "white", "clear"),
}


def _base_material(m: str | None) -> str:
    m = (m or "").upper().strip()
    m = MATERIAL_ALIASES.get(m, m)
    return MATERIAL_ALIASES.get(re.split(r"[-/ ]", m)[0], re.split(r"[-/ ]", m)[0])


def suggestion_cost(g: DumpGroup, material: str | None, name: str | None, color: str | None,
                    used: dict[str, list[int]], written: dict[str, dict]) -> float:
    want_mat = (material or "").upper().strip()
    have_mat = (g.material or "").upper()
    if have_mat == want_mat or have_mat == MATERIAL_ALIASES.get(want_mat):
        cost = 0.0
    elif _base_material(have_mat) == _base_material(want_mat):
        cost = 150.0
    else:
        cost = 500.0
    text = f" {(name or '').lower()} {(material or '').lower()} "
    wanted: set[str] = set()
    for kw, words in FINISHES.items():
        if re.search(rf"[\s\-/+]{re.escape(kw)}[\s\-/+]", text):
            wanted.update(words)
    type_words = set(re.split(r"[\s\-+]+", (g.type_name or "").lower()))
    have_special = type_words & SPECIAL_TYPES
    if wanted:
        cost += 0 if wanted & type_words else 60
        cost += 30 * len(have_special - wanted)
    else:
        cost += 40 * len(have_special)
    cost += color_distance(g.color_hex, color) if color else 0
    words = set(re.findall(r"[a-z]+", (name or "").lower()))
    families = [COLOR_WORDS[w] for w in words if w in COLOR_WORDS]
    if families:
        cname = (g.color_name or "").lower()
        cost += -80 if any(any(f in cname for f in fam) for fam in families) else 20
    if "support" in (g.type_name or "").lower() and "support" not in text:
        cost += 300
    if (g.writable[0].info.get("diameter_mm") or 1.75) > 2:  # 2.85 mm filament
        cost += 400
    if g.counts(used, written)["unused"] == 0:
        cost += 25
    return cost


def group_key(e: DumpEntry) -> tuple[str, str, str]:
    color = e.color_name or (e.info["color_hex"] or "")
    return (e.info["filament_type"] or "", e.name, color)


def is_used(d: DumpEntry, used: dict[str, list[int]]) -> bool:
    """On a spool already - by its UID or because its partner tag (same tray UUID) is."""
    return bool(used.get(d.uid) or (d.tray_uuid and used.get(d.tray_uuid)))


def written_info(d: DumpEntry, written: dict[str, dict]) -> dict | None:
    return written.get(d.uid) or (written.get(d.tray_uuid) if d.tray_uuid else None)


def rotation_order(
    group: DumpGroup, used: dict[str, list[int]], written: dict[str, dict], skip: set[str] | None = None
) -> list[DumpEntry]:
    """Writable dumps of a filament variant in the order rotation hands them out.

    A dump counts as taken when it or its partner tag (same tray UUID = other side of the same
    real spool) is on a spool or was written. Order: untaken dumps that have a partner (so both
    sides of the new spool can get a real pair) -> other untaken dumps -> written before but not on
    a spool (least recently written first) -> on a spool. Ties are broken by UID so it's stable.
    """
    skip = {u.upper() for u in (skip or set())}

    def rank(d: DumpEntry):
        w = written_info(d, written)
        return (is_used(d, used), w is not None, (w or {}).get("time", 0), not group.has_partner(d), d.uid)

    return sorted((d for d in group.writable if d.uid not in skip), key=rank)


def pick_next(
    group: DumpGroup, used: dict[str, list[int]], written: dict[str, dict], skip: set[str] | None = None
) -> DumpEntry | None:
    """Rotation: the next dump to write for this filament variant (see rotation_order)."""
    order = rotation_order(group, used, written, skip)
    return order[0] if order else None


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
        self._groups: dict[str, DumpGroup] = {}
        self._group_list: list[DumpGroup] = []
        self._group_by_dump: dict[str, DumpGroup] = {}
        self._by_tray: dict[str, list[DumpEntry]] = {}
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
        """Make sure the index is fresh. Requests never wait for a periodic rescan: once an index
        exists, a stale one is refreshed in the background while the old one keeps being served."""
        if not force and self._last_scan and time.time() - self._last_scan < SCAN_INTERVAL:
            return
        if self._last_scan and not force and not wait:
            if not self.scanning:
                self._last_scan = time.time()  # don't start a second background scan meanwhile
                threading.Thread(target=self._scan, daemon=True, name="dump-rescan").start()
            return
        self._scan(wait=wait or not self._last_scan)

    def _scan(self, wait: bool = True) -> None:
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
            groups: dict[tuple, DumpGroup] = {}
            for e in ordered:
                key = group_key(e)
                g = groups.get(key)
                if g is None:
                    g = groups[key] = DumpGroup(
                        id=hashlib.sha1("|".join(key).encode()).hexdigest()[:10],
                        material=key[0],
                        type_name=key[1],
                        color_name=e.color_name,
                        color_hex=e.info["color_hex"],
                        material_id=e.info["material_id"],
                    )
                    g.search = " ".join(x for x in (key[0], key[1], e.color_name, e.info["color_hex"], e.info["material_id"]) if x).lower()
                g.dumps.append(e)
            group_list = sorted(groups.values(), key=lambda g: (g.material, g.type_name, g.color_name or g.color_hex or ""))
            for g in group_list:
                g.finalize()
            with self._lock:
                self._groups = {g.id: g for g in group_list}
                self._group_list = group_list
                self._group_by_dump = {e.id: g for g in group_list for e in g.dumps}
                by_tray: dict[str, list[DumpEntry]] = {}
                for e in ordered:
                    if e.tray_uuid:
                        by_tray.setdefault(e.tray_uuid, []).append(e)
                self._by_tray = by_tray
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

    def by_tray_uuid(self, tray_uuid: str | None) -> list[DumpEntry]:
        tu = norm_uid(tray_uuid)
        if not tu:
            return []
        self.scan()
        with self._lock:
            return list(self._by_tray.get(tu, []))

    def partner(self, entry: DumpEntry) -> DumpEntry | None:
        """The other tag of the same real spool (same tray UUID, different UID), if it was dumped too."""
        others = [e for e in self.by_tray_uuid(entry.tray_uuid) if e.uid != entry.uid and not e.problems]
        return others[0] if others else None

    def group(self, group_id: str) -> DumpGroup | None:
        self.scan()
        with self._lock:
            return self._groups.get(group_id)

    def group_of(self, entry: DumpEntry) -> DumpGroup | None:
        self.scan()
        with self._lock:
            return self._group_by_dump.get(entry.id)

    def query_groups(
        self,
        q: str = "",
        material: str = "",
        color: str | None = None,
        prefer_material: str | None = None,
        used: dict[str, list[int]] | None = None,
        written: dict[str, dict] | None = None,
        offset: int = 0,
        limit: int = 100,
        prefer_name: str | None = None,
    ) -> tuple[int, list[DumpGroup]]:
        """Filter + page the filament variants. With `color`/`prefer_material` the best variants for a
        spool come first: same material, still has unused dumps, closest color."""
        self.scan()
        used, written = used or {}, written or {}
        fq = FuzzyQuery(q)
        with self._lock:
            groups = list(self._group_list)
        scores: dict[str, float] = {}
        res = []
        for g in groups:
            if material and g.material != material:
                continue
            if fq:
                sc = fq.score(g.search + " " + " ".join(d.uid for d in g.dumps[:50]))
                if sc is None:
                    continue
                scores[g.id] = sc
            res.append(g)
        # Best text match first (typos rank below exact words), then the preference order.
        text_rank = (lambda g: -scores[g.id]) if fq else (lambda g: 0)
        if prefer_name:  # rank like suggest_groups (material, finish, color words)
            res.sort(key=lambda g: (text_rank(g), suggestion_cost(g, prefer_material, prefer_name, color, used, written)))
        elif color or prefer_material:
            pm = (prefer_material or "").upper()
            res.sort(key=lambda g: (
                text_rank(g),
                bool(pm) and g.material.upper() != pm,
                g.counts(used, written)["unused"] == 0,
                color_distance(g.color_hex, color) if color else 0,
            ))
        elif fq:
            res.sort(key=text_rank)
        return len(res), res[offset : offset + limit]

    def suggest_groups(
        self,
        material: str | None,
        name: str | None,
        color: str | None,
        used: dict[str, list[int]] | None = None,
        written: dict[str, dict] | None = None,
        limit: int = 5,
    ) -> list[DumpGroup]:
        """Tag variants that best fit a (non-Bambu) filament: same material, same finish, closest color."""
        self.scan()
        with self._lock:
            groups = [g for g in self._group_list if g.writable]
        used, written = used or {}, written or {}
        scored = sorted(groups, key=lambda g: suggestion_cost(g, material, name, color, used, written))
        return scored[:limit]

    def group_count(self) -> int:
        self.scan()
        with self._lock:
            return len(self._group_list)

    def dump_count(self) -> int:
        self.scan()
        with self._lock:
            return len(self._sorted)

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
