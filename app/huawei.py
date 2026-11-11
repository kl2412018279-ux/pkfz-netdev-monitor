"""Read-only data collection and approved changes on Huawei (VRP) switches over SSH.

Tested against the output format of S5300-series switches (VRP 5.x). Parsers are
deliberately lenient: anything they cannot understand is skipped, and the raw
output is kept so it can be inspected on the switch's page.
"""

import re
import time

PROMPT_RE = re.compile(r"(?:<([^<>\r\n]{1,64})>|\[(?:~|\*)?([^\[\]\r\n]{1,80})\])\s*$")
MORE_RE = re.compile(r"\s*-{2,}\s*More\s*-{2,}\s*")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x08")
YES_NO_RE = re.compile(r"\[Y/N\]\s*:?\s*$", re.I)
MAC_RE = r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"

COMMANDS = [
    ("version", "display version"),
    ("interfaces", "display interface brief"),
    ("port_vlan", "display port vlan"),
    ("mac", "display mac-address"),
    ("arp", "display arp"),
    ("poe", "display poe power-state"),
    ("lldp", "display lldp neighbor brief"),
]


class HuaweiError(Exception):
    pass


class HuaweiAuthError(HuaweiError):
    pass


def is_error(output: str) -> bool:
    return bool(re.search(r"^\s*Error\s*:", output, re.M | re.I)) or "Unrecognized command" in output


class HuaweiSession:
    """An interactive CLI session. VRP does not support SSH 'exec', so we drive the shell."""

    def __init__(self, host: str, port: int, username: str, password: str, timeout: float = 20.0):
        self.host, self.port, self.username, self.password = host, port, username, password
        self.timeout = timeout
        self.client = None
        self.chan = None
        self.sysname = ""   # e.g. ACC-SW-01
        self.prompt = ""    # current view, e.g. ACC-SW-01-GigabitEthernet0/0/1

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self) -> None:
        import paramiko

        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self.client.connect(self.host, port=self.port, username=self.username, password=self.password,
                                timeout=self.timeout, banner_timeout=self.timeout, auth_timeout=self.timeout,
                                look_for_keys=False, allow_agent=False)
        except paramiko.AuthenticationException as exc:
            raise HuaweiAuthError("The switch rejected the saved username/password.") from exc
        except (paramiko.SSHException, OSError, EOFError) as exc:
            raise HuaweiError(f"Could not open an SSH session: {exc}") from exc
        self.chan = self.client.invoke_shell(width=250, height=5000)
        self._read_until_prompt()
        self.run("screen-length 0 temporary")  # no paging

    def close(self) -> None:
        if self.client is not None:
            try:
                if self.chan is not None and not self.chan.closed:
                    self.chan.send("quit\n")
            except Exception:  # noqa: BLE001
                pass
            self.client.close()
            self.client = self.chan = None

    def _read_until_prompt(self, timeout: float | None = None) -> str:
        deadline = time.monotonic() + (timeout or self.timeout)
        buf = ""
        answered = 0
        while time.monotonic() < deadline:
            if self.chan.recv_ready():
                buf += self.chan.recv(65535).decode("utf-8", "replace")
                if MORE_RE.search(buf[-120:]):
                    buf = MORE_RE.sub("\n", buf)
                    self.chan.send(" ")
                    continue
                if YES_NO_RE.search(buf[answered:]):
                    # e.g. "The password needs to be changed. Change now? [Y/N]:" - never change anything.
                    answered = len(buf)
                    self.chan.send("N\n")
                    continue
                clean = ANSI_RE.sub("", buf).replace("\r", "")
                m = PROMPT_RE.search(clean)
                if m:
                    self.prompt = m.group(1) or m.group(2)
                    if m.group(1):
                        self.sysname = m.group(1)
                    return clean
            elif self.chan.closed or self.chan.exit_status_ready():
                raise HuaweiError("The switch closed the session.")
            else:
                time.sleep(0.05)
        raise HuaweiError("Timed out waiting for the switch to answer.")

    def run(self, command: str, timeout: float | None = None) -> str:
        self.chan.send(command + "\n")
        out = self._read_until_prompt(timeout)
        lines = out.split("\n")
        if lines and command.strip() and command.strip() in lines[0]:
            lines = lines[1:]  # echoed command
        if lines and PROMPT_RE.search(lines[-1]):
            lines = lines[:-1]  # trailing prompt
        return "\n".join(lines).strip("\n")


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------
def _is_port_name(name: str) -> bool:
    # GigabitEthernet0/0/1, XGigabitEthernet0/1/1, MultiGE0/0/1, 25GE1/0/1, 40GE0/0/1, Eth-Trunk1
    return bool(re.match(r"^(?:\d{2,3}GE|[A-Za-z][A-Za-z\-]*)\d+(?:/\d+)*(?:\.\d+)?$", name))


def parse_version(text: str) -> dict:
    out = {"model": "", "uptime": "", "software": ""}
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"^(?:Quidway|HUAWEI|Huawei)?\s*(\S.*?)\s+(?:Routing Switch\s+)?uptime is\s+(.*)$", line, re.I)
        if m and not out["model"]:
            out["model"], out["uptime"] = m.group(1).strip(), m.group(2).strip()
        m = re.search(r"Version\s+([\d.]+\s*\(.*?\))", line)
        if m and not out["software"]:
            out["software"] = m.group(1)
    return out


def parse_interface_brief(text: str) -> dict:
    """display interface brief -> {short_name: {...}}. PHY '*down' = shut down by admin."""
    from .netutil import normalize_port

    ports = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or not _is_port_name(parts[0]):
            continue
        phy, proto = parts[1], parts[2]
        if not re.match(r"^[*^]?(up|down)", phy, re.I):
            continue
        errors = [int(p) for p in parts[3:] if p.isdigit()]
        ports[normalize_port(parts[0])] = {
            "name": parts[0],
            "phy": "up" if phy.lower().lstrip("*^").startswith("up") else "down",
            "admin_down": phy.startswith("*"),
            "protocol": proto.lstrip("*^").split("(")[0],
            "in_errors": errors[-2] if len(errors) >= 2 else None,
            "out_errors": errors[-1] if len(errors) >= 2 else None,
        }
    return ports


def parse_port_vlan(text: str) -> dict:
    from .netutil import normalize_port

    out = {}
    for line in text.splitlines():
        m = re.match(r"^(\S+)\s+(access|trunk|hybrid|qinq|dot1q-tunnel|desirable|auto|default|negotiation-desirable|negotiation-auto)\s+(\d+)\s*(.*)$",
                     line.strip(), re.I)
        if m and _is_port_name(m.group(1)):
            out[normalize_port(m.group(1))] = {"link_type": m.group(2).lower(), "pvid": m.group(3),
                                              "trunk_vlans": m.group(4).strip().strip("-").strip()}
    return out


def parse_mac_table(text: str) -> list[dict]:
    from .netutil import normalize_mac, normalize_port

    out = []
    for line in text.splitlines():
        m = re.match(rf"^\s*({MAC_RE})\s+(\d+)(?:/\S*)?\s+(.*)$", line)
        if not m:
            continue
        rest = m.group(3).split()
        port = next((p for p in rest if _is_port_name(p)), "")
        mtype = next((p for p in rest if p.lower() in ("dynamic", "static", "sticky", "security", "blackhole",
                                                         "authen", "mux")), "")
        if port:
            out.append({"mac": normalize_mac(m.group(1)), "vlan": m.group(2), "port": normalize_port(port),
                        "type": mtype})
    return out


def parse_arp(text: str) -> list[dict]:
    from .netutil import normalize_mac, normalize_port

    out = []
    for line in text.splitlines():
        m = re.match(rf"^\s*(\d{{1,3}}(?:\.\d{{1,3}}){{3}})\s+({MAC_RE})\s+(.*)$", line)
        if not m:
            continue
        rest = m.group(3).split()
        iface = next((p for p in reversed(rest) if _is_port_name(p)), "")
        etype = next((p for p in rest if re.match(r"^[IDS](-\d+)?$", p)), "")
        out.append({"ip": m.group(1), "mac": normalize_mac(m.group(2)), "interface": normalize_port(iface),
                    "type": etype[:1]})
    return out


def parse_poe(text: str) -> tuple[bool, dict]:
    """display poe power-state -> (supported, {port: {"power": "on"/"off", "status": str}})."""
    from .netutil import normalize_port

    if is_error(text) or not text.strip():
        return False, {}
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2 or not _is_port_name(parts[0]):
            continue
        low = [p.lower() for p in parts[1:]]
        power = next((p for p in low if p in ("on", "off")), None)
        rest = parts[1 + low.index(power) + 1:] if power else parts[1:]
        status = " ".join(t for t in rest if t.lower() not in ("enable", "disable", "low", "high", "critical"))
        out[normalize_port(parts[0])] = {"power": power, "status": status}
    return bool(out), out


def parse_lldp_brief(text: str) -> list[dict]:
    from .netutil import normalize_port

    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and _is_port_name(parts[0]) and not parts[0].lower().startswith("local"):
            neighbor_port = parts[2] if _is_port_name(parts[2]) else ""
            out.append({"port": normalize_port(parts[0]), "neighbor": parts[1],
                        "neighbor_port": normalize_port(neighbor_port)})
    return out


def build_snapshot(raw: dict, sysname: str = "") -> dict:
    """Combine parsed command outputs into one per-port view of the switch."""
    interfaces = parse_interface_brief(raw.get("interfaces", ""))
    vlans = parse_port_vlan(raw.get("port_vlan", ""))
    macs = parse_mac_table(raw.get("mac", ""))
    poe_supported, poe = parse_poe(raw.get("poe", ""))
    lldp = parse_lldp_brief(raw.get("lldp", ""))

    ports = {}
    for short, info in interfaces.items():
        if short.lower().startswith(("vlanif", "null", "loopback", "meth", "nul")):
            continue
        p = dict(info)
        p.update(vlans.get(short, {"link_type": "", "pvid": "", "trunk_vlans": ""}))
        p["poe_power"] = poe.get(short, {}).get("power")
        p["poe_status"] = poe.get(short, {}).get("status", "")
        p["lldp"] = next((n for n in lldp if n["port"] == short), None)
        p["macs"] = [{"mac": m["mac"], "vlan": m["vlan"]} for m in macs if m["port"] == short]
        ports[short] = p
    return {
        "sysname": sysname,
        "version": parse_version(raw.get("version", "")),
        "ports": ports,
        "arp": parse_arp(raw.get("arp", "")),
        "poe_supported": poe_supported,
        "lldp": lldp,
        "warnings": [] if ports else ["Could not read the port list. Check the raw output below."],
    }


def collect(host: str, port: int, username: str, password: str) -> tuple[dict, dict]:
    """Log in, run read-only 'display' commands, and return (snapshot, raw outputs)."""
    raw = {}
    with HuaweiSession(host, port, username, password) as s:
        for key, command in COMMANDS:
            raw[key] = s.run(command, timeout=60)
        sysname = s.sysname
    return build_snapshot(raw, sysname), raw


def apply_steps(host: str, port: int, username: str, password: str,
                steps: list[tuple[list[str], float]], rollback: list[str] | None = None) -> str:
    """Run approved configuration commands. Stops at the first error and tries the rollback commands."""
    transcript = []
    with HuaweiSession(host, port, username, password) as s:
        def send(cmd):
            prompt = s.prompt
            out = s.run(cmd)
            transcript.append(f"[{prompt}] {cmd}" + (f"\n{out}" if out.strip() else ""))
            return out

        try:
            for commands, wait in steps:
                for cmd in commands:
                    if is_error(send(cmd)):
                        raise HuaweiError(f"The switch rejected the command '{cmd}'.")
                if wait:
                    transcript.append(f"... waiting {wait:g} seconds ...")
                    time.sleep(wait)
        except HuaweiError as exc:
            transcript.append(f"!!! {exc}")
            if rollback:
                transcript.append("!!! Trying to undo the change !!!")
                for cmd in rollback:
                    try:
                        send(cmd)
                    except HuaweiError:
                        break
            raise HuaweiError("\n".join(transcript))
    return "\n".join(transcript)
