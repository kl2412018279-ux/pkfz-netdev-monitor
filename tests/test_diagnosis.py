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
