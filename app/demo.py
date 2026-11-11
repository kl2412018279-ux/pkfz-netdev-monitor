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
    "port_shutdown": "Switch port was switched off",
    "wrong_vlan": "Port is in the wrong VLAN",
    "ip_conflict": "Another device took its IP address",
    "firmware_hang": "Firmware frozen (pings but no services)",
    "video_down": "Video stream service stopped",
    "unstable": "Bad cable (packet loss, port errors)",
    "wrong_password": "Password was changed",
    "recorder_login": "Camera password changed; NVR can no longer log in",
    "video_loss": "Analog camera: no video signal (cable/power)",
    "switch_dead": "Switch lost power",
    "behind_dead_switch": "Connected to a dead switch",
}
# Scenarios that are unreachable on the network.
DEAD = {"cable_unplugged", "switch_dead", "behind_dead_switch", "port_shutdown", "wrong_vlan"}
# What an approved fix does to a demo device: action kind -> scenarios it cures.
FIXED_BY = {
    "port_enable": {"port_shutdown"},
    "port_bounce": {"firmware_hang", "video_down"},
    "poe_cycle": {"firmware_hang", "video_down"},
    "set_access_vlan": {"wrong_vlan"},
}
INTRUDER_MAC = "00:1A:2B:3C:4D:5E"
_ERRORS: dict[str, int] = {}


def demo_mac(device: dict) -> str:
    """A stable, fake MAC address for a demo device, using its vendor's real prefix."""
    prefix = {"Huawei": "00:E0:FC", "Dahua": "3C:EF:8C"}.get(device.get("vendor", ""), "44:19:B6")
    n = sum(ord(c) * (i + 1) for i, c in enumerate(device["name"])) & 0xFFFFFF
    return f"{prefix}:{n >> 16:02X}:{(n >> 8) & 0xFF:02X}:{n & 0xFF:02X}"

DEMO_CREDENTIALS = [
    ("DEMO - Huawei switches", "admin", "Demo@Switch123", "Shared by all core and access switches"),
    ("DEMO - Cameras", "admin", "Demo@Cam123", "Shared by all IP cameras"),
    ("DEMO - Recorders", "admin", "Demo@Nvr123", "NVR and DVR"),
]


def _device(name, dtype, ip, scenario="healthy", **kw):
    d = repo.device_defaults(dtype)
    d.update(name=name, ip=ip, demo_scenario=scenario, **kw)
    d["mac"] = demo_mac(d) if ip else ""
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
        _device("DVR-01", "dvr", "10.10.21.250", vendor="Hikvision", model="DS-7216HQHI (hybrid)",
                location="Server room, rack 2", vlan="21", uplink_switch="CORE-SW-02", uplink_port="GE0/0/10",
                credential_id=rec),
    ]
    special_a = {2: "port_shutdown", 4: "cable_unplugged", 5: "unstable", 6: "recorder_login", 7: "firmware_hang",
                 9: "wrong_vlan"}
    for i in range(1, 11):
        out.append(_device(f"CAM-A{i:02d}", "ip_camera", f"10.10.20.{100 + i}", special_a.get(i, "healthy"),
                           vendor="Hikvision", model="DS-2CD2143G2", location=f"Gate A pole {i}", vlan="20",
                           uplink_switch="ACC-SW-01", uplink_port=f"GE0/0/{i}", credential_id=cam))
    special_b = {3: "video_down", 8: "ip_conflict"}
    for i in range(1, 10):
        out.append(_device(f"CAM-B{i:02d}", "ip_camera", f"10.10.21.{100 + i}", special_b.get(i, "healthy"),
                           vendor="Hikvision", model="DS-2CD2143G2", location=f"Warehouse 3 area {i}",
                           vlan="21", uplink_switch="ACC-SW-02", uplink_port=f"GE0/0/{i}", credential_id=cam))
    for i in range(1, 5):
        out.append(_device(f"CAM-C{i:02d}", "ip_camera", f"10.10.22.{100 + i}", "behind_dead_switch",
                           vendor="Dahua", model="IPC-HFW2431S", location=f"Jetty {i}", vlan="22",
                           uplink_switch="ACC-SW-03", uplink_port=f"GE0/0/{i}", credential_id=cam))
    for i in range(1, 8):
        out.append(_device(f"ANA-{i:02d}", "analog_camera", "", "video_loss" if i == 3 else "healthy",
                           vendor="Hikvision", model="DS-2CE16D0T", location=f"Warehouse 3 loading bay {i}",
                           uplink_switch="DVR-01", uplink_port=f"CH{i}"))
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
    dead = s in DEAD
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
        if dead or s in ("firmware_hang", "ip_conflict"):
            out.append(result("http", "Web page", FAIL, f"The web page did not answer in time (port {port_http}). "
                              "The device may be frozen or blocked.", f"port {port_http} timed out (simulated)"))
        else:
            out.append(result("http", "Web page", OK, "The web page opens (Login).",
                              f"HTTP 200 on port {port_http} (simulated)", status=200, title="Login"))

    if device["check_rtsp"]:
        if dead or s in ("firmware_hang", "video_down", "ip_conflict"):
            out.append(result("rtsp", "Video stream (RTSP)", FAIL, f"No answer on the video stream port "
                              f"({port_rtsp}). The device may be off, or a firewall/VLAN is blocking it.",
                              f"port {port_rtsp} timed out (simulated)"))
        else:
            out.append(result("rtsp", "Video stream (RTSP)", OK, "The video stream service is running.",
                              "RTSP/1.0 401 Unauthorized (simulated)", code=401))
    return out


# ---------------------------------------------------------------------------
# Simulated switch data
# ---------------------------------------------------------------------------
def _long(short: str) -> str:
    return short.replace("GE", "GigabitEthernet", 1) if short.startswith("GE") else short


def simulate_switch(switch: dict, devices: list[dict]) -> tuple[bool, str, dict | None]:
    """Build the snapshot a real switch would report, consistent with the demo scenarios."""
    from .netutil import normalize_mac, normalize_port

    s = switch.get("demo_scenario") or "healthy"
    if s in ("switch_dead", "behind_dead_switch", "cable_unplugged"):
        return False, "Could not open an SSH session: timed out (simulated)", None
    if s == "wrong_password":
        return False, "The switch rejected the saved username/password. (simulated)", None

    by_name = {d["name"]: d for d in devices}
    children = [d for d in devices if d.get("uplink_switch") == switch["name"]]

    def descendants(name):
        out = []
        for c in devices:
            if c.get("uplink_switch") == name:
                out.append(c)
                out.extend(descendants(c["name"]))
        return out

    ports = {}
    for i in range(1, 25):
        short = f"GE0/0/{i}"
        ports[short] = {"name": _long(short), "phy": "down", "admin_down": False, "protocol": "down",
                        "in_errors": 0, "out_errors": 0, "link_type": "access", "pvid": "1", "trunk_vlans": "",
                        "poe_power": "off", "poe_status": "Detecting", "lldp": None, "macs": []}

    # Own uplink to the parent switch.
    parent = by_name.get(switch.get("uplink_switch", ""))
    if parent:
        up = ports["GE0/0/24"]
        up.update(phy="up", protocol="up", link_type="trunk", pvid="1", trunk_vlans="1 20-22", poe_power=None,
                  poe_status="", lldp={"port": "GE0/0/24", "neighbor": parent["name"],
                                       "neighbor_port": normalize_port(switch.get("uplink_port", ""))})
        up["macs"] = [{"mac": normalize_mac(parent["mac"]) or demo_mac(parent), "vlan": "1"}]

    for c in children:
        short = normalize_port(c.get("uplink_port", ""))
        if short not in ports:
            continue
        cs = c.get("demo_scenario") or "healthy"
        mac = normalize_mac(c.get("mac")) or demo_mac(c)
        vlan = c.get("vlan") or "1"
        p = ports[short]
        is_switch = c["device_type"] in ("core_switch", "access_switch", "switch")
        if is_switch:
            p.update(link_type="trunk", pvid="1", trunk_vlans="1 20-22", poe_power=None, poe_status="")
            if cs not in ("switch_dead", "cable_unplugged"):
                p.update(phy="up", protocol="up",
                         lldp={"port": short, "neighbor": c["name"], "neighbor_port": "GE0/0/24"})
                p["macs"] = [{"mac": mac, "vlan": "1"}] + [
                    {"mac": normalize_mac(x.get("mac")) or demo_mac(x), "vlan": x.get("vlan") or "1"}
                    for x in descendants(c["name"])
                    if (x.get("demo_scenario") or "healthy") not in DEAD]
            continue
        if cs == "port_shutdown":
            p.update(admin_down=True, poe_power="off", poe_status="Disabled", pvid=vlan)
            continue
        if cs == "cable_unplugged":
            p.update(pvid=vlan)
            continue
        if cs == "wrong_vlan":
            vlan_now = "30"
        else:
            vlan_now = vlan
        p.update(phy="up", protocol="up", pvid=vlan_now, poe_power="on", poe_status="Powered")
        p["macs"] = [{"mac": mac, "vlan": vlan_now}]
        if cs == "unstable":
            _ERRORS[c["name"]] = _ERRORS.get(c["name"], 1873) + random.randint(80, 400)  # climbs like a bad cable
            p["in_errors"] = _ERRORS[c["name"]]

    # The intruder that steals CAM-B08's IP plugs into a spare port of the same access switch.
    if any((c.get("demo_scenario") == "ip_conflict") for c in children):
        p = ports["GE0/0/20"]
        victim = next(c for c in children if c.get("demo_scenario") == "ip_conflict")
        p.update(phy="up", protocol="up", pvid=victim.get("vlan") or "1", poe_power="off", poe_status="Detecting")
        p["macs"] = [{"mac": INTRUDER_MAC, "vlan": victim.get("vlan") or "1"}]

    arp = []
    if switch["device_type"] == "core_switch":
        for d in descendants(switch["name"]):
            ds = d.get("demo_scenario") or "healthy"
            if ds in DEAD:
                continue
            mac = INTRUDER_MAC if ds == "ip_conflict" else (normalize_mac(d.get("mac")) or demo_mac(d))
            arp.append({"ip": d["ip"], "mac": mac, "interface": "GE0/0/1", "type": "D"})

    data = {"sysname": switch["name"],
            "version": {"model": f"{switch.get('model') or 'S5300'}-28P-PWR-LI", "uptime": "41 days, 3 hours",
                        "software": "5.70 (S5300 V200R005C00SPC500) (simulated)"},
            "ports": ports, "arp": arp, "poe_supported": True, "lldp": [p["lldp"] for p in ports.values() if p["lldp"]],
            "warnings": []}
    return True, "", data


def apply_fix(kind: str, switch: dict, port: str, devices: list[dict]) -> str:
    """Simulate running an approved fix: cure the matching demo device on that port."""
    from .netutil import normalize_port

    fixed = []
    for d in devices:
        if d.get("uplink_switch") == switch["name"] and normalize_port(d.get("uplink_port")) == port \
                and d.get("demo_scenario") in FIXED_BY.get(kind, set()):
            data = {f: d[f] for f in repo.DEVICE_FIELDS}
            data["demo_scenario"] = "healthy"
            repo.save_device(data, d["id"])
            fixed.append(d["name"])
    return ", ".join(fixed)


# ---------------------------------------------------------------------------
# Simulated recorders
# ---------------------------------------------------------------------------
_CAMERA_CHANNEL_STATE = {
    "cable_unplugged": ("offline", "networkUnreachable"), "port_shutdown": ("offline", "networkUnreachable"),
    "wrong_vlan": ("offline", "networkUnreachable"), "switch_dead": ("offline", "networkUnreachable"),
    "behind_dead_switch": ("offline", "networkUnreachable"), "firmware_hang": ("offline", "connectRemoteFail"),
    "video_down": ("stream_failed", "ipcStreamFail"), "recorder_login": ("login_failed", "userNameOrPasswordError"),
    "ip_conflict": ("ip_conflict", "ipcConflict"),
}


def simulate_recorder(recorder: dict, devices: list[dict]) -> tuple[bool, str, dict | None]:
    s = recorder.get("demo_scenario") or "healthy"
    if s in DEAD:
        return False, "Could not reach the recorder's web interface: timed out (simulated)", None
    channels = []
    if recorder["name"] == "DVR-01":
        analog = {d.get("uplink_port"): d for d in devices if d.get("uplink_switch") == recorder["name"]}
        for i in range(1, 9):
            d = analog.get(f"CH{i}")
            if not d:
                channels.append({"id": str(i), "kind": "analog", "name": "", "ip": "", "state": "not_used",
                                 "detail": ""})
                continue
            lost = d.get("demo_scenario") == "video_loss"
            channels.append({"id": str(i), "kind": "analog", "name": d["name"], "ip": "",
                             "state": "no_video" if lost else "ok", "detail": "NO VIDEO" if lost else "1080P25"})
        cams = [d for d in devices if d["name"].startswith("CAM-B")]
    else:
        cams = [d for d in devices if d["name"].startswith(("CAM-A", "CAM-C"))]
    for n, d in enumerate(sorted(cams, key=lambda x: x["name"]), start=1):
        state, detail = _CAMERA_CHANNEL_STATE.get(d.get("demo_scenario") or "healthy", ("ok", "connect"))
        channels.append({"id": str(n), "kind": "ip", "name": d["name"], "ip": d["ip"], "state": state,
                         "detail": detail})
    return True, "", {"kind": "recorder", "vendor": "Hikvision", "model": recorder.get("model", ""),
                      "firmware": "V4.30.085 (simulated)", "channels": channels}
