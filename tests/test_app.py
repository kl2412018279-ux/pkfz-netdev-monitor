import re
import time

import pytest
from fastapi.testclient import TestClient

from app import actions, demo, repo, switchdata
from app.main import app
from app.monitor import monitor


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def setup_vault(client, password="master-pass"):
    r = client.post("/setup", data={"password": password, "confirm": password}, follow_redirects=False)
    assert r.status_code == 303


def test_first_run_redirects_to_setup(client):
    r = client.get("/", follow_redirects=False)
    assert r.headers["location"] == "/setup"


def test_rejects_foreign_host_header(client):
    r = client.get("/setup", headers={"host": "evil.example.com"})
    assert r.status_code == 403


def test_setup_lock_unlock(client):
    setup_vault(client)
    assert client.get("/").status_code == 200
    client.post("/lock")
    r = client.get("/devices", follow_redirects=False)
    assert r.headers["location"] == "/unlock"
    assert client.get("/api/status").status_code == 401
    r = client.post("/unlock", data={"password": "nope-nope"})
    assert "Wrong master password" in r.text
    client.post("/unlock", data={"password": "master-pass"})
    assert client.get("/devices").status_code == 200


def demo_round(client):
    setup_vault(client)
    client.post("/settings/demo/load")
    switchdata.collect_all(repo.list_devices())
    monitor.run_round()
    return {d["name"]: d for d in repo.list_devices()}


def test_demo_round_and_diagnosis(client):
    devices = demo_round(client)
    h = {n: d["headline"] for n, d in devices.items()}
    assert devices["CAM-A01"]["status"] == "up"
    assert h["CAM-A02"] == "Port GE0/0/2 on ACC-SW-01 is switched off"
    assert h["CAM-A04"] == "No cable link on ACC-SW-01 port GE0/0/4"
    assert h["CAM-A05"] == "Connection is unstable"
    assert "software" in h["CAM-A07"]
    assert h["CAM-A09"] == "Wrong VLAN on the switch port"
    assert h["CAM-B03"] == "Video stream is not working"
    assert h["CAM-B08"] == "IP address conflict"
    assert "password" in h["ACC-SW-02"]
    assert h["ACC-SW-03"] == "No cable link on CORE-SW-01 port GE0/0/2"
    assert h["CAM-C01"] == "Cannot be reached because switch ACC-SW-03 is down"

    page = client.get("/").text
    assert "Needs attention" in page and "CAM-A07" in page
    assert "Also affects 4 device(s)" in page
    detail = client.get(f"/devices/{devices['CAM-A07']['id']}").text
    assert "What to do" in detail and "Reboot" in detail and "Power-cycle the device (PoE off and on)" in detail
    a05 = repo.latest_result(devices["CAM-A05"]["id"])
    assert any(f["title"].startswith("Cable errors") for f in a05["diagnosis"])
    b08 = repo.latest_result(devices["CAM-B08"]["id"])
    assert "00:1A:2B:3C:4D:5E" in b08["diagnosis"][0]["cause"]
    switch_page = client.get(f"/devices/{devices['ACC-SW-01']['id']}").text
    assert "Switch ports" in switch_page and "switched off" in switch_page and "CAM-A01" in switch_page

    for path in ("/devices", "/credentials", "/discovery", "/import", "/settings", "/partials/dashboard",
                 "/actions", "/alerts", f"/devices/{devices['ACC-SW-01']['id']}/edit",
                 "/devices/new", "/import/template.csv", "/export/devices.csv"):
        assert client.get(path).status_code == 200, path

    client.post("/settings/demo/remove")
    assert not demo.has_demo()
    assert repo.list_devices() == []


def test_fix_needs_approval_and_cures_demo_device(client):
    devices = demo_round(client)
    sw = devices["ACC-SW-01"]["id"]
    page = client.get(f"/actions/new?kind=port_enable&switch_id={sw}&port=GE0/0/2&device=CAM-A02").text
    assert "Approve and run" in page and "undo shutdown" in page and "interface GigabitEthernet0/0/2" in page

    # Without ticking the confirmation box nothing runs.
    r = client.post("/actions", data={"kind": "port_enable", "switch_id": sw, "port": "GE0/0/2"})
    assert "Tick the box" in r.text and actions.list_actions() == []

    r = client.post("/actions", data={"kind": "port_enable", "switch_id": sw, "port": "GE0/0/2",
                                      "device_name": "CAM-A02", "confirm": "1"}, follow_redirects=False)
    action_id = int(r.headers["location"].rsplit("/", 1)[1])
    for _ in range(50):
        if actions.get_action(action_id)["status"] != "running":
            break
        time.sleep(0.1)
    assert actions.get_action(action_id)["status"] == "done"
    assert repo.get_device_by_name("CAM-A02")["demo_scenario"] == "healthy"
    switchdata.collect_all(repo.list_devices())
    monitor.run_round()
    assert repo.get_device_by_name("CAM-A02")["status"] == "up"


def test_fix_safety_blocks(client):
    devices = demo_round(client)
    core, acc = devices["CORE-SW-01"]["id"], devices["ACC-SW-01"]["id"]
    assert any("connects to another switch" in b for b in actions.plan("port_bounce", core, "GE0/0/1")["blocked"])
    assert any("already switched on" in b for b in actions.plan("port_enable", acc, "GE0/0/1")["blocked"])
    assert any("does not exist" in b for b in actions.plan("port_bounce", acc, "GE0/0/99")["blocked"])
    assert any("1 to 4094" in b for b in actions.plan("set_access_vlan", acc, "GE0/0/9", "abc")["blocked"])
    assert actions.plan("set_access_vlan", acc, "GE0/0/9", "20")["blocked"] == []
    assert any("does not supply PoE" in b for b in actions.plan("poe_cycle", acc, "GE0/0/24")["blocked"])
    page = client.get(f"/actions/new?kind=port_bounce&switch_id={core}&port=GE0/0/1").text
    assert "cannot be run" in page and "Approve and run" not in page
    with pytest.raises(ValueError):
        actions.start("port_bounce", core, "GE0/0/1")


def test_credentials_and_reveal(client):
    setup_vault(client)
    client.post("/credentials/save", data={"name": "Huawei switches", "username": "admin", "password": "Pw@123"})
    cred = repo.get_credential_by_name("Huawei switches")
    assert cred["secret"] and "Pw@123" not in cred["secret"]
    r = client.post(f"/api/credentials/{cred['id']}/reveal")
    assert r.json() == {"username": "admin", "password": "Pw@123"}
    # Editing without a password keeps the old one.
    client.post("/credentials/save", data={"name": "Huawei switches", "username": "root", "password": "",
                                           "cred_id": str(cred["id"])})
    assert client.post(f"/api/credentials/{cred['id']}/reveal").json()["password"] == "Pw@123"
    assert "password viewed" in client.get("/settings").text


def test_add_device_validation_and_check(client, monkeypatch):
    setup_vault(client)
    r = client.post("/devices/new", data={"name": "", "ip": "not an ip", "device_type": "ip_camera"})
    assert "Give the device a name" in r.text and "not a valid IP" in r.text

    from app import monitor as monitor_mod
    monkeypatch.setattr(monitor_mod.checks, "ping",
                        lambda host: monitor_mod.checks.result("ping", "Ping", "ok", "fine"))
    r = client.post("/devices/new", data={"name": "SRV-1", "ip": "127.0.0.1", "device_type": "server",
                                          "check_ping": "on", "enabled": "on"}, follow_redirects=False)
    assert r.status_code == 303
    device_id = int(re.search(r"/devices/(\d+)", r.headers["location"]).group(1))
    assert repo.get_device(device_id)["status"] == "up"
