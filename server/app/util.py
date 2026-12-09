from __future__ import annotations

import re


def norm_uid(value: str | None) -> str | None:
    """Normalise a tag UID to upper-case hex. Returns None for empty / all-zero UIDs.

    The AMS reports `tag_uid` as 16 hex chars; for the 4-byte UIDs of MIFARE Classic
    tags the second half is zero padding, which is stripped here.
    """
    if not value:
        return None
    h = re.sub(r"[^0-9a-fA-F]", "", str(value)).upper()
    if not h or set(h) == {"0"}:
        return None
    if len(h) == 16 and h.endswith("00000000"):
        h = h[:8]
    return h


def uid_variants(uid: str | None) -> set[str]:
    """The UID plus its byte-reversed form (readers disagree on byte order)."""
    u = norm_uid(uid)
    if not u:
        return set()
    rev = "".join(reversed([u[i : i + 2] for i in range(0, len(u), 2)]))
    return {u, rev}


def norm_hex_color(value: str | None) -> str | None:
    if not value:
        return None
    h = re.sub(r"[^0-9a-fA-F]", "", str(value)).upper()
    if len(h) >= 6:
        return h[:6]
    return None


def color_distance(a: str | None, b: str | None) -> float:
    a, b = norm_hex_color(a), norm_hex_color(b)
    if not a or not b:
        return 999.0
    ra, ga, ba = (int(a[i : i + 2], 16) for i in (0, 2, 4))
    rb, gb, bb = (int(b[i : i + 2], 16) for i in (0, 2, 4))
    return ((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2) ** 0.5


# Rough densities (g/cm3) used when auto-creating filaments in Spoolman.
DENSITY = {
    "PLA": 1.24,
    "PETG": 1.27,
    "PET": 1.27,
    "ABS": 1.04,
    "ASA": 1.07,
    "TPU": 1.21,
    "PA": 1.14,
    "PAHT": 1.14,
    "PC": 1.20,
    "PVA": 1.23,
    "HIPS": 1.04,
    "PP": 0.90,
}


def density_for(material: str | None) -> float:
    if not material:
        return 1.24
    m = material.upper().split("-")[0].split(" ")[0]
    return DENSITY.get(m, 1.24)
