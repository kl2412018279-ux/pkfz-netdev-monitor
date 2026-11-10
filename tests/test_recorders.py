import pytest

from app import recorders
from app.checks import OK
from app.diagnosis import NetworkContext, diagnose, overall_status
from app.switchdata import Facts
from tests.fake_recorder import ANALOG, IP_NAMES, IP_STATUS, FakeRecorder


def test_channel_number():
    assert recorders.channel_number("CH05") == "5"
    assert recorders.channel_number("D12") == "12"
    assert recorders.channel_number("") == ""


def test_hik_state_mapping():
    assert recorders.hik_detect_state("true", "connect") == "ok"
    assert recorders.hik_detect_state("false", "userNameOrPasswordError") == "login_failed"
    assert recorders.hik_detect_state("false", "ipcStreamFail") == "stream_failed"
    assert recorders.hik_detect_state("false", "overSysBandwidth") == "bandwidth"
    assert recorders.hik_detect_state("false", "networkUnreachable") == "offline"


def test_parse_hikvision():
    analog = recorders.parse_hik_analog_channels(ANALOG)
    assert [(c["id"], c["state"]) for c in analog] == [("1", "ok"), ("2", "no_video"), ("3", "not_used")]
    ip = recorders.parse_hik_ip_channels(IP_NAMES, IP_STATUS)
    assert ip[0] == {"id": "1", "kind": "ip", "name": "Gate A pole 1", "ip": "10.10.20.101", "state": "ok",
                     "detail": "connect"}
    assert ip[1]["state"] == "login_failed"


def test_parse_dahua():
    titles = "table.ChannelTitle[0].Name=Gate\r\ntable.ChannelTitle[1].Name=Yard\r\ntable.ChannelTitle[2].Name=Dock\r\n"
    ch = recorders.parse_dahua(titles, "channels[0]=1\r\n")
    assert [(c["id"], c["name"], c["state"]) for c in ch] == [("1", "Gate", "ok"), ("2", "Yard", "no_video"),
                                                              ("3", "Dock", "ok")]
    assert all(c["state"] == "ok" for c in recorders.parse_dahua(titles, "Error\r\nBad Request!"))


def _dvr(port):
    return {"ip": "127.0.0.1", "http_port": port, "http_scheme": "http", "vendor": "Hikvision"}


def test_collect_with_digest_auth():
    with FakeRecorder() as rec:
        data, raw = recorders.collect(_dvr(rec.port), "admin", "Dvr@1234")
    assert data["model"] == "DS-7216HQHI-K1"
    assert {(c["kind"], c["id"], c["state"]) for c in data["channels"]} >= {
        ("analog", "2", "no_video"), ("ip", "2", "login_failed")}


def test_collect_wrong_password():
    with FakeRecorder() as rec, pytest.raises(recorders.RecorderAuthError):
        recorders.collect(_dvr(rec.port), "admin", "nope")


def _facts(channels, name="DVR-1"):
    f = Facts()
    f.recorders[name] = {"device": {"id": 1, "name": name}, "fresh": True,
                         "snapshot": {"ok": True, "data": {"kind": "recorder", "channels": channels}}}
    for c in channels:
        if c.get("ip"):
            f.channel_by_ip.setdefault(c["ip"], []).append((name, c))
    return f


def test_analog_camera_diagnosis():
    from app.recorder_rules import channel_check
    facts = _facts(recorders.parse_hik_analog_channels(ANALOG))
    cam = {"name": "ANA-2", "device_type": "analog_camera", "ip": "", "uplink_switch": "DVR-1", "uplink_port": "CH2"}
    results = [channel_check(cam, facts)]
    f = diagnose(cam, results, NetworkContext(facts=facts))
    assert overall_status(f) == "down" and f[0]["title"] == "No video from ANA-2"
    assert "coax" in f[0]["steps"][0]
    ok_cam = dict(cam, name="ANA-1", uplink_port="CH1")
    assert overall_status(diagnose(ok_cam, [channel_check(ok_cam, facts)], NetworkContext(facts=facts))) == "up"
    missing = dict(cam, uplink_port="")
    assert diagnose(missing, [channel_check(missing, facts)], NetworkContext(facts=facts))[0]["title"] == \
        "Video status unknown"


def test_recorder_cannot_log_into_working_camera():
    from app.checks import result
    facts = _facts(recorders.parse_hik_ip_channels(IP_NAMES, IP_STATUS), "NVR-1")
    cam = {"name": "CAM-6", "device_type": "ip_camera", "ip": "10.10.20.106", "uplink_switch": "", "uplink_port": ""}
    ok = [result(c, c, OK, "fine") for c in ("ping", "http", "rtsp")]
    f = diagnose(cam, ok, NetworkContext(facts=facts))
    assert overall_status(f) == "warning"
    assert f[0]["title"] == "NVR-1 cannot log in to this camera, so it is not recorded"
    rec = {"name": "NVR-1", "device_type": "nvr", "ip": "10.10.20.250", "uplink_switch": "", "uplink_port": ""}
    f = diagnose(rec, [result("ping", "Ping", OK, "fine")], NetworkContext(facts=facts))
    assert f[0]["title"] == "1 channel(s) not recording"
