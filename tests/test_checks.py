import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import checks

WINDOWS_OK = """
Pinging 10.0.0.5 with 32 bytes of data:
Reply from 10.0.0.5: bytes=32 time=2ms TTL=64
Reply from 10.0.0.5: bytes=32 time<1ms TTL=64
Reply from 10.0.0.5: bytes=32 time=4ms TTL=64
"""

WINDOWS_UNREACHABLE = """
Pinging 10.0.0.9 with 32 bytes of data:
Reply from 10.0.0.1: Destination host unreachable.
Request timed out.
Reply from 10.0.0.1: Destination host unreachable.
"""

LINUX_PARTIAL = """
PING 10.0.0.5 (10.0.0.5) 56(84) bytes of data.
64 bytes from 10.0.0.5: icmp_seq=1 ttl=64 time=0.412 ms
64 bytes from 10.0.0.5: icmp_seq=3 ttl=64 time=0.388 ms
"""


def test_parse_windows_ping():
    replies, times = checks.parse_ping_output(WINDOWS_OK)
    assert replies == 3
    assert times == [2.0, 0.5, 4.0]


def test_destination_unreachable_is_not_a_reply():
    assert checks.parse_ping_output(WINDOWS_UNREACHABLE) == (0, [])


def test_parse_linux_ping():
    replies, times = checks.parse_ping_output(LINUX_PARTIAL)
    assert replies == 2
    assert times == [0.412, 0.388]


def test_valid_host():
    assert checks.valid_host("192.168.1.1")
    assert checks.valid_host("core-sw-01.local")
    assert not checks.valid_host("-n 5 10.0.0.1")
    assert not checks.valid_host("10.0.0.1; del *")
    assert not checks.valid_host("")


def test_ping_rejects_bad_host():
    assert checks.ping("--help")["state"] == checks.ERROR


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_tcp_port_open_and_closed():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    try:
        assert checks.tcp_port("127.0.0.1", srv.getsockname()[1])[0] == "open"
    finally:
        srv.close()
    assert checks.tcp_port("127.0.0.1", _free_port(), timeout=1)[0] == "closed"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<html><head><title>  Hikvision &amp; Login </title></head></html>"
        self.send_response(401 if self.path == "/" else 404)
        self.send_header("Server", "App-webs/")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_http_check_alive_even_with_401():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        r = checks.http_check("127.0.0.1", server.server_port)
    finally:
        server.shutdown()
    assert r["state"] == checks.OK
    assert r["data"]["status"] == 401
    assert r["data"]["title"] == "Hikvision & Login"


def test_http_check_refused():
    r = checks.http_check("127.0.0.1", _free_port(), timeout=2)
    assert r["state"] == checks.FAIL
    assert "not running" in r["message"]


def _rtsp_server(reply: bytes):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()

    def serve():
        conn, _ = srv.accept()
        with conn:
            conn.recv(1024)
            conn.sendall(reply)
        srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]


def test_rtsp_401_means_alive():
    port = _rtsp_server(b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n\r\n")
    r = checks.rtsp_check("127.0.0.1", port)
    assert r["state"] == checks.OK


def test_rtsp_garbage_is_failure():
    port = _rtsp_server(b"HTTP/1.1 400 Bad Request\r\n\r\n")
    r = checks.rtsp_check("127.0.0.1", port)
    assert r["state"] == checks.FAIL


def test_ssh_port_closed():
    r = checks.ssh_check("127.0.0.1", _free_port(), "admin", "x", timeout=2)
    assert r["state"] == checks.FAIL
    assert r["data"]["port_state"] == "closed"
