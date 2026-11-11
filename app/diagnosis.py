"""Turn raw check results into a plain-language diagnosis.

A diagnosis is a list of findings, worst first. Each finding:
    {"severity": "down|warning|info|ok", "title": str, "cause": str, "steps": [str]}

The rules look at the device's own checks *and* at its neighbours (the switch
it plugs into, other devices on the same switch) so that one broken switch is
reported as one switch problem instead of twenty camera problems.
"""

from dataclasses import dataclass, field

from .config import RECORDER_TYPES, SWITCH_TYPES, VIDEO_TYPES
from .evidence import gather
from .recorder_rules import diagnose_analog, ip_camera_findings, recorder_findings

SEVERITY_ORDER = {"down": 0, "warning": 1, "info": 2, "ok": 3}
STATUS_FOR_SEVERITY = {"down": "down", "warning": "warning", "info": "up", "ok": "up"}


@dataclass
class NetworkContext:
    """What we know about the rest of the network during this check round."""

    reachable: dict[str, bool] = field(default_factory=dict)  # device name -> reachable?
    uplink: dict[str, str] = field(default_factory=dict)      # device name -> uplink switch name
    facts: object | None = None                               # switchdata.Facts, when switch data is available
    types: dict[str, str] = field(default_factory=dict)       # device name -> device type

    def parent_kind(self, name: str) -> str:
        t = self.types.get(name)
        if t in RECORDER_TYPES:
            return "recorder"
        return {"wireless_bridge": "wireless bridge", "router": "firewall/router"}.get(t, "switch")

    def upstream_down(self, name: str) -> str | None:
        """Return the nearest unreachable switch above this device, if any."""
        seen = set()
        current = self.uplink.get(name, "")
        while current and current not in seen:
            seen.add(current)
            if self.reachable.get(current) is False:
                # Report the highest broken switch so the user fixes the root first.
                higher = self.upstream_down(current)
                return higher or current
            current = self.uplink.get(current, "")
        return None

    def siblings(self, name: str) -> list[str]:
        sw = self.uplink.get(name, "")
        if not sw:
            return []
        return [n for n, up in self.uplink.items() if up == sw and n != name]


def _f(severity, title, cause, steps, actions=None):
    return {"severity": severity, "title": title, "cause": cause, "steps": steps, "actions": actions or []}


def _where(device) -> str:
    sw, port = device.get("uplink_switch", ""), device.get("uplink_port", "")
    if sw and port:
        return f"port {port} on switch {sw}"
    if sw:
        return f"switch {sw}"
    return "its switch"


def _unreachable(device, ctx: NetworkContext) -> dict:
    name, dtype = device["name"], device.get("device_type", "other")
    where = _where(device)

    broken_switch = ctx.upstream_down(name)
    if broken_switch:
        kind = ctx.parent_kind(broken_switch)
        return _f(
            "down",
            f"Cannot be reached because {kind} {broken_switch} is down",
            f"{name} connects through {broken_switch}, and that {kind} is not responding. The problem is "
            f"most likely the {kind}{' (or its uplink)' if kind == 'switch' else ''}, not {name} itself.",
            [
                f"Fix {kind} {broken_switch} first. Open its page in this tool to see what is wrong with it.",
                f"When {broken_switch} is back, {name} should recover by itself on the next check.",
            ],
        )

    siblings = ctx.siblings(name)
    known = [s for s in siblings if s in ctx.reachable]
    if len(known) >= 2 and all(ctx.reachable[s] is False for s in known):
        sw = device.get("uplink_switch")
        return _f(
            "down",
            f"Everything on switch {sw} is unreachable",
            f"{name} and all {len(known)} other devices on {sw} stopped answering together. When a whole "
            f"group fails at once, the cause is shared: the switch lost power, crashed, or its uplink cable "
            f"to the core switch is broken.",
            [
                f"Go to switch {sw} and check that its power and port lights are on.",
                "Check the uplink cable/fibre between this switch and the core switch.",
                "If the switch looks dead, power-cycle it (turn off, wait 10 seconds, turn on).",
            ],
        )

    if dtype in VIDEO_TYPES:
        steps = [
            f"Look at {where}: is the port light on? No light usually means the cable or the camera has no "
            f"link.",
            "Check the network cable and RJ45 plug at both ends (loose, wet, or damaged connectors are common "
            "outdoors).",
            "If the camera is powered by the switch (PoE), make sure that port is giving power. If it uses a "
            "power adapter, check the adapter.",
            "Power-cycle the camera (unplug its cable/power for 10 seconds).",
            "If it is still missing, its IP address or VLAN may have changed (for example after a factory "
            "reset). Use Discovery to scan for it.",
        ]
    elif dtype in SWITCH_TYPES:
        steps = [
            "Check that the switch has power (front panel lights on).",
            "Check the uplink cable/fibre from this switch to the core switch.",
            "If the lights are on but it still does not answer, connect a console cable to check it, or "
            "power-cycle it.",
        ]
    else:
        steps = [
            f"Check power and the network cable at {where}.",
            "Power-cycle the device.",
            "If it still does not answer, its IP address may have changed. Use Discovery to scan for it.",
        ]
    return _f(
        "down",
        f"{name} is not responding at all",
        "It does not answer ping or any of its services. Most likely causes: no power, unplugged or damaged "
        "cable, PoE port not giving power, the device has crashed, or its IP address/VLAN was changed.",
        steps,
    )


def _switch_read_problem(device, ctx, ssh) -> list[dict]:
    """For a switch: say so when its details (ports, MAC table) could not be read."""
    if device.get("device_type") not in SWITCH_TYPES or ctx.facts is None:
        return []
    sw = ctx.facts.switches.get(device["name"])
    snap = sw["snapshot"] if sw else None
    if not snap or snap["ok"] or (ssh and ssh["data"].get("auth_failed")):
        return []
    return [_f("info", "Could not read the switch's port details",
               f"{snap['error']} Port, VLAN and cable diagnosis for devices on this switch is limited until it "
               f"can be read again.",
               ["Check the switch login in Logins, and that SSH is enabled on the switch."])]


def diagnose(device: dict, results: list[dict], ctx: NetworkContext | None = None) -> list[dict]:
    ctx = ctx or NetworkContext()
    if device.get("device_type") == "analog_camera":
        return diagnose_analog(device, results, ctx)
    by = {r["check"]: r for r in results}
    ping, ssh, http, rtsp = (by.get(k) for k in ("ping", "ssh", "http", "rtsp"))
    dtype = device.get("device_type", "other")
    name = device["name"]

    def state(r):
        return r["state"] if r else "skipped"

    services = [r for r in (ssh, http, rtsp) if r and r["state"] != "skipped"]
    service_alive = any(r["state"] in ("ok", "warn") for r in services)
    ping_alive = state(ping) in ("ok", "warn")
    findings: list[dict] = []

    if not results or all(r["state"] == "skipped" for r in results):
        return [_f("info", "No checks are switched on", "Nothing is being tested for this device.",
                   ["Edit the device and tick at least Ping."])]

    if state(ping) == "error":
        findings.append(_f("info", "Ping could not run", ping["message"], ["Check the IP address of the device."]))

    reachable = ping_alive or service_alive
    services_failing = any(r["state"] == "fail" for r in services)
    ev = gather(device, ctx.facts, reachable, services_failing)
    findings.extend(_switch_read_problem(device, ctx, ssh))

    if not reachable:
        if ctx.upstream_down(name):
            return [_unreachable(device, ctx)]
        if ev.explains:
            return sorted(findings + ev.findings, key=lambda f: SEVERITY_ORDER[f["severity"]])
        return [_unreachable(device, ctx)] + findings + ev.findings

    if not ping_alive and state(ping) == "fail" and service_alive:
        findings.append(_f(
            "info",
            "Ping is blocked, but the device is working",
            "The device does not answer ping, yet its services respond. A firewall or the device's own "
            "settings are blocking ping. This is harmless.",
            ["Nothing to fix. You can switch off the Ping check for this device to stop this note."],
        ))

    if state(ping) == "warn":
        findings.append(_f(
            "warning",
            "Connection is unstable",
            f"{ping['message']} Common causes: a damaged or too-long cable, a bad RJ45 plug, a faulty switch "
            f"port, or the network link being overloaded.",
            [
                f"Check the cable and connectors between {name} and {_where(device)}.",
                "If possible, move the cable to another switch port to test the port.",
                "If many devices are slow at once, the uplink between switches may be overloaded.",
            ],
        ))

    is_video = dtype in VIDEO_TYPES
    if ev.explains:
        pass  # e.g. an IP conflict: the switch data already explains why the services fail
    elif is_video and state(http) == "fail" and state(rtsp) == "fail":
        findings.append(_f(
            "down",
            "On the network, but its software is not responding",
            f"{name} answers ping, so power and cable are fine, but both its web page and video service are "
            f"dead. The device's software (firmware) has most likely frozen.",
            [
                "Reboot the device: power-cycle it (unplug for 10 seconds) or turn its PoE port off and on.",
                "If it freezes again often, update its firmware from the vendor's website.",
                "A factory reset is the last resort. You will need to set its IP address, VLAN and password again "
                "afterwards.",
            ],
            ev.fix_actions(),
        ))
    else:
        if state(rtsp) == "fail":
            findings.append(_f(
                "down" if dtype == "ip_camera" else "warning",
                "Video stream is not working",
                f"{name} is reachable but its video service (RTSP) is not answering, so the recorder cannot get "
                f"video. Causes: RTSP turned off or moved to another port, too many viewers connected, or a "
                f"firmware glitch.",
                [
                    "Open the device's web page and check that RTSP is enabled and which port it uses.",
                    "Reboot the device.",
                    "If it keeps happening, update the firmware.",
                ],
                ev.fix_actions(),
            ))
        if state(http) == "fail":
            findings.append(_f(
                "warning",
                "Web page is not working",
                http["message"],
                [
                    "Check the web port in this tool's device settings (some devices use 8080 or HTTPS 443).",
                    "Reboot the device if the web page used to work.",
                ],
            ))
        if state(http) == "warn":
            findings.append(_f("warning", "Web page shows an error", http["message"],
                               ["Reboot the device. If the error stays, check its firmware."]))

    if ssh and ssh["state"] != "skipped":
        if ssh["data"].get("auth_failed"):
            findings.append(_f(
                "warning",
                "Saved username/password no longer works",
                "The device is reachable but rejected the login. Someone changed the password, or the device was "
                "reset to factory settings (which also resets its password).",
                [
                    "Ask whoever last worked on the device if they changed the password, then update it in "
                    "Credentials.",
                    "If the device was reset, try the vendor's default login and then set a proper password.",
                    "Do NOT keep retrying wrong passwords. Some devices lock the account after a few failures.",
                ],
            ))
        elif ssh["state"] == "fail":
            findings.append(_f(
                "warning",
                "Cannot manage the device remotely (SSH)",
                ssh["message"],
                [
                    "SSH may be switched off on this device. For Huawei switches it must be enabled on the VTY "
                    "lines (stelnet server enable).",
                    "Use the console cable to log in locally if remote access is needed now.",
                ],
            ))
        elif ssh["state"] == "warn":
            findings.append(_f("warning", "SSH responded with a problem", ssh["message"],
                               ["Try again later. If it persists, log in with the console cable."]))

    findings.extend(ev.findings)
    if dtype in SWITCH_TYPES:
        from .baseline import findings_for_switch
        findings.extend(findings_for_switch(device, ctx.facts))
    if dtype in RECORDER_TYPES:
        findings.extend(recorder_findings(device, ctx.facts))
    elif dtype == "ip_camera":
        findings.extend(ip_camera_findings(device, ctx.facts, reachable))
    if not any(f["severity"] in ("down", "warning") for f in findings):
        findings.insert(0, _f("ok", "Everything is working", "All enabled checks passed.", []))

    findings.sort(key=lambda f: SEVERITY_ORDER[f["severity"]])
    return findings


def overall_status(findings: list[dict]) -> str:
    if not findings:
        return "up"
    return STATUS_FOR_SEVERITY[findings[0]["severity"]]


def is_reachable(results: list[dict]) -> bool:
    return any(r["state"] in ("ok", "warn") for r in results)
