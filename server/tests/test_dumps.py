import json

import pytest

from app.dumps import (
    DumpError,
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
    assert entries[0].path.endswith(".bin") and len(entries[0].files) == 2
    assert "broken.json" in lib.errors
    assert lib.by_uid("4D3C2B1A")[0].id == entries[0].id  # byte-reversed lookup

    e = lib.save_upload("../../evil name.bin", make_bin(uid=bytes.fromhex("01020304"), rgba="000000FF"))
    assert e.uid == "01020304" and e.path.startswith("uploads/")
    assert len(lib.list()) == 2
    with pytest.raises(DumpError):
        lib.save_upload("x.bin", b"garbage")
