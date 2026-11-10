import re

import pytest
from fastapi.testclient import TestClient

from app import demo, repo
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


def test_demo_round_and_diagnosis(client):
    setup_vault(client)
    client.post("/settings/demo/load")
    monitor.run_round()
    devices = {d["name"]: d for d in repo.list_devices()}
    assert devices["CAM-A01"]["status"] == "up"
    assert devices["CAM-A04"]["status"] == "down"
    assert "not responding at all" in devices["CAM-A04"]["headline"]
    assert "software" in devices["CAM-A07"]["headline"]
    assert devices["CAM-B03"]["headline"] == "Video stream is not working"
    assert devices["CAM-B06"]["status"] == "warning"
    assert "password" in devices["ACC-SW-02"]["headline"]
    assert devices["CAM-C01"]["headline"] == "Cannot be reached because switch ACC-SW-03 is down"

    page = client.get("/").text
    assert "Needs attention" in page and "CAM-A07" in page
    assert "Also affects 4 device(s)" in page
    detail = client.get(f"/devices/{devices['CAM-A07']['id']}").text
    assert "What to do" in detail and "Reboot" in detail

    for path in ("/devices", "/credentials", "/discovery", "/import", "/settings", "/partials/dashboard",
                 f"/devices/{devices['ACC-SW-01']['id']}", f"/devices/{devices['ACC-SW-01']['id']}/edit",
                 "/devices/new", "/import/template.csv", "/export/devices.csv"):
        assert client.get(path).status_code == 200, path

    client.post("/settings/demo/remove")
    assert not demo.has_demo()
    assert repo.list_devices() == []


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
