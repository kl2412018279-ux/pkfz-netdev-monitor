"""Demo data: a simulated network shaped like the PKFZ setup.

Demo devices carry a `demo_scenario`. Their checks are simulated (no network
traffic is sent), so the dashboard and diagnosis can be explored at home
before connecting to the real network. Remove them from Settings.
"""

import random

from . import repo
from .checks import FAIL, OK, WARN, result
from .db import audit, db
from .vault import vault

SCENARIOS = {
    "healthy": "Working normally",
    "cable_unplugged": "Cable unplugged / no power",
    "firmware_hang": "Firmware frozen (pings but no services)",
    "video_down": "Video stream service stopped",
    "unstable": "Bad cable (packet loss)",
    "wrong_password": "Password was changed",
    "switch_dead": "Switch lost power",
    "behind_dead_switch": "Connected to a dead switch",
}

DEMO_CREDENTIALS = [
    ("DEMO - Huawei switches", "admin", "Demo@Switch123", "Shared by all core and access switches"),
    ("DEMO - Cameras", "admin", "Demo@Cam123", "Shared by all IP cameras"),
    ("DEMO - Recorders", "admin", "Demo@Nvr123", "NVR and DVR"),
]


def _device(name, dtype, ip, scenario="healthy", **kw):
    d = repo.device_defaults(dtype)
    d.update(name=name, ip=ip, demo_scenario=scenario, **kw)
    return d


def demo_devices(cred_ids: dict) -> list[dict]:
    sw, cam, rec = (cred_ids[c[0]] for c in DEMO_CREDENTIALS)
    huawei = dict(vendor="Huawei", model="S5300", credential_id=sw)
    out = [
        _device("CORE-SW-01", "core_switch", "10.10.0.1", location="Server room, rack 1", vlan="1", **huawei),
        _device("CORE-SW-02", "core_switch", "10.10.0.2", location="Server room, rack 1", vlan="1", **huawei),
        _device("ACC-SW-01", "access_switch", "10.10.0.11", location="Gate A cabinet", vlan="1",
                uplink_switch="CORE-SW-01", uplink_port="GE0/0/1", **huawei),
        _device("ACC-SW-02", "access_switch", "10.10.0.12", "wrong_password", location="Warehouse 3 cabinet",
                vlan="1", uplink_switch="CORE-SW-02", uplink_port="GE0/0/1", **huawei),
        _device("ACC-SW-03", "access_switch", "10.10.0.13", "switch_dead", location="Jetty cabinet",
                vlan="1", uplink_switch="CORE-SW-01", uplink_port="GE0/0/2", **huawei),
        _device("NVR-01", "nvr", "10.10.20.250", vendor="Hikvision", model="DS-7616NI",
                location="Server room, rack 2", vlan="20", uplink_switch="CORE-SW-01", uplink_port="GE0/0/10",
                credential_id=rec),
        _device("DVR-01", "dvr", "10.10.21.250", vendor="Hikvision", model="DS-7208HQHI",
                location="Server room, rack 2", vlan="21", uplink_switch="CORE-SW-02", uplink_port="GE0/0/10",
                credential_id=rec),
    ]
    special_a = {4: "cable_unplugged", 7: "firmware_hang"}
    for i in range(1, 11):
        out.append(_device(f"CAM-A{i:02d}", "ip_camera", f"10.10.20.{100 + i}", special_a.get(i, "healthy"),
                           vendor="Hikvision", model="DS-2CD2143G2", location=f"Gate A pole {i}", vlan="20",
                           uplink_switch="ACC-SW-01", uplink_port=f"GE0/0/{i}", credential_id=cam))
    special_b = {3: "video_down", 6: "unstable"}
    for i in range(1, 10):
        out.append(_device(f"CAM-B{i:02d}", "ip_camera", f"10.10.21.{100 + i}", special_b.get(i, "healthy"),
                           vendor="Hikvision", model="DS-2CD2143G2", location=f"Warehouse 3 area {i}",
                           vlan="21", uplink_switch="ACC-SW-02", uplink_port=f"GE0/0/{i}", credential_id=cam))
    for i in range(1, 5):
        out.append(_device(f"CAM-C{i:02d}", "ip_camera", f"10.10.22.{100 + i}", "behind_dead_switch",
                           vendor="Dahua", model="IPC-HFW2431S", location=f"Jetty {i}", vlan="22",
                           uplink_switch="ACC-SW-03", uplink_port=f"GE0/0/{i}", credential_id=cam))
    return out


def load_demo() -> int:
    if has_demo():
        return 0
    cred_ids = {}
    for name, user, pw, notes in DEMO_CREDENTIALS:
        existing = repo.get_credential_by_name(name)
        cred_ids[name] = existing["id"] if existing else repo.save_credential(name, user, vault.encrypt(pw), notes)
    devices = demo_devices(cred_ids)
    for d in devices:
        repo.save_device(d)
    audit("demo_loaded", f"{len(devices)} simulated devices")
    return len(devices)


def remove_demo() -> int:
    with db() as conn:
        n = conn.execute("DELETE FROM devices WHERE demo_scenario IS NOT NULL").rowcount
        conn.execute("DELETE FROM credentials WHERE name LIKE 'DEMO - %' AND id NOT IN "
                     "(SELECT credential_id FROM devices WHERE credential_id IS NOT NULL)")
    audit("demo_removed", f"{n} simulated devices")
    return n


def has_demo() -> bool:
    with db() as conn:
        return conn.execute("SELECT 1 FROM devices WHERE demo_scenario IS NOT NULL LIMIT 1").fetchone() is not None


# ---------------------------------------------------------------------------
# Simulated checks
# ---------------------------------------------------------------------------
def _ping_ok():
    avg = round(random.uniform(0.8, 4.0), 1)
    return result("ping", "Ping", OK, "Answers ping. The device is on the network.",
                  f"3/3 replies, loss 0%, avg {avg} ms (simulated)", sent=3, received=3, loss_pct=0, avg_ms=avg)


def _ping_fail():
    return result("ping", "Ping", FAIL, "No answer to ping. The device cannot be reached.",
                  "0/3 replies, loss 100% (simulated)", sent=3, received=0, loss_pct=100, avg_ms=None)


def simulate(device: dict) -> list[dict]:
    s = device.get("demo_scenario") or "healthy"
    port_http, port_rtsp, port_ssh = device["http_port"], device["rtsp_port"], device["ssh_port"]
    dead = s in ("cable_unplugged", "switch_dead", "behind_dead_switch")
    out = []

    if device["check_ping"]:
        if dead:
            out.append(_ping_fail())
        elif s == "unstable":
            out.append(result("ping", "Ping", WARN, "Answers only sometimes (67% of pings lost). The connection "
                              "is unstable.", "1/3 replies, loss 67%, avg 184.0 ms (simulated)", sent=3,
                              received=1, loss_pct=67, avg_ms=184.0))
        else:
            out.append(_ping_ok())

    if device["check_ssh"]:
        if dead:
            out.append(result("ssh", "SSH login", FAIL, f"No answer on the SSH port ({port_ssh}). The device may "
                              "be off, or a firewall/VLAN is blocking it.", f"port {port_ssh} timed out (simulated)",
                              port_state="timeout"))
        elif s == "wrong_password":
            out.append(result("ssh", "SSH login", FAIL, "The device rejected the saved username/password. The "
                              "password may have been changed, or the device was reset to factory settings.",
                              "authentication failed (simulated)", login_tested=True, login_ok=False,
                              auth_failed=True))
        else:
            out.append(result("ssh", "SSH login", OK, "SSH login works with the saved username and password.",
                              "SSH-2.0-HUAWEI-1.5 (simulated)", login_tested=True, login_ok=True))

    if device["check_http"]:
        if dead or s == "firmware_hang":
            out.append(result("http", "Web page", FAIL, f"The web page did not answer in time (port {port_http}). "
                              "The device may be frozen or blocked.", f"port {port_http} timed out (simulated)"))
        else:
            out.append(result("http", "Web page", OK, "The web page opens (Login).",
                              f"HTTP 200 on port {port_http} (simulated)", status=200, title="Login"))

    if device["check_rtsp"]:
        if dead or s in ("firmware_hang", "video_down"):
            out.append(result("rtsp", "Video stream (RTSP)", FAIL, f"No answer on the video stream port "
                              f"({port_rtsp}). The device may be off, or a firewall/VLAN is blocking it.",
                              f"port {port_rtsp} timed out (simulated)"))
        else:
            out.append(result("rtsp", "Video stream (RTSP)", OK, "The video stream service is running.",
                              "RTSP/1.0 401 Unauthorized (simulated)", code=401))
    return out
