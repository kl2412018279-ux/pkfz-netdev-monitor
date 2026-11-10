"""Low-level health checks: ping, TCP port, SSH login, web page, RTSP video.

Every check returns a plain dict so it can be stored as JSON:
    {"check": "ping", "label": "Ping", "state": "ok|warn|fail|skipped|error",
     "message": "<plain language>", "technical": "<details for experts>",
     "data": {...}}
"""

import html
import ipaddress
import os
import re
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request

OK, WARN, FAIL, SKIPPED, ERROR = "ok", "warn", "fail", "skipped", "error"

IS_WINDOWS = os.name == "nt"
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")

HIGH_LATENCY_MS = 100


def result(check, label, state, message, technical="", **data):
    return {
        "check": check,
        "label": label,
        "state": state,
        "message": message,
        "technical": technical,
        "data": data,
    }


def valid_host(host: str) -> bool:
    """Accept IPv4/IPv6 addresses and plain hostnames (never anything starting with '-')."""
    host = (host or "").strip()
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return bool(_HOSTNAME_RE.match(host))


# ---------------------------------------------------------------------------
# Ping
# ---------------------------------------------------------------------------
def _ping_command(host: str, count: int, timeout_ms: int) -> list[str]:
    if IS_WINDOWS:
        return ["ping", "-n", str(count), "-w", str(timeout_ms), host]
    return ["ping", "-c", str(count), "-W", str(max(1, round(timeout_ms / 1000))), "-i", "0.2", host]


def parse_ping_output(output: str) -> tuple[int, list[float]]:
    """Return (number of real replies, list of round-trip times in ms).

    Only lines containing TTL count as replies. This matters on Windows, where
    "Reply from <gateway>: Destination host unreachable" exits with code 0
    even though the device never answered.
    """
    replies = 0
    times: list[float] = []
    for line in output.splitlines():
        if "ttl=" not in line.lower():
            continue
        replies += 1
        m = re.search(r"time\s*([=<])\s*([\d.]+)\s*ms", line, re.IGNORECASE)
        if m:
            times.append(float(m.group(2)) if m.group(1) == "=" else 0.5)
    return replies, times


def ping(host: str, count: int = 3, timeout_ms: int = 1000) -> dict:
    label = "Ping"
    if not valid_host(host):
        return result("ping", label, ERROR, "The IP address looks invalid.", f"invalid host {host!r}")
    kwargs = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW  # no flashing console windows
    try:
        proc = subprocess.run(
            _ping_command(host, count, timeout_ms),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=count * (timeout_ms / 1000 + 1) + 5,
            **kwargs,
        )
        output = proc.stdout + proc.stderr
    except FileNotFoundError:
        return result("ping", label, ERROR, "The ping tool is not available on this computer.", "ping not found")
    except subprocess.TimeoutExpired:
        output = ""

    replies, times = parse_ping_output(output)
    loss = round(100 * (count - replies) / count)
    avg = round(sum(times) / len(times), 1) if times else None
    tech = f"{replies}/{count} replies, loss {loss}%" + (f", avg {avg} ms" if avg is not None else "")
    data = {"sent": count, "received": replies, "loss_pct": loss, "avg_ms": avg}

    if replies == 0:
        return result("ping", label, FAIL, "No answer to ping. The device cannot be reached.", tech, **data)
    if replies < count:
        return result("ping", label, WARN,
                      f"Answers only sometimes ({loss}% of pings lost). The connection is unstable.", tech, **data)
    if avg is not None and avg > HIGH_LATENCY_MS:
        return result("ping", label, WARN, f"Answers, but slowly ({avg} ms). The network path may be congested.",
                      tech, **data)
    return result("ping", label, OK, "Answers ping. The device is on the network.", tech, **data)


# ---------------------------------------------------------------------------
# TCP port
# ---------------------------------------------------------------------------
def tcp_port(host: str, port: int, timeout: float = 3.0) -> tuple[str, float | None]:
    """Return ("open" | "closed" | "timeout" | "error:<msg>", connect time ms)."""
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return "open", round((time.perf_counter() - start) * 1000, 1)
    except ConnectionRefusedError:
        return "closed", None
    except (socket.timeout, TimeoutError):
        return "timeout", None
    except OSError as exc:
        return f"error:{exc}", None


def _port_problem(name: str, port: int, state: str) -> tuple[str, str]:
    if state == "closed":
        return (f"The device answered but refused the {name} connection (port {port} closed). "
                f"The {name} service is switched off or uses a different port.", f"port {port} refused")
    if state == "timeout":
        return (f"No answer on the {name} port ({port}). The device may be off, or a firewall/VLAN "
                f"is blocking it.", f"port {port} timed out")
    return f"Could not connect to the {name} port ({port}).", f"port {port}: {state}"


# ---------------------------------------------------------------------------
# SSH
# ---------------------------------------------------------------------------
def _read_banner(host: str, port: int, timeout: float) -> str:
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            return s.recv(256).decode("utf-8", "replace").strip()
    except OSError:
        return ""


def ssh_check(host: str, port: int = 22, username: str = "", password: str = "", timeout: float = 8.0) -> dict:
    label = "SSH login"
    state, _ = tcp_port(host, port, timeout=min(timeout, 4))
    if state != "open":
        msg, tech = _port_problem("SSH", port, state)
        return result("ssh", label, FAIL, msg, tech, port_state=state)

    if not username:
        banner = _read_banner(host, port, timeout=4)
        return result("ssh", label, OK if banner.startswith("SSH-") else WARN,
                      "SSH is available. Login was not tested because no username/password is linked.",
                      banner or "no SSH banner", login_tested=False)

    import paramiko  # imported lazily: slow to import

    client = paramiko.SSHClient()
    # A monitoring login: we only test that the credentials work.
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(host, port=port, username=username, password=password, timeout=timeout,
                       banner_timeout=timeout, auth_timeout=timeout, look_for_keys=False, allow_agent=False)
        banner = ""
        transport = client.get_transport()
        if transport is not None:
            banner = transport.remote_version or ""
        return result("ssh", label, OK, "SSH login works with the saved username and password.",
                      banner, login_tested=True, login_ok=True)
    except paramiko.AuthenticationException:
        return result("ssh", label, FAIL,
                      "The device rejected the saved username/password. The password may have been changed, "
                      "or the device was reset to factory settings.",
                      "authentication failed", login_tested=True, login_ok=False, auth_failed=True)
    except paramiko.SSHException as exc:
        return result("ssh", label, WARN,
                      "SSH answered but the login could not be completed. The device may be busy, "
                      "or it allows only a limited number of sessions.", f"SSH error: {exc}", login_tested=True)
    except (OSError, EOFError) as exc:
        return result("ssh", label, FAIL, "The SSH connection dropped before login finished.",
                      f"{type(exc).__name__}: {exc}", login_tested=True)
    finally:
        client.close()


# ---------------------------------------------------------------------------
# Web page (HTTP/HTTPS)
# ---------------------------------------------------------------------------
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def page_title(body: str) -> str:
    m = _TITLE_RE.search(body)
    return html.unescape(" ".join(m.group(1).split()))[:120] if m else ""


def http_fetch(host: str, port: int = 80, scheme: str = "http", timeout: float = 6.0) -> dict:
    """Fetch the device's web page. Returns {"ok", "status", "server", "title", "error", "ms"}."""
    host_part = f"[{host}]" if ":" in host else host
    url = f"{scheme}://{host_part}:{port}/"
    ctx = ssl.create_default_context()
    # Network devices use self-signed certificates; we only check the page is alive.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (network-monitor)"})
    start = time.perf_counter()
    try:
        resp = urllib.request.urlopen(req, timeout=timeout, context=ctx)
        status, headers, body = resp.status, resp.headers, resp.read(65536)
    except urllib.error.HTTPError as exc:  # 401/403/404... the web server is still alive
        status, headers, body = exc.code, exc.headers, exc.read(65536) if exc.fp else b""
    except Exception as exc:  # noqa: BLE001 - every failure means "page not working"
        reason = getattr(exc, "reason", exc)
        return {"ok": False, "status": None, "server": "", "title": "", "error": str(reason), "url": url}
    ms = round((time.perf_counter() - start) * 1000, 1)
    text = body.decode("utf-8", "replace") if body else ""
    return {"ok": True, "status": status, "server": headers.get("Server", "") if headers else "",
            "title": page_title(text), "error": "", "ms": ms, "url": url}


def http_check(host: str, port: int = 80, scheme: str = "http", timeout: float = 6.0) -> dict:
    label = "Web page"
    r = http_fetch(host, port, scheme, timeout)
    if not r["ok"]:
        err = r["error"].lower()
        if "refused" in err:
            msg = (f"The web page is not running (port {port} refused). The web service may be "
                   f"turned off or moved to another port.")
        elif "timed out" in err or "timeout" in err:
            msg = f"The web page did not answer in time (port {port}). The device may be frozen or blocked."
        else:
            msg = "The web page could not be opened."
        return result("http", label, FAIL, msg, f"{r['url']}: {r['error']}", url=r["url"])

    status = r["status"]
    title = f" ({r['title']})" if r["title"] else ""
    tech = f"{r['url']} -> HTTP {status}; server={r['server'] or '?'}; {r['ms']} ms"
    if status >= 500:
        return result("http", label, WARN, f"The web page opens but shows a server error (HTTP {status}). "
                      f"The device software may be having problems.", tech, status=status, title=r["title"],
                      url=r["url"])
    return result("http", label, OK, f"The web page opens{title}.", tech, status=status, title=r["title"],
                  server=r["server"], url=r["url"])


# ---------------------------------------------------------------------------
# RTSP (camera / recorder video stream service)
# ---------------------------------------------------------------------------
def rtsp_check(host: str, port: int = 554, timeout: float = 5.0) -> dict:
    """Send an RTSP OPTIONS request. Any RTSP reply (even 401) means the video service is alive."""
    label = "Video stream (RTSP)"
    host_part = f"[{host}]" if ":" in host else host
    request = (f"OPTIONS rtsp://{host_part}:{port}/ RTSP/1.0\r\nCSeq: 1\r\n"
               f"User-Agent: network-monitor\r\n\r\n").encode()
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(request)
            reply = s.recv(1024).decode("utf-8", "replace")
    except ConnectionRefusedError:
        msg, tech = _port_problem("video stream", port, "closed")
        return result("rtsp", label, FAIL, msg, tech)
    except (socket.timeout, TimeoutError):
        msg, tech = _port_problem("video stream", port, "timeout")
        return result("rtsp", label, FAIL, msg, tech)
    except OSError as exc:
        return result("rtsp", label, FAIL, "Could not connect to the video stream service.", str(exc))

    first = reply.splitlines()[0] if reply else ""
    m = re.match(r"RTSP/\d\.\d\s+(\d{3})", first)
    if not m:
        return result("rtsp", label, FAIL,
                      "The video port is open but the video service did not answer properly. The device "
                      "software may be frozen.", f"unexpected reply: {first!r}")
    code = int(m.group(1))
    if code in (200, 401, 403, 454):
        return result("rtsp", label, OK, "The video stream service is running.", first, code=code)
    return result("rtsp", label, WARN, f"The video service answered with an unusual code ({code}).", first,
                  code=code)
