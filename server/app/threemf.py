"""Read per-filament usage from a sliced Bambu .3mf (Metadata/slice_info.config)."""
from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile


def parse_slice_info(xml: bytes | str) -> dict[int, list[dict]]:
    root = ET.fromstring(xml)
    plates: dict[int, list[dict]] = {}
    for n, plate in enumerate(root.iter("plate"), start=1):
        index = n
        for md in plate.findall("metadata"):
            if md.get("key") == "index":
                try:
                    index = int(md.get("value", n))
                except ValueError:
                    pass
        fils = []
        for f in plate.findall("filament"):
            try:
                used_g = float(f.get("used_g") or 0)
            except ValueError:
                used_g = 0.0
            fils.append(
                {
                    "id": int(f.get("id") or 0),
                    "type": f.get("type") or "",
                    "color": (f.get("color") or "").lstrip("#").upper()[:6],
                    "tray_info_idx": f.get("tray_info_idx") or "",
                    "used_g": used_g,
                    "used_m": float(f.get("used_m") or 0),
                }
            )
        plates[index] = fils
    return plates


def plate_from_gcode_file(gcode_file: str | None) -> int | None:
    if not gcode_file:
        return None
    m = re.search(r"plate_(\d+)\.gcode", gcode_file)
    return int(m.group(1)) if m else None


def filaments_from_3mf(data: bytes, plate: int | None) -> list[dict] | None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        try:
            xml = z.read("Metadata/slice_info.config")
        except KeyError:
            return None
    plates = parse_slice_info(xml)
    if not plates:
        return None
    if plate in plates:
        return plates[plate]
    if len(plates) == 1:
        return next(iter(plates.values()))
    return plates.get(1)
