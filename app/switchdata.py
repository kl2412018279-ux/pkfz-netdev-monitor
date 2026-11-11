"""Collect, store and combine what the switches report (ports, MAC/ARP tables, PoE, LLDP)."""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import authguard, config, db, discovery, huawei, recorders, repo
from .db import now
from .netutil import normalize_mac, normalize_port
from .vault import vault

log = logging.getLogger(__name__)
DEFAULT_SWITCH_INTERVAL = 300


def get_switch_interval() -> int:
    try:
        return max(60, int(db.get_setting("switch_interval", str(DEFAULT_SWITCH_INTERVAL))))
    except ValueError:
        return DEFAULT_SWITCH_INTERVAL


def is_collectable(device: dict) -> bool:
    """Huawei (or unspecified vendor) switches with a login, or demo switches."""
    if device["device_type"] not in config.SWITCH_TYPES or not device["enabled"]:
        return False
    if device.get("demo_scenario"):
        return True
    vendor = (device.get("vendor") or "").lower()
    return bool(device.get("credential_id")) and (not vendor or "huawei" in vendor or "quidway" in vendor)


def is_recorder_collectable(device: dict) -> bool:
    """NVR/DVR with a login (Hikvision or Dahua, or vendor not set), or demo recorders."""
    if device["device_type"] not in config.RECORDER_TYPES or not device["enabled"]:
        return False
    if device.get("demo_scenario"):
        return True
    vendor = (device.get("vendor") or "").lower()
    return bool(device.get("credential_id")) and (not vendor or "hikvision" in vendor or "dahua" in vendor)


# ---------------------------------------------------------------------------
# Storage (one latest snapshot per device: switches and recorders)
# ---------------------------------------------------------------------------
def store_snapshot(device_id: int, ok: bool, error: str, data: dict | None, raw: dict | None) -> None:
    previous = get_snapshot(device_id)
    if ok and data and "ports" in data and previous and previous["ok"]:
        old_ports = previous["data"].get("ports", {})
        for name, port in data["ports"].items():
            old = old_ports.get(name, {})
            if port.get("in_errors") is not None and old.get("in_errors") is not None:
                port["error_delta"] = max(0, port["in_errors"] - old["in_errors"])
    if not ok and previous and previous["ok"]:
        # Keep the last good data so the page still shows something, but mark the failure.
        data, raw = previous["data"], previous["raw"]
    with db.db() as conn:
        conn.execute(
            "INSERT INTO switch_snapshots(device_id, collected_at, ok, error, data, raw, good_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET collected_at=excluded.collected_at, "
            "ok=excluded.ok, error=excluded.error, data=excluded.data, raw=excluded.raw, "
            "good_at=COALESCE(excluded.good_at, switch_snapshots.good_at)",
            (device_id, now(), 1 if ok else 0, error, json.dumps(data or {}), json.dumps(raw or {}),
             time.time() if ok else None),
        )


def _row(row) -> dict:
    d = dict(row)
    d["data"] = json.loads(d["data"] or "{}")
    d["raw"] = json.loads(d["raw"] or "{}")
    d["ok"] = bool(d["ok"])
    return d


def get_snapshot(device_id: int) -> dict | None:
    with db.db() as conn:
        row = conn.execute("SELECT * FROM switch_snapshots WHERE device_id = ?", (device_id,)).fetchone()
    return _row(row) if row else None


def all_snapshots() -> dict[int, dict]:
    with db.db() as conn:
        rows = conn.execute("SELECT * FROM switch_snapshots").fetchall()
    return {r["device_id"]: _row(r) for r in rows}


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------
def collect_switch(device: dict, all_devices: list[dict] | None = None, force: bool = False) -> dict:
    """Read a switch. force=True (the "Read switch now" button) tries even during a login pause."""
    if device.get("demo_scenario"):
        from . import demo
        ok, error, data = demo.simulate_switch(device, all_devices or repo.list_devices())
        store_snapshot(device["id"], ok, error, data, {"note": "Simulated demo switch: no real commands sent."})
        return get_snapshot(device["id"])

    cred = repo.get_credential(device["credential_id"]) if device.get("credential_id") else None
    if not cred:
        store_snapshot(device["id"], False, "No login linked to this switch.", None, None)
    elif not vault.unlocked:
        store_snapshot(device["id"], False, "The vault is locked.", None, None)
    elif not force and authguard.paused(device, cred):
        store_snapshot(device["id"], False, authguard.message(authguard.paused(device, cred)), None, None)
    else:
        try:
            data, raw = huawei.collect(device["ip"], device["ssh_port"], cred["username"], vault.decrypt(cred["secret"]))
            store_snapshot(device["id"], True, "", data, raw)
            authguard.clear(device)
        except huawei.HuaweiAuthError as exc:
            authguard.record_failure(device, cred)
            store_snapshot(device["id"], False, str(exc), None, None)
        except Exception as exc:  # noqa: BLE001
            log.warning("switch read failed for %s: %s", device["name"], exc)
            store_snapshot(device["id"], False, f"Could not read the switch: {exc}", None, None)
    return get_snapshot(device["id"])


def collect_recorder(device: dict, all_devices: list[dict] | None = None, force: bool = False) -> dict:
    """Read a recorder. force=True (the "Read recorder now" button) tries even during a login pause."""
    if device.get("demo_scenario"):
        from . import demo
        ok, error, data = demo.simulate_recorder(device, all_devices or repo.list_devices())
        store_snapshot(device["id"], ok, error, data, {"note": "Simulated demo recorder: no real requests sent."})
        return get_snapshot(device["id"])
    cred = repo.get_credential(device["credential_id"]) if device.get("credential_id") else None
    if not cred:
        store_snapshot(device["id"], False, "No login linked to this recorder.", None, None)
    elif not vault.unlocked:
        store_snapshot(device["id"], False, "The vault is locked.", None, None)
    elif not force and authguard.paused(device, cred):
        store_snapshot(device["id"], False, authguard.message(authguard.paused(device, cred)), None, None)
    else:
        try:
            data, raw = recorders.collect(device, cred["username"], vault.decrypt(cred["secret"]))
            store_snapshot(device["id"], True, "", data, raw)
            authguard.clear(device)
        except recorders.RecorderAuthError as exc:
            authguard.record_failure(device, cred)
            store_snapshot(device["id"], False, str(exc), None, None)
        except Exception as exc:  # noqa: BLE001
            log.warning("recorder read failed for %s: %s", device["name"], exc)
            store_snapshot(device["id"], False, str(exc), None, None)
    return get_snapshot(device["id"])


def collect_recorders(devices: list[dict]) -> int:
    targets = [d for d in devices if is_recorder_collectable(d)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda d: collect_recorder(d, devices), targets))
    return len(targets)


def collect_all(devices: list[dict]) -> int:
    targets = [d for d in devices if is_collectable(d)]
    with ThreadPoolExecutor(max_workers=4) as pool:  # switches allow only a few SSH sessions at once
        list(pool.map(lambda d: collect_switch(d, devices), targets))
    return len(targets)


# ---------------------------------------------------------------------------
# Network facts: one combined view used by the diagnosis
# ---------------------------------------------------------------------------
@dataclass
class Facts:
    switches: dict[str, dict] = field(default_factory=dict)        # switch name -> {"device", "snapshot", "fresh"}
    ports: dict[tuple[str, str], dict] = field(default_factory=dict)
    mac_seen: dict[str, list[dict]] = field(default_factory=dict)  # MAC -> [{"switch","port","vlan"}] (edge ports)
    arp_ip: dict[str, set] = field(default_factory=dict)           # IP -> {MAC}
    arp_mac: dict[str, set] = field(default_factory=dict)          # MAC -> {IP}
    uplink_ports: set = field(default_factory=set)                 # {(switch, port)}
    mac_names: dict[str, str] = field(default_factory=dict)        # MAC -> inventory device name
    recorders: dict[str, dict] = field(default_factory=dict)       # recorder name -> {"device","snapshot","fresh"}
    channel_by_ip: dict[str, list] = field(default_factory=dict)   # camera IP -> [(recorder name, channel)]
    baselines: dict[int, dict] = field(default_factory=dict)       # switch id -> documented port settings
    baseline_by_name: dict[str, dict] = field(default_factory=dict)  # switch name -> documented port settings

    def channel(self, recorder: str, number: str) -> dict | None:
        r = self.recorders.get(recorder)
        if not r or not r["fresh"]:
            return None
        # Analog cameras sit on the recorder's own (non-IP) channels.
        return next((c for c in r["snapshot"]["data"].get("channels", [])
                     if c.get("kind") != "ip" and recorders.channel_number(c["id"]) == recorders.channel_number(number)),
                    None)

    def is_fresh(self, switch: str) -> bool:
        s = self.switches.get(switch)
        return bool(s and s["fresh"])

    def describe_mac(self, mac: str) -> str:
        parts = []
        name = self.mac_names.get(mac)
        parts.append(f"{name} ({mac})" if name else f"an unknown device with MAC {mac}")
        vendor = discovery.mac_vendor(mac)
        if vendor and not name:
            parts.append(f"made by {vendor}")
        locs = self.mac_seen.get(mac, [])
        if locs:
            parts.append(f"plugged into {locs[0]['switch']} port {locs[0]['port']}")
        return ", ".join(parts)


def build_facts(devices: list[dict], snapshots: dict[int, dict] | None = None) -> Facts:
    snapshots = all_snapshots() if snapshots is None else snapshots
    max_age = get_switch_interval() * 3 + 60
    facts = Facts()
    from . import baseline
    facts.baselines = baseline.all_baselines()
    names = {d["id"]: d["name"] for d in devices}
    facts.baseline_by_name = {names[i]: b for i, b in facts.baselines.items() if i in names}
    for d in devices:
        mac = normalize_mac(d.get("mac"))
        if mac:
            facts.mac_names[mac] = d["name"]

    # Ports leading to another switch in the inventory are uplinks, not edge ports.
    for d in devices:
        if d["device_type"] in config.SWITCH_TYPES and d.get("uplink_switch") and d.get("uplink_port"):
            facts.uplink_ports.add((d["uplink_switch"], normalize_port(d["uplink_port"])))

    by_id = {d["id"]: d for d in devices}
    for device_id, snap in snapshots.items():
        d = by_id.get(device_id)
        if not d or not snap.get("good_at"):
            continue
        data = snap["data"]
        if data.get("kind") == "recorder":
            rec_age = max(config.DEFAULT_CHECK_INTERVAL, int(db.get_setting("check_interval", "60") or 60)) * 3 + 60
            fresh = snap["ok"] and (time.time() - snap["good_at"]) <= rec_age
            facts.recorders[d["name"]] = {"device": d, "snapshot": snap, "fresh": fresh}
            if fresh:
                for ch in data.get("channels", []):
                    if ch.get("ip"):
                        facts.channel_by_ip.setdefault(ch["ip"], []).append((d["name"], ch))
            continue
        fresh = snap["ok"] and (time.time() - snap["good_at"]) <= max_age
        facts.switches[d["name"]] = {"device": d, "snapshot": snap, "fresh": fresh}
        if not fresh:
            continue
        for short, port in data.get("ports", {}).items():
            facts.ports[(d["name"], short)] = port
            if port.get("lldp") or port.get("link_type") in ("trunk", "hybrid") or len(port.get("macs", [])) > 4:
                facts.uplink_ports.add((d["name"], short))
        for short, port in data.get("ports", {}).items():
            if (d["name"], short) in facts.uplink_ports:
                continue
            for m in port.get("macs", []):
                facts.mac_seen.setdefault(m["mac"], []).append({"switch": d["name"], "port": short, "vlan": m["vlan"]})
        for entry in data.get("arp", []):
            if entry["mac"]:
                facts.arp_ip.setdefault(entry["ip"], set()).add(entry["mac"])
                facts.arp_mac.setdefault(entry["mac"], set()).add(entry["ip"])
    return facts


def port_neighbours(facts: Facts, switch: str, port: str) -> list[str]:
    """Names (or MACs) of what is plugged into a switch port, for display."""
    p = facts.ports.get((switch, port)) or {}
    out = []
    for m in p.get("macs", []):
        name = facts.mac_names.get(m["mac"])
        vendor = discovery.mac_vendor(m["mac"])
        out.append(name or f"{m['mac']}{' (' + vendor + ')' if vendor else ''}")
    return out
