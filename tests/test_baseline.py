from fastapi.testclient import TestClient

from app import baseline, monitor, repo, switchdata
from app.diagnosis import NetworkContext, diagnose
from app.main import app
from app.vault import vault
from tests.fake_huawei import FakeSwitch

# Same layout as a VLAN sheet copied from Excel (tab separated), with made-up switches.
SHEET = "\n".join([
    "No\tDevice\tName\tLocated\tIP",
    "1)\tCore Switch 1\tCORE-STACK\tServer room\t10.9.0.1",
    "\tPort Number\tLink Type\tVLAN\tTrunk VLAN List",
    "1\tGi 0/0/1\tDesirable\t101\t1-4094",
    "2\tXGi 0/0/3\tTrunk\t1\t1 10-13 20 100-110",
    "No\tDevice\tName\tLocated\tIP",
    "2)\tCore Switch 2\tCORE-STACK\tServer room\t10.9.0.1",
    "\tPort Number\tLink Type\tVLAN\tTrunk VLAN List",
    "1\tGi 1/0/1\tDesirable\t10\t1-4094",
    "No\tDevice\tName\tLocated\tIP",
    "3)\t8 port POE access switch\tACC-SW-01\tGate\t127.0.0.1",
    "\tPort Number\tLink Type\tVLAN\tTrunk",
    "1\tPort No\tAccess\t11\t",
    "2\tGE 0/0/1\tAccess\t20\t",
    "3\tGE 0/0/2\tAccess\t20\t",
    "4\tGE 0/0/4\tAccess\t20\t",
    "5\tGE 0/0/24\tTrunk\t1\t  1 & 20 - 21",
    "No\tDevice\tName\tLocated\tIP",
    "4)\t8 port POE access switch\tEMPTY-SW\t\t10.9.0.9",
    "\tPort Number\tLink Type\tVLAN\tTrunk",
    "1\tGE 1/0/1\t\t\t",
])


def test_parse_sheet_layout():
    blocks = baseline.parse_sheet(SHEET)
    assert [(b["name"], b["ip"], len(b["ports"])) for b in blocks] == [
        ("CORE-STACK", "10.9.0.1", 2), ("CORE-STACK", "10.9.0.1", 1), ("ACC-SW-01", "127.0.0.1", 4),
        ("EMPTY-SW", "10.9.0.9", 1)]
    acc = blocks[2]["ports"]
    assert acc[0] == {"port": "GE0/0/1", "link_type": "access", "vlan": "20", "trunk": ""}  # "Port No" row skipped
    assert blocks[0]["ports"][1]["port"] == "XGE0/0/3"


def test_vlan_ranges_and_port_compare():
    assert baseline.vlan_ranges("1,  20,  10 - 12 & 100 - 109") == [(1, 1), (10, 12), (20, 20), (100, 109)]
    assert baseline.vlan_ranges("1 10-13 20 100-110") == [(1, 1), (10, 13), (20, 20), (100, 110)]
    doc = {"link_type": "trunk", "vlan": "1", "trunk_vlans": "  1 & 20 - 21"}
    assert baseline.compare_port(doc, {"link_type": "trunk", "pvid": "1", "trunk_vlans": "1 20-21"}) == []
    diffs = baseline.compare_port(doc, {"link_type": "trunk", "pvid": "1", "trunk_vlans": "1 20"})
    assert diffs == [{"what": "allowed VLANs", "documented": "1 20-21", "live": "1 20"}]
    # "desirable" and "auto" are both negotiated modes: only the VLAN is compared.
    assert baseline.compare_port({"link_type": "desirable", "vlan": "11"},
                                 {"link_type": "negotiation-auto", "pvid": "11"}) == []
    assert baseline.compare_port({"link_type": "access", "vlan": "20"}, {"link_type": "access", "pvid": "30"}) == [
        {"what": "VLAN", "documented": "20", "live": "30"}]


def _add(name, ip, dtype="access_switch", **kw):
    d = repo.device_defaults(dtype)
    d.update(name=name, ip=ip, **kw)
    return repo.save_device(d)


def test_import_matches_by_ip_and_merges_stack():
    vault.initialize("master-pass")
    core = _add("Core (stack)", "10.9.0.1", "core_switch")
    acc = _add("ACC-SW-01", "127.0.0.1")
    _add("EMPTY-SW", "10.9.0.9")
    report = baseline.import_sheet(SHEET)
    assert report == {"switches": 2, "ports": 7, "unknown": [], "empty": ["EMPTY-SW"]}
    assert set(baseline.for_device(core)) == {"GE0/0/1", "XGE0/0/3", "GE1/0/1"}
    assert baseline.for_device(acc)["GE0/0/4"]["vlan"] == "20"
    other = SHEET.replace("127.0.0.1", "10.9.9.9").replace("ACC-SW-01", "NEW-SW")
    assert baseline.import_sheet(other)["unknown"] == ["NEW-SW (10.9.9.9)"]


def test_live_switch_differs_from_sheet_end_to_end():
    """A real SSH read of a (fake) switch whose GE0/0/4 is in VLAN 30 while the sheet says 20."""
    vault.initialize("master-pass")
    cid = repo.save_credential("Switches", "admin", vault.encrypt("Huawei@123"), "")
    with FakeSwitch() as sw:
        acc = _add("ACC-SW-01", "127.0.0.1", vendor="Huawei", ssh_port=sw.port, credential_id=cid, check_ping=0,
                   check_ssh=1)
        cam = _add("CAM-4", "10.9.20.4", "ip_camera", uplink_switch="ACC-SW-01", uplink_port="GE0/0/4",
                   mac="44:19:B6:AA:00:04", check_http=0, check_rtsp=0)
        baseline.import_sheet(SHEET)
        switchdata.collect_switch(repo.get_device(acc))
        monitor.monitor.check_one(acc)
        latest = repo.latest_result(acc)
        f = next(x for x in latest["diagnosis"] if "differ from the documented setup" in x["title"])
        assert f["title"] == "1 port(s) differ from the documented setup"
        assert "GE0/0/4: VLAN 30 (documented 20)" in f["cause"]
        assert f["actions"] == [{"kind": "set_access_vlan", "switch_id": acc, "port": "GE0/0/4", "vlan": "20"}]

        # The camera on that port has no VLAN in its record: the sheet supplies the expected VLAN.
        devices = repo.list_devices()
        facts = switchdata.build_facts(devices)
        from app.checks import FAIL, result
        dead = [result("ping", "Ping", FAIL, "no")]
        cam_dev = repo.get_device(cam)
        assert diagnose(cam_dev, dead, NetworkContext(facts=facts))[0]["title"] == "Wrong VLAN on the switch port"


def test_import_page_and_startup_removes_demo():
    from app import demo
    with TestClient(app) as client:
        client.post("/setup", data={"password": "master-pass", "confirm": "master-pass"})
        _add("GATE-SW", "127.0.0.1")
        r = client.post("/import/ports", data={"text": SHEET})
        assert "port settings stored for <strong>1</strong>" in r.text and "Not in the device list" in r.text
        demo.load_demo()
    with TestClient(app):
        assert not demo.has_demo()  # leftover simulated devices are removed when the app starts
