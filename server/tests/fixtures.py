"""Synthetic Bambu-like MIFARE Classic 1K dumps for tests."""
import struct

TRAILER = bytes.fromhex("A1A2A3A4A5A6") + bytes.fromhex("87878769") + bytes.fromhex("B1B2B3B4B5B6")


def pad(b: bytes) -> bytes:
    return b.ljust(16, b"\0")


def make_blocks(uid=bytes.fromhex("1A2B3C4D"), material="PLA", detailed="PLA Basic", rgba="FF6A13FF", weight=1000,
                tray_uuid=None):
    """tray_uuid: both tags of a real spool share it; by default every fake tag gets its own."""
    blocks = [bytes(16)] * 64
    bcc = uid[0] ^ uid[1] ^ uid[2] ^ uid[3]
    blocks[0] = pad(uid + bytes([bcc, 0x08, 0x04, 0x00]) + b"\x62\x63\x64\x65\x66\x67\x68\x69")
    blocks[1] = pad(b"A00-K0\0\0GFA00")
    blocks[2] = pad(material.encode())
    blocks[4] = pad(detailed.encode())
    blocks[5] = pad(bytes.fromhex(rgba) + struct.pack("<H", weight) + b"\0\0" + struct.pack("<f", 1.75))
    blocks[6] = pad(struct.pack("<HHHHHH", 55, 8, 1, 35, 230, 190))
    blocks[9] = tray_uuid if tray_uuid is not None else uid * 4
    blocks[12] = pad(b"2024_05_01_12_00")
    blocks[14] = pad(b"\0\0\0\0" + struct.pack("<H", 330))
    for s in range(16):
        blocks[s * 4 + 3] = TRAILER
    return blocks


def make_bin(**kw) -> bytes:
    return b"".join(make_blocks(**kw))
