from app.checks import FAIL, OK, WARN, result
from app.diagnosis import NetworkContext, diagnose, overall_status


def cam(name="CAM-1", switch="ACC-1"):
    return {"name": name, "device_type": "ip_camera", "uplink_switch": switch, "uplink_port": "GE0/0/1"}


def r(check, state, **data):
    return result(check, check, state, f"{check} {state}", "", **data)


def test_all_ok():
    f = diagnose(cam(), [r("ping", OK), r("http", OK), r("rtsp", OK)])
    assert overall_status(f) == "up"
    assert f[0]["title"] == "Everything is working"


def test_unreachable_camera():
    f = diagnose(cam(), [r("ping", FAIL), r("http", FAIL), r("rtsp", FAIL)])
    assert overall_status(f) == "down"
    assert "not responding at all" in f[0]["title"]


def test_firmware_hang():
    f = diagnose(cam(), [r("ping", OK), r("http", FAIL), r("rtsp", FAIL)])
    assert overall_status(f) == "down"
    assert "software" in f[0]["title"]


def test_video_only_down():
    f = diagnose(cam(), [r("ping", OK), r("http", OK), r("rtsp", FAIL)])
    assert overall_status(f) == "down"
    assert f[0]["title"] == "Video stream is not working"


def test_ping_blocked_but_working():
    f = diagnose(cam(), [r("ping", FAIL), r("http", OK), r("rtsp", OK)])
    assert overall_status(f) == "up"
    assert any("Ping is blocked" in x["title"] for x in f)


def test_unstable():
    f = diagnose(cam(), [r("ping", WARN), r("http", OK), r("rtsp", OK)])
    assert overall_status(f) == "warning"


def test_wrong_password():
    sw = {"name": "ACC-1", "device_type": "access_switch", "uplink_switch": "CORE-1"}
    f = diagnose(sw, [r("ping", OK), r("ssh", FAIL, auth_failed=True)])
    assert overall_status(f) == "warning"
    assert "password" in f[0]["title"]


def test_blames_dead_upstream_switch():
    ctx = NetworkContext(reachable={"CORE-1": True, "ACC-1": False, "CAM-1": False},
                         uplink={"ACC-1": "CORE-1", "CAM-1": "ACC-1", "CORE-1": ""})
    f = diagnose(cam(), [r("ping", FAIL), r("rtsp", FAIL)], ctx)
    assert "switch ACC-1 is down" in f[0]["title"]


def test_reports_highest_dead_switch():
    ctx = NetworkContext(reachable={"CORE-1": False, "ACC-1": False},
                         uplink={"ACC-1": "CORE-1", "CAM-1": "ACC-1", "CORE-1": ""})
    f = diagnose(cam(), [r("ping", FAIL)], ctx)
    assert "CORE-1" in f[0]["title"]


def test_whole_switch_group_down_while_switch_unknown():
    names = ["CAM-1", "CAM-2", "CAM-3"]
    ctx = NetworkContext(reachable={n: False for n in names}, uplink={n: "ACC-9" for n in names})
    f = diagnose(cam(switch="ACC-9"), [r("ping", FAIL)], ctx)
    assert "Everything on switch ACC-9" in f[0]["title"]


def test_uplink_loop_does_not_hang():
    ctx = NetworkContext(reachable={"A": True, "B": True}, uplink={"A": "B", "B": "A", "CAM-1": "A"})
    f = diagnose(cam(switch="A"), [r("ping", FAIL)], ctx)
    assert overall_status(f) == "down"


# --- switch evidence -------------------------------------------------------
from app.switchdata import Facts  # noqa: E402


def facts_with(port, macs=(), arp=None, pvid="20", phy="up", admin_down=False, poe="on"):
    f = Facts()
    sw = {"id": 9, "name": "ACC-1", "device_type": "access_switch"}
    f.switches["ACC-1"] = {"device": sw, "snapshot": {"ok": True}, "fresh": True}
    f.ports[("ACC-1", port)] = {"name": "GigabitEthernet" + port[2:], "phy": phy, "admin_down": admin_down,
                                "link_type": "access", "pvid": pvid, "poe_power": poe, "poe_status": "",
                                "macs": [{"mac": m, "vlan": v} for m, v in macs], "in_errors": 0}
    for m, v in macs:
        f.mac_seen.setdefault(m, []).append({"switch": "ACC-1", "port": port, "vlan": v})
    for ip, m in (arp or {}).items():
        f.arp_ip.setdefault(ip, set()).add(m)
        f.arp_mac.setdefault(m, set()).add(ip)
    return f


def cam2(**kw):
    d = {"name": "CAM-1", "device_type": "ip_camera", "ip": "10.0.20.5", "mac": "44:19:B6:00:00:01", "vlan": "20",
         "uplink_switch": "ACC-1", "uplink_port": "GE0/0/5", "location": ""}
    d.update(kw)
    return d


DEAD = [r("ping", FAIL), r("http", FAIL), r("rtsp", FAIL)]


def test_evidence_wrong_vlan_offers_fix():
    ctx = NetworkContext(facts=facts_with("GE0/0/5", [("44:19:B6:00:00:01", "30")], pvid="30"))
    f = diagnose(cam2(), DEAD, ctx)
    assert f[0]["title"] == "Wrong VLAN on the switch port"
    assert f[0]["actions"] == [{"kind": "set_access_vlan", "switch_id": 9, "port": "GE0/0/5", "vlan": "20"}]


def test_evidence_ip_changed_after_reset():
    ctx = NetworkContext(facts=facts_with("GE0/0/5", [("44:19:B6:00:00:01", "20")],
                                          arp={"192.168.1.64": "44:19:B6:00:00:01"}))
    f = diagnose(cam2(), DEAD, ctx)
    assert f[0]["title"] == "Its IP address changed to 192.168.1.64"


def test_evidence_silent_link_offers_power_cycle():
    ctx = NetworkContext(facts=facts_with("GE0/0/5"))
    f = diagnose(cam2(), DEAD, ctx)
    assert f[0]["title"] == "Cable link is up, but the device is silent"
    assert [a["kind"] for a in f[0]["actions"]] == ["poe_cycle", "port_bounce"]


def test_evidence_ip_conflict_while_reachable():
    ctx = NetworkContext(facts=facts_with("GE0/0/5", [("44:19:B6:00:00:01", "20")],
                                          arp={"10.0.20.5": "00:1A:2B:3C:4D:5E"}))
    f = diagnose(cam2(), [r("ping", OK), r("http", FAIL), r("rtsp", FAIL)], ctx)
    assert f[0]["title"] == "IP address conflict"
    assert not any("software" in x["title"] for x in f)


def test_evidence_plugged_elsewhere():
    ctx = NetworkContext(facts=facts_with("GE0/0/9", [("44:19:B6:00:00:01", "20")]))
    f = diagnose(cam2(), [r("ping", OK), r("http", OK), r("rtsp", OK)], ctx)
    assert overall_status(f) == "up"
    assert any(x["title"] == "Plugged into a different port than recorded" for x in f)


def test_no_fix_offered_on_uplink_port():
    facts = facts_with("GE0/0/5")
    facts.uplink_ports.add(("ACC-1", "GE0/0/5"))
    f = diagnose(cam2(), DEAD, NetworkContext(facts=facts))
    assert f[0]["actions"] == []
