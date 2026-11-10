"""Network discovery: find devices on a subnet (a simple, guided Zenmap).

For each address: ping + probe common ports, then read the computer's ARP
table for MAC addresses, look up the vendor from the MAC prefix, read the
web page title, and guess what kind of device it is.
"""

import ipaddress
import os
import re
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import checks, repo

MAX_HOSTS = 1024

PORTS = {
    22: "SSH",
    23: "Telnet",
    80: "Web",
    443: "Web (HTTPS)",
    554: "Video (RTSP)",
    8000: "Hikvision SDK",
    8080: "Web (alt)",
    37777: "Dahua SDK",
}

# Starter list of MAC prefixes (OUI). Vendors own many prefixes, so an unknown
# prefix does not mean anything is wrong. Add more in data/oui_custom.csv as
# "AA:BB:CC,Vendor" lines.
OUI = {
    "00:E0:FC": "Huawei", "00:18:82": "Huawei", "00:25:9E": "Huawei", "28:6E:D4": "Huawei",
    "48:46:FB": "Huawei", "AC:85:3D": "Huawei",
    "44:19:B6": "Hikvision", "C0:56:E3": "Hikvision", "4C:BD:8F": "Hikvision", "BC:AD:28": "Hikvision",
    "28:57:BE": "Hikvision",
    "3C:EF:8C": "Dahua", "90:02:A9": "Dahua", "E0:50:8B": "Dahua",
    "00:40:8C": "Axis", "AC:CC:8E": "Axis", "B8:A4:4F": "Axis",
    "00:00:0C": "Cisco",
}

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def load_custom_oui(path) -> None:
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                parts = [p.strip() for p in line.split(",", 1)]
                if len(parts) == 2 and re.fullmatch(r"[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){2}", parts[0]):
                    OUI[parts[0].upper().replace("-", ":")] = parts[1]
    except FileNotFoundError:
        pass


def normalize_mac(mac: str) -> str:
    return mac.strip().upper().replace("-", ":")


def mac_vendor(mac: str) -> str:
    return OUI.get(normalize_mac(mac)[:8], "") if mac else ""


def parse_arp_table(output: str) -> dict[str, str]:
    """Parse `arp -a` (Windows/macOS) or `ip neigh` output into {ip: MAC}."""
    table = {}
    mac_re = r"([0-9A-Fa-f]{1,2}(?:[:-][0-9A-Fa-f]{1,2}){5})"
    for line in output.splitlines():
        ip_m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", line)
        mac_m = re.search(mac_re, line)
        if ip_m and mac_m:
            mac = ":".join(p.zfill(2) for p in re.split("[:-]", mac_m.group(1))).upper()
            if mac not in ("FF:FF:FF:FF:FF:FF", "00:00:00:00:00:00"):
                table[ip_m.group(1)] = mac
    return table


def read_arp_table() -> dict[str, str]:
    commands = [["arp", "-a"]] if os.name == "nt" else [["ip", "neigh"], ["arp", "-an"]]
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    for cmd in commands:
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=10, **kwargs)
            table = parse_arp_table(out.stdout)
            if table:
                return table
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
    return {}


def guess_type(open_ports: list[int], vendor: str, title: str, server: str) -> str:
    text = f"{vendor} {title} {server}".lower()
    if "nvr" in text:
        return "nvr"
    if "dvr" in text or "xvr" in text:
        return "dvr"
    if 554 in open_ports or 8000 in open_ports or 37777 in open_ports or any(
            v in text for v in ("hikvision", "dahua", "axis", "camera", "ipc", "webcam")):
        return "ip_camera"
    management_only = (22 in open_ports or 23 in open_ports) and not ({80, 554} & set(open_ports))
    if "huawei" in text or "cisco" in text or management_only:
        return "switch"
    return "other"


def _probe(ip: str) -> dict | None:
    ping = checks.ping(ip, count=1, timeout_ms=800)
    open_ports = []
    for port in PORTS:
        state, _ = checks.tcp_port(ip, port, timeout=0.8)
        if state == "open":
            open_ports.append(port)
    # A refused port still proves the host exists, but we only list hosts that answered something.
    if ping["state"] != "ok" and not open_ports:
        return None
    return {"ip": ip, "ping": ping["state"] == "ok", "open_ports": open_ports}


def _enrich(host: dict, arp: dict, known_by_ip: dict) -> dict:
    title = server = ""
    for port, scheme in ((80, "http"), (443, "https"), (8080, "http")):
        if port in host["open_ports"]:
            r = checks.http_fetch(host["ip"], port, scheme, timeout=4)
            if r["ok"]:
                title, server = r["title"], r["server"]
                break
    mac = arp.get(host["ip"], "")
    vendor = mac_vendor(mac)
    if not vendor:
        for name in ("Huawei", "Hikvision", "Dahua", "Axis", "Cisco"):
            if name.lower() in f"{title} {server}".lower():
                vendor = name
    host.update(
        mac=mac, vendor=vendor, title=title, server=server,
        guess=guess_type(host["open_ports"], vendor, title, server),
        port_names=[f"{p} {PORTS[p]}" for p in host["open_ports"]],
        known=known_by_ip.get(host["ip"]),
    )
    return host


def parse_network(text: str) -> ipaddress.IPv4Network:
    net = ipaddress.ip_network(text.strip(), strict=False)
    if net.version != 4:
        raise ValueError("Only IPv4 networks can be scanned.")
    if net.num_addresses > MAX_HOSTS + 2:
        raise ValueError(f"That network is too big. Scan at most {MAX_HOSTS} addresses (for example a /22).")
    return net


def start_scan(network_text: str) -> str:
    net = parse_network(network_text)
    hosts = [str(h) for h in net.hosts()] if net.num_addresses > 2 else [str(net.network_address)]
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "network": str(net), "total": len(hosts), "done": 0, "status": "running",
           "results": [], "error": ""}
    with _jobs_lock:
        _jobs[job_id] = job

    def run():
        try:
            found = []

            def probe(ip):
                r = _probe(ip)
                with _jobs_lock:
                    job["done"] += 1
                return r

            with ThreadPoolExecutor(max_workers=64) as pool:
                for r in pool.map(probe, hosts):
                    if r:
                        found.append(r)
            arp = read_arp_table()
            known_by_ip = {d["ip"]: d["name"] for d in repo.list_devices()}
            with ThreadPoolExecutor(max_workers=16) as pool:
                enriched = list(pool.map(lambda h: _enrich(h, arp, known_by_ip), found))
            enriched.sort(key=lambda h: ipaddress.ip_address(h["ip"]))
            job["results"] = enriched
            job["status"] = "done"
        except Exception as exc:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = str(exc)

    threading.Thread(target=run, name=f"scan-{job_id}", daemon=True).start()
    return job_id


def get_job(job_id: str) -> dict | None:
    with _jobs_lock:
        return _jobs.get(job_id)
