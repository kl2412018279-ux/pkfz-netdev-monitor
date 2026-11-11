"""Diagnosis rules that use switch data (port state, VLAN, MAC/ARP tables, PoE).

These turn "the camera does not answer" into a specific cause: port switched
off, no cable link, wrong VLAN, IP conflict, IP changed after a reset, cable errors.
"""

from dataclasses import dataclass, field

from .config import SWITCH_TYPES
from .netutil import normalize_mac, normalize_port

FACTORY_IPS = "Hikvision cameras reset to 192.168.1.64, Dahua to 192.168.1.108"


@dataclass
class Evidence:
    findings: list = field(default_factory=list)
    explains: bool = False          # a finding explains the failure better than the generic guess
    switch_id: int | None = None
    switch: str = ""
    port: str = ""
    port_info: dict | None = None
    edge_port: bool = False         # safe to suggest restarting it (not an uplink)

    def fix_actions(self) -> list[dict]:
        """Power-cycle style fixes for this device's port, if we can offer them."""
        if not (self.switch_id and self.port_info and self.edge_port) or self.port_info.get("admin_down"):
            return []
        acts = []
        if self.port_info.get("poe_power") is not None:
            acts.append(action("poe_cycle", self))
        acts.append(action("port_bounce", self))
        return acts


def action(kind: str, ev: Evidence, **params) -> dict:
    return {"kind": kind, "switch_id": ev.switch_id, "port": ev.port, **params}


def _f(severity, title, cause, steps, actions=None):
    return {"severity": severity, "title": title, "cause": cause, "steps": steps, "actions": actions or []}


def gather(device: dict, facts, reachable: bool, services_failing: bool) -> Evidence:
    ev = Evidence()
    if facts is None:
        return ev
    name, ip = device["name"], device["ip"].strip()
    sw_name = device.get("uplink_switch") or ""
    ev.switch, ev.port = sw_name, normalize_port(device.get("uplink_port"))
    sw = facts.switches.get(sw_name)
    fresh = facts.is_fresh(sw_name)
    if sw:
        ev.switch_id = sw["device"]["id"]
    if fresh and ev.port:
        ev.port_info = facts.ports.get((sw_name, ev.port))
        ev.edge_port = (sw_name, ev.port) not in facts.uplink_ports and device["device_type"] not in SWITCH_TYPES
    p = ev.port_info
    expected_vlan = (device.get("vlan") or "").strip()
    documented = (getattr(facts, "baseline_by_name", {}).get(sw_name) or {}).get(ev.port) if ev.port else None
    if not expected_vlan and documented and documented.get("link_type") == "access":
        expected_vlan = (documented.get("vlan") or "").strip()  # from the imported VLAN sheet

    mac = normalize_mac(device.get("mac"))
    arp_macs = facts.arp_ip.get(ip, set())
    if not mac and len(arp_macs) == 1 and reachable:
        mac = next(iter(arp_macs))
    locations = facts.mac_seen.get(mac, []) if mac else []
    seen_here = [loc for loc in locations if loc["switch"] == sw_name and loc["port"] == ev.port]

    # 1. IP conflict -------------------------------------------------------
    intruders = {m for m in arp_macs if m != mac} if mac else (arp_macs if len(arp_macs) > 1 else set())
    if intruders:
        who = "; ".join(facts.describe_mac(m) for m in sorted(intruders))
        ev.findings.append(_f(
            "down" if (not reachable or services_failing) else "warning",
            "IP address conflict",
            f"Another device is using {name}'s IP address {ip}: {who}. When two devices share an IP, the network "
            f"sends traffic to the wrong one, so {name} works only partly or not at all.",
            [
                "Find the other device using the details above (switch port, vendor) and give it a different, "
                "unused IP address.",
                f"Do not change {name}'s own settings: it is the other device that is in the wrong.",
                "Before giving any device an IP, check this tool's device list (or run Discovery) to make sure "
                "it is free.",
            ]))
        ev.explains = True

    # 2. The switch port the device is recorded on ---------------------------
    if fresh and ev.port and p is None:
        ev.findings.append(_f(
            "info", f"Port {ev.port} was not found on {sw_name}",
            f"The device record says it is plugged into {sw_name} port {ev.port}, but the switch has no such port.",
            ["Check the port name on the device's Edit page (for example GE0/0/7)."]))
    elif p is not None:
        poe = p.get("poe_power")
        if p.get("admin_down"):
            ev.findings.append(_f(
                "down", f"Port {ev.port} on {sw_name} is switched off",
                f"Someone disabled (shut down) this port in the switch settings, so {name} has no network "
                f"connection{' and no PoE power' if poe is not None else ''}. This is a setting, not a broken cable.",
                [
                    "If nobody switched it off on purpose, turn it back on with the button below (you approve it "
                    "first).",
                    "If it was switched off on purpose (e.g. a stolen or replaced camera), ask why before turning "
                    "it on.",
                ],
                [action("port_enable", ev)] if ev.switch_id else []))
            ev.explains = True
        elif p.get("phy") != "up":
            if not reachable or device["device_type"] in SWITCH_TYPES:
                poe_note = ""
                if poe is not None:
                    poe_note = (f" The switch is not giving it PoE power either (PoE status: "
                                f"{p.get('poe_status') or poe}), which is expected when nothing is connected.")
                ev.findings.append(_f(
                    "down", f"No cable link on {sw_name} port {ev.port}",
                    f"The switch sees nothing connected on this port.{poe_note} The cable is unplugged, cut or "
                    f"damaged, the RJ45 plug is bad, or {name} has no power.",
                    [
                        f"Go to {name}{' (' + device['location'] + ')' if device.get('location') else ''} and "
                        f"check the cable and plug at the device end.",
                        f"Check the cable is firmly in {sw_name} port {ev.port} (the port light should be on).",
                        "If the device uses its own power adapter, check the adapter.",
                        "Test with a known-good cable, or plug the device into another port to rule out the port.",
                    ]))
                ev.explains = True
        elif not reachable:
            other_ips = (facts.arp_mac.get(mac, set()) - {ip}) if mac else set()
            if expected_vlan and p.get("link_type") == "access" and p.get("pvid") and p["pvid"] != expected_vlan:
                ev.findings.append(_f(
                    "down", "Wrong VLAN on the switch port",
                    f"{name} should be in VLAN {expected_vlan}, but {sw_name} port {ev.port} is set to VLAN "
                    f"{p['pvid']}. The device has power and a cable link, but it is cut off in the wrong network "
                    f"segment, so nothing can reach it.",
                    [
                        f"Move the port back to VLAN {expected_vlan} with the button below (you approve it first).",
                        f"If VLAN {p['pvid']} was set on purpose, update the VLAN in this device's record instead.",
                    ],
                    [action("set_access_vlan", ev, vlan=expected_vlan)] if ev.switch_id and ev.edge_port else []))
                ev.explains = True
            elif seen_here and expected_vlan and all(loc["vlan"] != expected_vlan for loc in seen_here):
                ev.findings.append(_f(
                    "down", "Device is talking in the wrong VLAN",
                    f"{name} should be in VLAN {expected_vlan}, but the switch sees its traffic in VLAN "
                    f"{seen_here[0]['vlan']}. Its VLAN tag setting, or the port's VLAN setting, is wrong.",
                    ["Check the port's VLAN settings on the switch page, and the VLAN setting inside the device."]))
                ev.explains = True
            elif other_ips:
                ev.findings.append(_f(
                    "down", f"Its IP address changed to {', '.join(sorted(other_ips))}",
                    f"The switch sees {name}'s MAC address using {', '.join(sorted(other_ips))} instead of {ip}. "
                    f"Its IP was changed, most often by a factory reset ({FACTORY_IPS}).",
                    [
                        "If the change was intended, update the IP address in this device's record.",
                        "Otherwise set it back with the vendor's tool (Hikvision SADP, Dahua ConfigTool) from a "
                        "laptop on the same network.",
                    ]))
                ev.explains = True
            elif seen_here or (p.get("macs") and not mac):
                ev.findings.append(_f(
                    "down", "Connected and active, but not answering at its IP address",
                    f"{sw_name} port {ev.port} is up and the device is sending data, so power and cable are fine. "
                    f"But nothing answers at {ip}. Its IP address was probably changed (for example by a factory "
                    f"reset: {FACTORY_IPS}), or its software has crashed.",
                    [
                        "Run the vendor's search tool (Hikvision SADP, Dahua ConfigTool) on a laptop in the same "
                        "VLAN to see what IP it has now.",
                        "If it shows up with the right IP, the device software is stuck: power-cycle it (button "
                        "below, you approve it first).",
                    ],
                    ev.fix_actions()))
                ev.explains = True
            elif not p.get("macs"):
                ev.findings.append(_f(
                    "down", "Cable link is up, but the device is silent",
                    f"{sw_name} sees a cable link on port {ev.port}, but {name} is not sending any data. It is "
                    f"probably stuck while starting up (frozen firmware), or faulty.",
                    [
                        "Power-cycle the device (button below, you approve it first), then wait 2 minutes.",
                        "If it stays silent, check it on site: status lights, and try a factory reset as a last "
                        "resort.",
                    ],
                    ev.fix_actions()))
                ev.explains = True

        delta, total = p.get("error_delta"), p.get("in_errors") or 0
        if (delta is not None and delta > 50) or (total > 1000 and (delta is None or delta > 0)):
            since = f" ({delta} new since the last read)" if delta else ""
            ev.findings.append(_f(
                "warning", f"Cable errors on {sw_name} port {ev.port}",
                f"The switch has counted {total} damaged packets on this port{since}. This is almost always a bad "
                f"cable, a badly crimped RJ45 plug, water in an outdoor connector, or a cable longer than 100 m.",
                [
                    "Re-crimp or replace the RJ45 plugs at both ends.",
                    "Check outdoor connectors for water and corrosion.",
                    "If it continues, replace the cable or move the device to another switch port.",
                ]))

    # 3. Seen somewhere else than recorded -------------------------------------
    if locations and ev.port and fresh and not seen_here:
        loc = locations[0]
        wrong_vlan = not reachable and expected_vlan and loc["vlan"] != expected_vlan
        ev.findings.append(_f(
            "down" if wrong_vlan else "info",
            "Plugged into a different port than recorded",
            f"The records say {sw_name} port {ev.port}, but the switch sees {name} on {loc['switch']} port "
            f"{loc['port']} (VLAN {loc['vlan']})."
            + (f" That port is in VLAN {loc['vlan']}, but {name} should be in VLAN {expected_vlan}, which is why it "
               f"cannot be reached." if wrong_vlan else ""),
            [
                "If it was moved on purpose, update the switch and port in this device's record.",
                "Otherwise move the cable back to the recorded port." if wrong_vlan else
                "Keeping the records right makes future problems much faster to find.",
            ]))
        ev.explains = ev.explains or bool(wrong_vlan)
    return ev
