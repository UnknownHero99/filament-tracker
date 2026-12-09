"""Runs the tracker against a real (throwaway!) Spoolman instance.

    docker run -d --rm --name spoolman-test -p 17912:8000 ghcr.io/donkie/spoolman:latest
    SPOOLMAN_TEST_URL=http://localhost:17912 pytest tests/test_integration_spoolman.py
"""
import copy
import os

import pytest

from app.bambu import deep_merge
from app.config import Config, PrinterConfig
from app.dumps import DumpLibrary
from app.spoolman import Spoolman, extra_value
from app.state import StateStore
from app.tracker import Tracker
from tests.fixtures import make_bin

URL = os.environ.get("SPOOLMAN_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="SPOOLMAN_TEST_URL not set")

SERIAL = "01PTEST"


class StubClient:
    def __init__(self):
        self.state = {}
        self.connected = True
        self.last_error = None
        self.last_update = None

    def snapshot(self):
        return copy.deepcopy(self.state)


def tray(i, **kw):
    t = {"id": str(i), "tray_type": "PLA", "tray_sub_brands": "PLA Matte", "tray_color": "112233FF",
         "remain": 100, "tray_weight": "1000", "tag_uid": "0000000000000000",
         "tray_uuid": "00000000000000000000000000000000", "tray_info_idx": "GFA01"}
    t.update(kw)
    return t


@pytest.fixture
def env(tmp_path):
    global CLONE_UID
    CLONE_UID = os.urandom(4).hex().upper()
    sm = Spoolman(URL)
    sm.ensure_fields()
    dumps_dir = tmp_path / "dumps"
    dumps_dir.mkdir()
    (dumps_dir / "clone.bin").write_bytes(make_bin(uid=bytes.fromhex(CLONE_UID)))
    p = PrinterConfig(name="P1S", host="127.0.0.1", serial=SERIAL, access_code="x")
    cfg = Config(printers=[p], fetch_3mf=False, data_dir=str(tmp_path / "data"))
    tr = Tracker(cfg, sm, StateStore(cfg.data_dir), DumpLibrary(str(dumps_dir)))
    client = StubClient()
    tr.clients[SERIAL] = client

    def push(report):
        deep_merge(client.state, report)
        tr.process(p, client.snapshot())

    return sm, tr, push


def test_full_flow(env):
    sm, tr, push = env
    genuine_uid = os.urandom(4).hex().upper()

    # 1. Genuine Bambu spool in A1 -> auto-created in Spoolman.
    push({"gcode_state": "IDLE", "ams": {"tray_now": "255", "ams": [{"id": "0", "tray": [
        tray(0, tag_uid=genuine_uid + "00000000", tray_uuid=os.urandom(16).hex().upper()), {"id": "1"}]}]}})
    a1 = tr.store.slots(SERIAL)["0-0"]
    assert a1["status"] == "created"
    created = sm.get_spool(a1["spool_id"])
    assert created["location"] == "P1S A1"
    assert extra_value(created, "tag_uid") == genuine_uid
    assert created["filament"]["vendor"]["name"] == "Bambu Lab"
    assert created["filament"]["color_hex"].upper() == "112233"

    # Same state again: no duplicate spool.
    push({"ams": {"ams": [{"id": "0", "tray": [{"id": "0", "remain": 99}]}]}})
    assert tr.store.slots(SERIAL)["0-0"]["spool_id"] == created["id"]
    assert extra_value(created, "tray_uuid")

    # Spool turned around: the AMS reads the tag on the other side (other UID, same tray UUID).
    n_spools = len(sm.spools(force=True))
    push({"ams": {"ams": [{"id": "0", "tray": [{"id": "0"}]}]}})
    push({"ams": {"ams": [{"id": "0", "tray": [tray(0, tag_uid=os.urandom(4).hex().upper() + "00000000",
                                                    tray_uuid=extra_value(created, "tray_uuid"))]}]}})
    a1 = tr.store.slots(SERIAL)["0-0"]
    assert a1["status"] == "auto" and a1["spool_id"] == created["id"]
    assert len(sm.spools(force=True)) == n_spools  # no duplicate created

    # 2. Third-party spool with a cloned tag in A2 -> pending, then assigned manually.
    vendor = sm._req("POST", "/vendor", json={"name": "Test Vendor"})
    fil = sm._req("POST", "/filament", json={"name": "Generic PLA", "vendor_id": vendor["id"], "material": "PLA",
                                             "density": 1.24, "diameter": 1.75, "color_hex": "112233"})
    spool = sm.create_spool(fil["id"], initial_weight=1000, location="Shelf 2")
    push({"ams": {"ams": [{"id": "0", "tray": [tray(1, tag_uid=CLONE_UID + "00000000", remain=90)]}]}})
    a2 = tr.store.slots(SERIAL)["0-1"]
    assert a2["status"] == "pending" and "Copied tag" in a2["reason"]
    assert spool["id"] in a2["candidates"]

    tr.assign(SERIAL, "0-1", spool["id"])
    s = sm.get_spool(spool["id"])
    assert s["location"] == "P1S A2"
    assert extra_value(s, "home_location") == "Shelf 2"
    assert extra_value(s, "tag_uid") == CLONE_UID

    # 3. Print using A2; usage from AMS remain % (3mf fetch disabled): 90 -> 85 % of 1000 g.
    push({"gcode_state": "RUNNING", "subtask_name": "benchy", "task_id": "42", "mc_percent": 1, "ams": {"tray_now": "1"}})
    assert "0-1" in tr.store.job(SERIAL)["slots"]
    push({"mc_percent": 100, "ams": {"ams": [{"id": "0", "tray": [{"id": "1", "remain": 85}]}]}})
    push({"gcode_state": "FINISH"})
    assert tr.store.job(SERIAL) is None
    hist = tr.store.history()[0]
    assert hist["source"] == "remain" and hist["items"][0]["grams"] == 50
    assert sm.get_spool(spool["id"])["used_weight"] == pytest.approx(50)

    # 4. Spool taken out -> back to its home location.
    push({"ams": {"ams": [{"id": "0", "tray": [{"id": "1"}]}]}})
    assert sm.get_spool(spool["id"])["location"] == "Shelf 2"
    assert "0-1" not in tr.store.slots(SERIAL)

    # 5. Put it into A3 -> recognised by its (now linked) tag.
    push({"ams": {"ams": [{"id": "0", "tray": [{"id": "0"}, {"id": "1"}, tray(2, tag_uid=CLONE_UID + "00000000")]}]}})
    a3 = tr.store.slots(SERIAL)["0-2"]
    assert a3["status"] == "auto" and a3["spool_id"] == spool["id"]
    assert sm.get_spool(spool["id"])["location"] == "P1S A3"
    assert sm.get_spool(created["id"]).get("location") in (None, "")  # genuine spool left A1, had no home

    status = tr.status()[0]
    assert [s["key"] for s in status["slots"] if s["present"]] == ["0-2"]
    assert status["slots"][2]["spool"]["id"] == spool["id"]
    assert status["slots"][2]["dump"]["name"] == "PLA Basic"
