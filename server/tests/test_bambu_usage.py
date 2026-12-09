import io
import zipfile

from app.bambu import active_slot, deep_merge, extract_slots, slot_signature
from app.threemf import filaments_from_3mf, plate_from_gcode_file
from app.usage import compute_usage
from app.util import norm_uid, uid_variants


def tray(i, **kw):
    t = {"id": str(i), "tray_type": "PLA", "tray_sub_brands": "PLA Basic", "tray_color": "FF6A13FF",
         "remain": 80, "tray_weight": "1000", "tag_uid": "1A2B3C4D00000000",
         "tray_uuid": "00112233445566778899AABBCCDDEEFF", "tray_info_idx": "GFA00"}
    t.update(kw)
    return t


def test_uid_normalisation():
    assert norm_uid("1A2B3C4D00000000") == "1A2B3C4D"
    assert norm_uid("0000000000000000") is None
    assert uid_variants("1a2b3c4d") == {"1A2B3C4D", "4D3C2B1A"}


def test_merge_partial_reports_and_empty_tray():
    state = {}
    deep_merge(state, {"ams": {"ams": [{"id": "0", "tray": [tray(0), tray(1, tray_color="000000FF")]}], "tray_now": "1"},
                       "gcode_state": "IDLE"})
    deep_merge(state, {"ams": {"ams": [{"id": "0", "tray": [{"id": "0", "remain": 50}]}]}, "mc_percent": 3})
    slots = {s["key"]: s for s in extract_slots(state)}
    assert slots["0-0"]["remain"] == 50 and slots["0-0"]["color"] == "FF6A13"
    assert slots["0-1"]["label"] == "A2" and slots["0-1"]["tag_uid"] == "1A2B3C4D"
    assert active_slot(state) == "0-1"
    sig = slot_signature(slots["0-0"])
    deep_merge(state, {"ams": {"ams": [{"id": "0", "tray": [{"id": "0", "remain": 40}]}]}})
    assert slot_signature({s["key"]: s for s in extract_slots(state)}["0-0"]) == sig  # remain doesn't change identity
    deep_merge(state, {"ams": {"ams": [{"id": "0", "tray": [{"id": "0"}]}]}})
    assert not {s["key"]: s for s in extract_slots(state)}["0-0"]["present"]


def test_external_and_tray_now():
    state = {"vt_tray": {"id": "254", "tray_type": "PETG", "tray_color": "FFFFFFFF"}, "ams": {"tray_now": "254"}}
    assert extract_slots(state)[0]["key"] == "ext"
    assert active_slot(state) == "ext"
    assert active_slot({"ams": {"tray_now": "255"}}) is None
    assert active_slot({"ams": {"tray_now": "6"}}) == "1-2"


SLICE_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <filament id="1" tray_info_idx="GFA00" type="PLA" color="#FF6A13" used_m="3.1" used_g="9.5"/>
  </plate>
  <plate>
    <metadata key="index" value="2"/>
    <filament id="1" tray_info_idx="GFA00" type="PLA" color="#FF6A13" used_m="1" used_g="20"/>
    <filament id="3" tray_info_idx="GFG00" type="PETG" color="#000000" used_m="1" used_g="5"/>
    <filament id="4" tray_info_idx="GFG00" type="PETG" color="#FFFFFF" used_m="0" used_g="0"/>
  </plate>
</config>"""


def make_3mf():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Metadata/slice_info.config", SLICE_INFO)
    return buf.getvalue()


def test_3mf_plates():
    assert plate_from_gcode_file("/data/Metadata/plate_2.gcode") == 2
    assert plate_from_gcode_file("foo.gcode.3mf") is None
    assert filaments_from_3mf(make_3mf(), 2)[1]["used_g"] == 5
    assert filaments_from_3mf(make_3mf(), None)[0]["used_g"] == 9.5


def job_slot(label, tray_type, color, remain=None, spool_id=None, info_idx=""):
    return {"label": label, "tray_type": tray_type, "color": color, "info_idx": info_idx,
            "remain_start": remain, "tray_weight": 1000, "spool_id": spool_id}


def test_usage_multi_filament_matches_by_type_and_color():
    fils = filaments_from_3mf(make_3mf(), 2)
    slots = {"0-0": job_slot("A1", "PLA", "FF6A13", spool_id=1), "0-2": job_slot("A3", "PETG", "111111", spool_id=2),
             "0-3": job_slot("A4", "PETG", "FFFFFF", spool_id=3)}
    items, unattributed, source = compute_usage(slots, fils, {}, 1.0)
    assert source == "3mf" and not unattributed
    assert {i["slot"]: i["grams"] for i in items} == {"0-0": 20, "0-2": 5}


def test_usage_failed_print_is_scaled():
    fils = filaments_from_3mf(make_3mf(), 1)
    items, _, _ = compute_usage({"0-0": job_slot("A1", "PLA", "FF6A13", spool_id=1)}, fils, {}, 0.5)
    assert items[0]["grams"] == 4.75


def test_usage_auto_refill_split_by_remain():
    fils = filaments_from_3mf(make_3mf(), 1)
    slots = {"0-0": job_slot("A1", "PLA", "FF6A13", remain=2), "0-1": job_slot("A2", "PLA", "FF6A13", remain=50)}
    items, _, _ = compute_usage(slots, fils, {"0-0": 0, "0-1": 48}, 1.0)
    g = {i["slot"]: i["grams"] for i in items}
    assert g == {"0-0": 4.75, "0-1": 4.75}


def test_usage_remain_fallback():
    slots = {"0-0": job_slot("A1", "PLA", "FF6A13", remain=80, spool_id=1), "0-1": job_slot("A2", "PLA", "000000")}
    items, _, source = compute_usage(slots, None, {"0-0": 77, "0-1": None}, 1.0)
    assert source == "remain"
    assert items == [{"slot": "0-0", "label": "A1", "spool_id": 1, "grams": 30.0}]


def test_history_update_by_id_and_legacy_time(tmp_path):
    from app.state import StateStore

    store = StateStore(str(tmp_path))
    store.add_history({"id": "abc", "time": 1.5, "items": []})
    store.add_history({"time": 2.5, "items": []})  # recorded before entries had ids
    assert store.update_history("abc", lambda h: h["items"].append({"grams": 3}))["items"] == [{"grams": 3}]
    assert store.update_history("t2.5", lambda h: h["items"].append({"grams": 1}))["items"] == [{"grams": 1}]
    assert store.update_history("nope", lambda h: None) is None
    # persisted
    assert StateStore(str(tmp_path)).history()[1]["items"] == [{"grams": 3}]


def test_fetch_3mf_reports_why():
    from app.ftps import fetch_3mf

    data, why = fetch_3mf("127.0.0.1", "x", "/data/Metadata/plate_1.gcode", "job")
    assert data is None and "couldn't download" in why


def test_slot_codes_and_multi_nozzle_state():
    from app.bambu import EXTERNAL_SLOT, active_slot, job_mapping, slot_from_code

    assert slot_from_code(2) == "0-2" and slot_from_code(5) == "1-1"
    assert slot_from_code(254) == EXTERNAL_SLOT and slot_from_code(255) is None
    assert slot_from_code(128) == "128-0"  # AMS HT on older printers
    assert slot_from_code(0x0102) == "1-2"  # multi-nozzle encoding: AMS 1, tray 2
    assert slot_from_code(0xFF00) is None and slot_from_code(0xFEFF) == EXTERNAL_SLOT
    assert slot_from_code(0x8000) == "128-0"
    # X2D: tray_now stays 255; the printing nozzle reports its slot in device.extruder.info[].snow
    x2d = {"ams": {"tray_now": "255"},
           "device": {"extruder": {"info": [{"id": 0, "snow": 0x0002}, {"id": 1, "snow": 0xFF00}]}},
           "mapping": [2, 65535]}
    assert active_slot(x2d) == "0-2"
    assert job_mapping(x2d) == ["0-2", None]
    assert active_slot({"ams": {"tray_now": "6"}}) == "1-2"


def test_usage_uses_printer_mapping_over_color_match():
    from app.usage import compute_usage

    slots = {"0-0": {"tray_type": "PLA", "color": "FFFFFF", "spool_id": 1},
             "0-1": {"tray_type": "PLA", "color": "FFFFFF", "spool_id": 2}}
    fils = [{"id": 1, "type": "PLA", "color": "FFFFFF", "used_g": 5.0}]
    items, _, _ = compute_usage(slots, fils, {}, 1.0, ["0-1"])
    assert [(i["slot"], i["grams"]) for i in items] == [("0-1", 5.0)]
