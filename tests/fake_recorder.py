"""A fake Hikvision ISAPI recorder with HTTP Digest authentication, for tests."""

import hashlib
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NS = 'xmlns="http://www.hikvision.com/ver20/XMLSchema"'

DEVICE_INFO = f"""<?xml version="1.0" encoding="UTF-8"?>
<DeviceInfo version="2.0" {NS}><deviceName>DVR</deviceName><model>DS-7216HQHI-K1</model>
<firmwareVersion>V4.30.085</firmwareVersion></DeviceInfo>"""

ANALOG = f"""<?xml version="1.0" encoding="UTF-8"?>
<VideoInputChannelList version="2.0" {NS}>
<VideoInputChannel><id>1</id><inputPort>1</inputPort><videoInputEnabled>true</videoInputEnabled>
<name>Loading bay 1</name><videoFormat>PAL</videoFormat><resDesc>1080P25</resDesc></VideoInputChannel>
<VideoInputChannel><id>2</id><inputPort>2</inputPort><videoInputEnabled>true</videoInputEnabled>
<name>Loading bay 2</name><videoFormat>PAL</videoFormat><resDesc>NO VIDEO</resDesc></VideoInputChannel>
<VideoInputChannel><id>3</id><inputPort>3</inputPort><videoInputEnabled>false</videoInputEnabled>
<name>Camera 03</name><resDesc>NO VIDEO</resDesc></VideoInputChannel>
</VideoInputChannelList>"""

IP_NAMES = f"""<?xml version="1.0" encoding="UTF-8"?>
<InputProxyChannelList version="2.0" {NS}>
<InputProxyChannel><id>1</id><name>Gate A pole 1</name><sourceInputPortDescriptor>
<ipAddress>10.10.20.101</ipAddress></sourceInputPortDescriptor></InputProxyChannel>
<InputProxyChannel><id>2</id><name>Gate A pole 6</name><sourceInputPortDescriptor>
<ipAddress>10.10.20.106</ipAddress></sourceInputPortDescriptor></InputProxyChannel>
</InputProxyChannelList>"""

IP_STATUS = f"""<?xml version="1.0" encoding="UTF-8"?>
<InputProxyChannelStatusList version="2.0" {NS}>
<InputProxyChannelStatus><id>1</id><sourceInputPortDescriptor><proxyProtocol>HIKVISION</proxyProtocol>
<ipAddress>10.10.20.101</ipAddress><managePortNo>8000</managePortNo></sourceInputPortDescriptor>
<online>true</online><chanDetectResult>connect</chanDetectResult></InputProxyChannelStatus>
<InputProxyChannelStatus><id>2</id><sourceInputPortDescriptor><proxyProtocol>HIKVISION</proxyProtocol>
<ipAddress>10.10.20.106</ipAddress></sourceInputPortDescriptor>
<online>false</online><chanDetectResult>userNameOrPasswordError</chanDetectResult></InputProxyChannelStatus>
</InputProxyChannelStatusList>"""

PATHS = {"/ISAPI/System/deviceInfo": DEVICE_INFO, "/ISAPI/System/Video/inputs/channels": ANALOG,
         "/ISAPI/ContentMgmt/InputProxy/channels": IP_NAMES, "/ISAPI/ContentMgmt/InputProxy/channels/status": IP_STATUS}

REALM, NONCE = "DS-7216HQHI", "abc123nonce"


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class FakeRecorder:
    def __init__(self, username="admin", password="Dvr@1234"):
        user, pw = username, password

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _authorized(self):
                h = self.headers.get("Authorization", "")
                if not h.startswith("Digest "):
                    return False
                f = dict(re.findall(r'(\w+)="?([^",]+)"?', h[7:]))
                if f.get("username") != user:
                    return False
                ha1 = _md5(f"{user}:{REALM}:{pw}")
                ha2 = _md5(f"GET:{f.get('uri')}")
                expected = _md5(f"{ha1}:{f.get('nonce')}:{f.get('nc')}:{f.get('cnonce')}:{f.get('qop')}:{ha2}")
                return f.get("response") == expected

            def do_GET(self):
                if not self._authorized():
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", f'Digest realm="{REALM}", qop="auth", nonce="{NONCE}"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = PATHS.get(self.path)
                self.send_response(200 if body else 404)
                data = (body or "not found").encode()
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
