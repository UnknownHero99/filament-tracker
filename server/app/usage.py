"""Turn a finished print into grams per AMS slot (pure functions, unit tested)."""
from __future__ import annotations

from .util import color_distance


def match_filament(fil: dict, job_slots: dict[str, dict]) -> str | None:
    """Pick the slot that most likely fed a filament from the slicer's list."""
    if not job_slots:
        return None

    def score(key: str) -> float:
        info = job_slots[key]
        s = 0.0
        if (info.get("tray_type") or "").upper() == (fil.get("type") or "").upper():
            s += 1000
        if fil.get("tray_info_idx") and info.get("info_idx") == fil["tray_info_idx"]:
            s += 500
        s -= color_distance(info.get("color"), fil.get("color"))
        return s

    return max(job_slots, key=score)


def _remain_delta(info: dict, current_remain: int | None) -> float | None:
    start, weight = info.get("remain_start"), info.get("tray_weight")
    if start is None or current_remain is None or not weight or current_remain > start:
        return None
    return (start - current_remain) / 100 * weight


def compute_usage(
    job_slots: dict[str, dict],
    filaments: list[dict] | None,
    current_remain: dict[str, int | None],
    factor: float,
    mapping: list[str | None] | None = None,
) -> tuple[list[dict], list[dict], str]:
    """Returns (items per slot, unattributed filaments, source)."""
    grams: dict[str, float] = {}
    unattributed: list[dict] = []

    if filaments:
        source = "3mf"
        used = [f for f in filaments if f.get("used_g", 0) > 0]
        for f in used:
            g = f["used_g"] * factor
            # One filament but the AMS switched slots (auto refill): split by remaining-% drop.
            if len(used) == 1 and len(job_slots) > 1:
                deltas = {k: _remain_delta(i, current_remain.get(k)) for k, i in job_slots.items()}
                if all(d is not None for d in deltas.values()) and sum(deltas.values()) > 0:
                    total = sum(deltas.values())
                    for k, d in deltas.items():
                        grams[k] = grams.get(k, 0) + g * d / total
                    continue
            # The printer's own filament -> slot map is exact; fall back to matching type and color.
            idx = (f.get("id") or 0) - 1
            key = mapping[idx] if mapping and 0 <= idx < len(mapping) and mapping[idx] in job_slots else None
            key = key or match_filament(f, job_slots)
            if key is None:
                unattributed.append({"type": f.get("type"), "color": f.get("color"), "grams": round(g, 2)})
                continue
            grams[key] = grams.get(key, 0) + g
    else:
        source = "remain"
        for key, info in job_slots.items():
            d = _remain_delta(info, current_remain.get(key))
            if d:
                grams[key] = d

    items = [
        {
            "slot": key,
            "label": job_slots[key].get("label", key),
            "spool_id": job_slots[key].get("spool_id"),
            "grams": round(g, 2),
        }
        for key, g in grams.items()
        if g > 0
    ]
    return items, unattributed, source
