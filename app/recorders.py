"""Channel status from NVRs and DVRs over their web API (read-only).

- Hikvision (ISAPI): IP channels and their connection state, analog channels and video loss.
- Dahua (CGI): video loss per channel and channel names.

A recorder knows things the network cannot see: an analog camera with no video,
or an IP camera that answers ping but that the recorder cannot log into.
"""

import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import ssl

# Plain-language meaning of each channel state.
STATES = {
    "ok": "Receiving video",
    "no_video": "No video signal",
    "offline": "Recorder cannot reach the camera",
    "login_failed": "Recorder cannot log in to the camera (wrong password)",
    "stream_failed": "Recorder reaches the camera but gets no video stream",
    "bandwidth": "Recorder's incoming bandwidth is full",
    "ip_conflict": "IP address conflict",
    "not_used": "Not in use",
    "unknown": "Unknown",
}
BAD_STATES = {"no_video", "offline", "login_failed", "stream_failed", "bandwidth", "ip_conflict", "unknown"}


class RecorderError(Exception):
    pass


class RecorderAuthError(RecorderError):
    pass


def channel_number(text: str | None) -> str:
    """'CH5', 'D5', 'Camera 05', '5' -> '5'."""
    m = re.search(r"(\d+)", text or "")
    return str(int(m.group(1))) if m else ""


# ---------------------------------------------------------------------------
# HTTP with Digest/Basic auth (recorders use Digest)
# ---------------------------------------------------------------------------
class Client:
    def __init__(self, host: str, port: int, scheme: str, username: str, password: str, timeout: float = 10):
        host_part = f"[{host}]" if ":" in host else host
        self.base = f"{scheme}://{host_part}:{port}"
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, self.base, username, password)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # recorders use self-signed certificates
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx),
            urllib.request.HTTPDigestAuthHandler(mgr),
            urllib.request.HTTPBasicAuthHandler(mgr),
        )
        self.timeout = timeout

    def get(self, path: str) -> tuple[int, str]:
        try:
            with self.opener.open(self.base + path, timeout=self.timeout) as resp:
                return resp.status, resp.read(1_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise RecorderAuthError("The recorder rejected the saved username/password.") from exc
            return exc.code, exc.read(100_000).decode("utf-8", "replace") if exc.fp else ""
        except Exception as exc:  # noqa: BLE001
            raise RecorderError(f"Could not reach the recorder's web interface: {getattr(exc, 'reason', exc)}") \
                from exc


# ---------------------------------------------------------------------------
# Hikvision ISAPI
# ---------------------------------------------------------------------------
def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _xml(text: str) -> ET.Element | None:
    try:
        return _strip_ns(ET.fromstring(text.strip().encode("utf-8")))
    except ET.ParseError:
        return None


def _txt(el: ET.Element, path: str) -> str:
    found = el.find(path)
    return (found.text or "").strip() if found is not None else ""


def hik_detect_state(online: str, detect: str) -> str:
    """Map Hikvision's chanDetectResult codes (which vary by firmware) to our states."""
    d = (detect or "").lower()
    if d in ("connect", "connected", "ok", "normal") or (online == "true" and not d):
        return "ok"
    if "password" in d or "user" in d or "auth" in d or "lock" in d:
        return "login_failed"
    if "conflict" in d:
        return "ip_conflict"
    if "bandwidth" in d:
        return "bandwidth"
    if "stream" in d or "videoloss" in d or "nostream" in d:
        return "stream_failed"
    if online == "true":
        return "ok"
    return "offline"


def parse_hik_ip_channels(names_xml: str, status_xml: str) -> list[dict]:
    names = {}
    root = _xml(names_xml) if names_xml else None
    if root is not None:
        for ch in root.iter("InputProxyChannel"):
            names[_txt(ch, "id")] = {"name": _txt(ch, "name"), "ip": _txt(ch, "sourceInputPortDescriptor/ipAddress")}
    out = []
    root = _xml(status_xml) if status_xml else None
    if root is None:
        return out
    for ch in root.iter("InputProxyChannelStatus"):
        cid = _txt(ch, "id")
        online, detect = _txt(ch, "online").lower(), _txt(ch, "chanDetectResult")
        ip = _txt(ch, "sourceInputPortDescriptor/ipAddress") or names.get(cid, {}).get("ip", "")
        state = hik_detect_state(online, detect)
        if not ip and state == "offline":
            state = "not_used"
        out.append({"id": cid, "kind": "ip", "name": names.get(cid, {}).get("name", ""), "ip": ip,
                    "state": state, "detail": detect or ("online" if online == "true" else "offline")})
    return out


def parse_hik_analog_channels(text: str) -> list[dict]:
    out = []
    root = _xml(text) if text else None
    if root is None:
        return out
    for ch in root.iter("VideoInputChannel"):
        enabled = _txt(ch, "videoInputEnabled").lower() != "false"
        res = _txt(ch, "resDesc")
        if not enabled:
            state = "not_used"
        elif re.search(r"no\s*video|videoloss|no signal", res, re.I):
            state = "no_video"
        else:
            state = "ok"
        out.append({"id": _txt(ch, "id"), "kind": "analog", "name": _txt(ch, "name"), "ip": "", "state": state,
                    "detail": res})
    return out


def read_hikvision(client: Client) -> dict:
    code, info = client.get("/ISAPI/System/deviceInfo")
    if code != 200 or "<DeviceInfo" not in info:
        raise RecorderError("Not a Hikvision recorder (no ISAPI device info).")
    root = _xml(info)
    model = _txt(root, "model") if root is not None else ""
    firmware = _txt(root, "firmwareVersion") if root is not None else ""
    raw = {"deviceInfo": info}
    _, raw["analog"] = client.get("/ISAPI/System/Video/inputs/channels")
    _, raw["ip_names"] = client.get("/ISAPI/ContentMgmt/InputProxy/channels")
    _, raw["ip_status"] = client.get("/ISAPI/ContentMgmt/InputProxy/channels/status")
    channels = parse_hik_analog_channels(raw["analog"]) + parse_hik_ip_channels(raw["ip_names"], raw["ip_status"])
    return {"kind": "recorder", "vendor": "Hikvision", "model": model, "firmware": firmware,
            "channels": channels}, raw


# ---------------------------------------------------------------------------
# Dahua CGI
# ---------------------------------------------------------------------------
def parse_dahua_kv(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def parse_dahua(titles_text: str, videoloss_text: str) -> list[dict]:
    titles = {}
    for k, v in parse_dahua_kv(titles_text).items():
        m = re.match(r"table\.ChannelTitle\[(\d+)\]\.Name$", k)
        if m:
            titles[int(m.group(1))] = v
    lost = set()
    if not videoloss_text.lower().startswith("error"):
        for k, v in parse_dahua_kv(videoloss_text).items():
            if k.startswith("channels[") and v.isdigit():
                lost.add(int(v))
    return [{"id": str(i + 1), "kind": "channel", "name": titles[i], "ip": "",
             "state": "no_video" if i in lost else "ok", "detail": "VideoLoss" if i in lost else ""}
            for i in sorted(titles)]


def read_dahua(client: Client) -> dict:
    code, titles = client.get("/cgi-bin/configManager.cgi?action=getConfig&name=ChannelTitle")
    if code != 200 or "ChannelTitle" not in titles:
        raise RecorderError("Not a Dahua recorder (no channel list).")
    _, loss = client.get("/cgi-bin/eventManager.cgi?action=getEventIndexes&code=VideoLoss")
    _, sysinfo = client.get("/cgi-bin/magicBox.cgi?action=getSystemInfo")
    info = parse_dahua_kv(sysinfo)
    return {"kind": "recorder", "vendor": "Dahua", "model": info.get("deviceType", ""), "firmware": "",
            "channels": parse_dahua(titles, loss)}, {"titles": titles, "videoloss": loss, "sysinfo": sysinfo}


def collect(device: dict, username: str, password: str) -> tuple[dict, dict]:
    client = Client(device["ip"], device["http_port"], device["http_scheme"], username, password)
    vendor = (device.get("vendor") or "").lower()
    readers = [read_dahua, read_hikvision] if "dahua" in vendor else [read_hikvision, read_dahua]
    if "hikvision" in vendor:
        readers = [read_hikvision]
    errors = []
    for reader in readers:
        try:
            return reader(client)
        except RecorderAuthError:
            raise
        except RecorderError as exc:
            errors.append(str(exc))
    raise RecorderError(" ".join(errors) + " Only Hikvision and Dahua recorders are supported so far.")
