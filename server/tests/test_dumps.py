import json

import pytest

from app.dumps import (
    DumpError,
    path_meta,
    DumpLibrary,
    access_bits_valid,
    apply_key_file,
    decode_bambu,
    parse_dump,
    to_mct,
    validate,
)
from tests.fixtures import make_bin, make_blocks


def test_bin_roundtrip_and_decode():
    blocks = parse_dump(make_bin(), "x.bin")
    assert validate(blocks) == []
    info = decode_bambu(blocks)
    assert info["filament_type"] == "PLA"
    assert info["detailed_type"] == "PLA Basic"
    assert info["material_id"] == "GFA00"
    assert info["variant_id"] == "A00-K0"
    assert info["color_hex"] == "FF6A13"
    assert info["spool_weight_g"] == 1000
    assert info["diameter_mm"] == 1.75
    assert info["hotend_max_c"] == 230
    assert info["length_m"] == 330
    assert info["is_bambu"]


def test_other_formats_match_bin():
    blocks = make_blocks()
    mct = to_mct(blocks).encode()
    assert parse_dump(mct, "a.mct") == blocks
    eml = "\n".join(b.hex() for b in blocks).encode()
    assert parse_dump(eml, "a.eml") == blocks
    pm3 = json.dumps({"Created": "proxmark3", "blocks": {str(i): b.hex().upper() for i, b in enumerate(blocks)}})
    assert parse_dump(pm3.encode(), "a.json") == blocks
    flip = "Filetype: Flipper NFC device\nMifare Classic type: 1K\n" + "\n".join(
        f"Block {i}: " + " ".join(f"{x:02X}" for x in b) for i, b in enumerate(blocks)
    )
    assert parse_dump(flip.encode(), "a.nfc") == blocks


def test_flipper_unknown_bytes_and_4k():
    blocks = make_blocks()
    lines = [f"Block {i}: " + " ".join(f"{x:02X}" for x in b) for i, b in enumerate(blocks)]
    lines[7] = "Block 7: ?? ?? ?? ?? ?? ?? FF 07 80 69 ?? ?? ?? ?? ?? ??"
    parsed = parse_dump("\n".join(lines).encode(), "a.nfc")
    assert parsed[7] is None
    assert any("incomplete" in p for p in validate(parsed))
    with pytest.raises(DumpError):
        parse_dump(b"Mifare Classic type: 4K\nBlock 0: 00", "a.nfc")


def test_wrong_size_rejected():
    with pytest.raises(DumpError):
        parse_dump(b"\0" * 192, "key.bin")


def test_access_bits():
    assert access_bits_valid(bytes.fromhex("FFFFFFFFFFFFFF078069FFFFFFFFFFFF"))
    assert access_bits_valid(bytes.fromhex("A1A2A3A4A5A687878769B1B2B3B4B5B6"))
    assert not access_bits_valid(bytes.fromhex("FFFFFFFFFFFFFFFFFF69FFFFFFFFFFFF"))


def test_validate_catches_dangerous_dumps():
    blocks = make_blocks()
    bad_bcc = list(blocks)
    bad_bcc[0] = bytes([blocks[0][0] ^ 1]) + blocks[0][1:]
    assert any("BCC" in p for p in validate(bad_bcc))
    bad_ac = list(blocks)
    bad_ac[7] = blocks[7][:6] + b"\xFF\xFF\xFF" + blocks[7][9:]
    assert any("access bits" in p for p in validate(bad_ac))


def test_key_file_fills_missing_keys():
    blocks = make_blocks()
    nokeys = [b if i % 4 != 3 else bytes(6) + b[6:10] + bytes(6) for i, b in enumerate(blocks)]
    assert any("no key A" in p for p in validate(nokeys))
    keys = bytes.fromhex("A1A2A3A4A5A6") * 16 + bytes.fromhex("B1B2B3B4B5B6") * 16
    assert apply_key_file(nokeys, keys) == blocks


def test_library_scan_dedupes_and_uploads(tmp_path):
    (tmp_path / "PLA" / "Orange").mkdir(parents=True)
    (tmp_path / "PLA" / "Orange" / "hf-mf-1A2B3C4D-dump.bin").write_bytes(make_bin())
    pm3 = {"blocks": {str(i): b.hex() for i, b in enumerate(make_blocks())}}
    (tmp_path / "PLA" / "Orange" / "hf-mf-1A2B3C4D-dump.json").write_text(json.dumps(pm3))
    (tmp_path / "PLA" / "Orange" / "hf-mf-1A2B3C4D-key.bin").write_bytes(b"\0" * 192)
    (tmp_path / "broken.json").write_text("{nope")
    lib = DumpLibrary(str(tmp_path))
    entries = lib.list()
    assert len(entries) == 1
    assert entries[0].path.endswith(".bin") and entries[0].files == [entries[0].path]  # .json twin skipped
    assert "broken.json" in lib.errors
    assert lib.by_uid("4D3C2B1A")[0].id == entries[0].id  # byte-reversed lookup

    e = lib.save_upload("../../evil name.bin", make_bin(uid=bytes.fromhex("01020304"), rgba="000000FF"))
    assert e.uid == "01020304" and e.path.startswith("uploads/")
    assert len(lib.list()) == 2
    with pytest.raises(DumpError):
        lib.save_upload("x.bin", b"garbage")


def test_library_layout_color_names_and_query(tmp_path):
    root = tmp_path / "bambu-library"
    tags = [("PLA", "PLA Basic", "Black", "11111111", "000000FF"), ("PLA", "PLA Basic", "Orange", "22222222", "FF6A13FF"),
            ("PLA", "PLA Matte", "Ivory White", "33333333", "FFFFF0FF"), ("PETG", "PETG HF", "Blue", "44444444", "2850E0FF")]
    for mat, typ, color, uid, rgba in tags:
        d = root / mat / typ / color / uid
        d.mkdir(parents=True)
        b = make_bin(uid=bytes.fromhex(uid), material=mat, detailed=typ, rgba=rgba)
        (d / f"hf-mf-{uid}-dump.bin").write_bytes(b)
        (d / f"hf-mf-{uid}.nfc").write_text("garbage that must not even be parsed")
        (d / f"hf-mf-{uid}-key.bin").write_bytes(b"\0" * 192)
    lib = DumpLibrary(str(tmp_path))
    entries = lib.list()
    assert len(entries) == 4 and not lib.errors
    assert {e.color_name for e in entries} == {"Black", "Orange", "Ivory White", "Blue"}
    assert path_meta("PLA/PLA Basic/Black/11111111/x.bin", "11111111") == ("PLA Basic", "Black")
    assert path_meta("uploads/x.bin", "11111111") == (None, None)

    assert lib.query(q="ivory")[0] == 1
    assert lib.query(q="pla black")[1][0].uid == "11111111"
    assert lib.query(material="PETG")[0] == 1
    total, page = lib.query(limit=2)
    assert total == 4 and len(page) == 2
    # Best match for an orange PLA spool: orange first; a dump already on a spool drops back.
    _, page = lib.query(prefer_material="PLA", color="FF7010")
    assert page[0].uid == "22222222"
    assert page[-1].info["filament_type"] == "PETG"
    _, page = lib.query(prefer_material="PLA", color="FF7010", used={"22222222": [5]})
    assert page[0].uid != "22222222"
    assert lib.by_uid("11111111")[0].color_name == "Black"
    assert lib.materials() == ["PETG", "PLA"]


def _library(tmp_path, tags):
    for mat, typ, color, uid, rgba in tags:
        d = tmp_path / "bambu-library" / mat / typ / color / uid
        d.mkdir(parents=True)
        (d / f"hf-mf-{uid}-dump.bin").write_bytes(make_bin(uid=bytes.fromhex(uid), material=mat, detailed=typ, rgba=rgba))
    return DumpLibrary(str(tmp_path))


def test_groups_by_material_type_color(tmp_path):
    lib = _library(tmp_path, [
        ("PLA", "PLA Basic", "Black", "11111111", "000000FF"),
        ("PLA", "PLA Basic", "Black", "22222222", "000000FF"),
        ("PLA", "PLA Basic", "Black", "33333333", "000000FF"),
        ("PLA", "PLA Basic", "Orange", "44444444", "FF6A13FF"),
        ("PETG", "PETG HF", "Black", "55555555", "000000FF"),
    ])
    total, groups = lib.query_groups()
    assert total == 3 and lib.group_count() == 3
    black = next(g for g in groups if g.label == "PLA Basic · Black")
    assert len(black.dumps) == 3 and black.material == "PLA"
    assert lib.query_groups(q="black")[0] == 2
    assert lib.query_groups(q="4444")[1][0].label == "PLA Basic · Orange"  # UID search finds the group
    assert lib.query_groups(material="PETG")[0] == 1
    assert lib.group_of(black.dumps[0]) is black
    assert black.counts({"11111111": [3]}, {"22222222": {"time": 1}}) == {"dumps": 3, "writable": 3, "pairs": 0, "on_spools": 1, "unused": 1}

    # Best variants for a black PLA spool: PLA Basic Black first, PETG last.
    _, ranked = lib.query_groups(prefer_material="PLA", color="101010")
    assert ranked[0].label == "PLA Basic · Black" and ranked[-1].material == "PETG"
    # ...unless every black PLA dump is already used: then the variant with free dumps wins.
    used_all = {u: [1] for u in ("11111111", "22222222", "33333333")}
    _, ranked = lib.query_groups(prefer_material="PLA", color="101010", used=used_all)
    assert ranked[0].label == "PLA Basic · Orange"


def test_rotation_prefers_fresh_then_least_recently_written(tmp_path):
    from app.dumps import pick_next

    lib = _library(tmp_path, [("PLA", "PLA Basic", "Black", u, "000000FF") for u in ("11111111", "22222222", "33333333")])
    g = lib.query_groups()[1][0]
    used, written = {}, {}
    order = []
    for t in range(3):  # write three tags in a row: three different dumps
        d = pick_next(g, used, written)
        order.append(d.uid)
        written[d.uid] = {"time": 100 + t}
    assert sorted(order) == ["11111111", "22222222", "33333333"] and len(set(order)) == 3
    # All written once: next is the least recently written that isn't on a spool.
    used = {order[0]: [7]}
    assert pick_next(g, used, written).uid == order[1]
    assert pick_next(g, used, written, skip={order[1]}).uid == order[2]
    assert pick_next(g, used, written, skip=set(order)) is None


def test_pairs_tray_uuid_and_pair_aware_rotation(tmp_path):
    from app.dumps import is_used, pick_next, written_info

    t1, t3 = bytes.fromhex("A1" * 16), bytes.fromhex("C3" * 16)
    root = tmp_path / "bambu-library" / "PLA" / "PLA Basic" / "Black"
    tags = [("10000001", t1), ("10000002", t1), ("20000000", None), ("30000001", t3), ("30000002", t3)]
    for uid, tu in tags:
        d = root / uid
        d.mkdir(parents=True)
        (d / f"hf-mf-{uid}-dump.bin").write_bytes(make_bin(uid=bytes.fromhex(uid), rgba="000000FF", tray_uuid=tu))
    lib = DumpLibrary(str(tmp_path))
    g = lib.query_groups()[1][0]
    a1 = lib.by_uid("10000001")[0]
    assert a1.tray_uuid == "A1" * 16
    assert lib.partner(a1).uid == "10000002"
    assert lib.partner(lib.by_uid("20000000")[0]) is None
    assert g.counts({}, {})["pairs"] == 2

    # Fresh library: a dump with a partner first, so both sides get a real pair.
    first = pick_next(g, {}, {})
    assert first.uid == "10000001"
    # Both tags of that spool written -> its whole pair is taken, next comes from the other pair.
    written = {"10000001": {"time": 1, "tray_uuid": "A1" * 16}, "10000002": {"time": 2, "tray_uuid": "A1" * 16},
               "A1" * 16: {"time": 2}}
    assert written_info(lib.by_uid("10000002")[0], written)
    assert pick_next(g, {}, written).uid == "30000001"
    # A spool carrying one half of pair 3 (by tray UUID) takes the other half too.
    used = {"C3" * 16: [9]}
    assert is_used(lib.by_uid("30000002")[0], used)
    assert pick_next(g, used, written).uid == "20000000"
    assert g.counts(used, written)["unused"] == 1


def test_env_printer_and_written_import(tmp_path, monkeypatch):
    from app.config import load_config
    from app.state import StateStore

    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    for k, v in {"PRINTER_NAME": "P1S", "PRINTER_HOST": "192.168.1.5", "PRINTER_SERIAL": "01P00A1", "PRINTER_ACCESS_CODE": "1234"}.items():
        monkeypatch.setenv(k, v)
    cfg = load_config()
    assert [(p.name, p.host, p.serial, p.access_code) for p in cfg.printers] == [("P1S", "192.168.1.5", "01P00A1", "1234")]
    monkeypatch.setenv("PRINTER_ACCESS_CODE", "")
    assert load_config().printers == []  # incomplete env -> no printer

    st = StateStore(str(tmp_path))
    st.mark_written("AAAA0001", "d1", None)
    old = st.written()["AAAA0001"]["time"]
    n = st.import_written({"AAAA0001": {"time": old - 10, "dump_id": "stale"}, "BBBB0002": {"time": 5, "dump_id": "d2"}})
    assert n == 1 and st.written()["AAAA0001"]["dump_id"] == "d1" and st.written()["BBBB0002"]["dump_id"] == "d2"


def test_suggest_tags_for_other_brand_filament(tmp_path):
    lib = _library(tmp_path, [
        ("PLA", "PLA Basic", "Black", "10000001", "000000FF"),
        ("PLA", "PLA Basic", "Jade White", "10000002", "FFFFFFFF"),
        ("PLA", "PLA Matte", "Charcoal", "10000003", "000000FF"),
        ("PLA", "PLA Matte", "Dark Chocolate", "10000004", "4D3324FF"),
        ("PLA", "PLA Silk", "Gold", "10000005", "F4A925FF"),
        ("PLA", "PLA Wood", "Classic Birch", "10000006", "918669FF"),
        ("PETG", "PETG HF", "Blue", "10000007", "0A2CA5FF"),
    ])
    best = lambda mat, name, color: lib.suggest_groups(mat, name, color, limit=1)[0].label  # noqa: E731
    # Color word in the name beats an off swatch color; finish (matte) is matched.
    assert best("PLA", "PLA Matte Black", "43443F") == "PLA Matte · Charcoal"
    assert best("PLA", "PLA Black", "43443F") == "PLA Basic · Black"
    assert best("PLA", "PLA White", "EEE8E1") == "PLA Basic · Jade White"
    assert best("PLA", "PLA Silk Pure gold", "A8791A") == "PLA Silk · Gold"
    assert best("PLA+WOOD", "Classic Birch", "918669") == "PLA Wood · Classic Birch"
    # Materials the library lacks fall back to the closest one.
    assert best("PCTG", "PCTG Blue", "1F4E9A") == "PETG HF · Blue"


def test_fuzzy_search():
    from app.util import FuzzyQuery

    assert FuzzyQuery("mate blak").score("ANYCUBIC Matte Black PLA") is not None
    assert FuzzyQuery("trcek silk").score("Plastika Trček PLA Silk Copper") is not None
    assert FuzzyQuery("pla+").score("eSun Bone White PLA+") is not None
    assert FuzzyQuery("petg").score("PLA Matte Black") is None
    # Exact words rank above typos.
    q = FuzzyQuery("black")
    assert q.score("Matte Black") > FuzzyQuery("blakc").score("Matte Black")


def test_fuzzy_group_search(tmp_path):
    lib = _library(tmp_path, [
        ("PLA", "PLA Matte", "Charcoal", "10000003", "000000FF"),
        ("PETG", "PETG HF", "Green", "10000007", "00AE42FF"),
    ])
    assert [g.label for g in lib.query_groups(q="charcol")[1]] == ["PLA Matte · Charcoal"]
    assert [g.label for g in lib.query_groups(q="petg gren")[1]] == ["PETG HF · Green"]
