"""Fixes that change a switch. Each one is only ever run after a person approves it.

Every action is planned first (what it does, the exact commands, what could go
wrong, safety blocks), shown to the user, and run only when they confirm.
Everything is recorded in the actions history and the activity log.
"""

import json
import logging
import re
import threading

from . import db, huawei, repo, switchdata
from .db import now
from .netutil import normalize_port
from .vault import vault

log = logging.getLogger(__name__)

KINDS = {
    "port_enable": {
        "short": "Turn on",
        "label": "Turn the switch port back on",
        "what": "Re-enables a port that was switched off (shut down) in the switch settings.",
        "impact": "The device on this port gets its network connection (and PoE power) back. Nothing else is "
                  "affected.",
    },
    "port_bounce": {
        "short": "Restart port",
        "label": "Restart the switch port",
        "what": "Switches the port off for 5 seconds and back on. Fixes a stuck network link.",
        "impact": "The device on this port loses its connection for about 5 to 10 seconds. A camera stops "
                  "recording during that time.",
    },
    "poe_cycle": {
        "short": "PoE restart",
        "label": "Power-cycle the device (PoE off and on)",
        "what": "Cuts the PoE power on the port for 10 seconds, then turns it back on. This is the same as "
                "unplugging the device and plugging it back in. It reboots a frozen camera.",
        "impact": "The device restarts. A camera is offline (no recording) for about 1 to 2 minutes while it "
                  "boots.",
    },
    "set_access_vlan": {
        "short": "Set VLAN {vlan}",
        "label": "Move the port to VLAN {vlan}",
        "what": "Changes the port's VLAN to {vlan}, so the device is back in the right network segment.",
        "impact": "Only this port changes. The change is active immediately but is NOT saved to the switch's "
                  "startup configuration: if the switch restarts, the old VLAN comes back until someone runs "
                  "'save'.",
    },
}

_running_switches: set[int] = set()
_lock = threading.Lock()


def plan(kind: str, switch_id: int, port: str, vlan: str = "", facts=None) -> dict:
    """Describe an action and check whether it is safe. Never changes anything."""
    blocked, warnings = [], []
    spec = KINDS.get(kind)
    switch = repo.get_device(switch_id) if switch_id else None
    port = normalize_port(port)
    if not spec:
        return {"blocked": ["Unknown action."], "kind": kind}
    if not switch:
        return {"blocked": ["That switch no longer exists."], "kind": kind}

    devices = repo.list_devices()
    facts = facts or switchdata.build_facts(devices)
    p = facts.ports.get((switch["name"], port))
    long_name = (p or {}).get("name") or port

    if not facts.is_fresh(switch["name"]):
        blocked.append(f"There is no recent data from {switch['name']}. Use \"Read switch now\" on its page first.")
    elif p is None:
        blocked.append(f"Port {port} does not exist on {switch['name']}.")
    if not switch.get("demo_scenario"):
        if not switch.get("credential_id"):
            blocked.append(f"{switch['name']} has no login linked.")
        if not vault.unlocked:
            blocked.append("The vault is locked.")

    uplink = (switch["name"], port) in facts.uplink_ports
    if kind != "port_enable" and uplink:
        blocked.append(f"Port {port} connects to another switch (or carries many devices). Turning it off would "
                       f"cut off everything behind it, possibly including this tool's own access. This must be "
                       f"done on site by someone senior.")
    if p is not None:
        if kind == "port_enable" and not p.get("admin_down"):
            blocked.append(f"Port {port} is already switched on.")
        if kind in ("port_bounce", "poe_cycle") and p.get("admin_down"):
            blocked.append(f"Port {port} is switched off. Turn it on instead.")
        if kind == "poe_cycle" and p.get("poe_power") is None:
            blocked.append(f"Port {port} does not supply PoE power, so it cannot power-cycle the device. Use "
                           f"\"Restart the switch port\" instead, or unplug the device's power adapter on site.")
        if kind == "set_access_vlan":
            if not re.fullmatch(r"\d{1,4}", vlan or "") or not 1 <= int(vlan) <= 4094:
                blocked.append("The VLAN must be a number from 1 to 4094.")
            if p.get("link_type") != "access":
                blocked.append(f"Port {port} is a '{p.get('link_type') or 'unknown'}' port, not a simple access "
                               f"port. Changing it needs an expert.")
            elif p.get("pvid") == vlan:
                blocked.append(f"Port {port} is already in VLAN {vlan}.")

    on_port = switchdata.port_neighbours(facts, switch["name"], port) if p else []
    recorded = [d["name"] for d in devices
                if d.get("uplink_switch") == switch["name"] and normalize_port(d.get("uplink_port")) == port]
    affected = sorted(set(on_port) | set(recorded))
    if len(set(on_port)) > 1:
        warnings.append(f"More than one device is seen on this port ({', '.join(on_port)}). All of them are "
                        f"affected.")
    with _lock:
        if switch_id in _running_switches:
            blocked.append(f"Another fix is already running on {switch['name']}. Wait for it to finish.")

    iface = f"interface {long_name}"
    steps, rollback = [], []
    if kind == "port_enable":
        steps = [(["system-view", iface, "undo shutdown", "return"], 0)]
    elif kind == "port_bounce":
        steps = [(["system-view", iface, "shutdown"], 5), (["undo shutdown", "return"], 0)]
        rollback = ["system-view", iface, "undo shutdown", "return"]
    elif kind == "poe_cycle":
        steps = [(["system-view", iface, "undo poe enable"], 10), (["poe enable", "return"], 0)]
        rollback = ["system-view", iface, "poe enable", "return"]
    elif kind == "set_access_vlan":
        steps = [(["system-view", iface, f"port default vlan {vlan}", "return"], 0)]

    fmt = {"vlan": vlan}
    return {
        "kind": kind, "label": spec["label"].format(**fmt), "what": spec["what"].format(**fmt),
        "impact": spec["impact"], "switch": switch, "port": port, "port_info": p, "vlan": vlan,
        "affected": affected, "steps": steps, "rollback": rollback,
        "commands": [c for cmds, wait in steps for c in cmds + ([f"(wait {wait} seconds)"] if wait else [])],
        "blocked": blocked, "warnings": warnings,
    }


def start(kind: str, switch_id: int, port: str, vlan: str = "", device_name: str = "") -> int:
    """Record an approved action and run it in the background. Returns the action id."""
    p = plan(kind, switch_id, port, vlan)
    if p["blocked"]:
        raise ValueError(" ".join(p["blocked"]))
    switch = p["switch"]
    with db.db() as conn:
        action_id = conn.execute(
            "INSERT INTO actions(created_at, kind, switch_id, switch_name, port, device_name, params, commands, status)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'running')",
            (now(), kind, switch_id, switch["name"], p["port"], device_name, json.dumps({"vlan": vlan}),
             "\n".join(p["commands"]))).lastrowid
    db.audit("fix_approved", f"#{action_id} {p['label']} on {switch['name']} {p['port']}"
                             + (f" for {device_name}" if device_name else ""))
    with _lock:
        _running_switches.add(switch_id)
    threading.Thread(target=_run, args=(action_id, p), name=f"action-{action_id}", daemon=True).start()
    return action_id


def _finish(action_id: int, status: str, output: str) -> None:
    with db.db() as conn:
        conn.execute("UPDATE actions SET status=?, output=?, finished_at=? WHERE id=?",
                     (status, output, now(), action_id))
    db.audit(f"fix_{status}", f"#{action_id}")


def _run(action_id: int, p: dict) -> None:
    switch = p["switch"]
    try:
        if switch.get("demo_scenario"):
            import time

            from . import demo
            time.sleep(2)
            fixed = demo.apply_fix(p["kind"], switch, p["port"], repo.list_devices())
            output = "\n".join(f"[{switch['name']}] {c}" for c in p["commands"])
            output += "\n\n(Simulated demo switch: no real commands were sent.)"
            if fixed:
                output += f"\nResult: {fixed} recovered."
        else:
            cred = repo.get_credential(switch["credential_id"])
            output = huawei.apply_steps(switch["ip"], switch["ssh_port"], cred["username"],
                                        vault.decrypt(cred["secret"]), p["steps"], p["rollback"])
        _finish(action_id, "done", output)
    except Exception as exc:  # noqa: BLE001
        log.warning("action %s failed: %s", action_id, exc)
        _finish(action_id, "failed", str(exc))
    finally:
        with _lock:
            _running_switches.discard(switch["id"])
    _follow_up(switch, p)


def _follow_up(switch: dict, p: dict) -> None:
    """Re-read the switch and re-check the affected devices so the result shows up quickly."""
    from .monitor import monitor

    def recheck():
        try:
            switchdata.collect_switch(switch)
            for d in repo.list_devices():
                if d["name"] in p["affected"]:
                    monitor.check_one(d["id"])
        except Exception:  # noqa: BLE001
            log.exception("follow-up check failed")

    delay = 3 if switch.get("demo_scenario") else (90 if p["kind"] == "poe_cycle" else 20)
    threading.Timer(delay, recheck).start()


def get_action(action_id: int) -> dict | None:
    with db.db() as conn:
        row = conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()
    return dict(row) if row else None


def list_actions(limit: int = 100) -> list[dict]:
    with db.db() as conn:
        rows = conn.execute("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        vlan = json.loads(d["params"] or "{}").get("vlan", "")
        d["label"] = KINDS.get(d["kind"], {}).get("label", d["kind"]).format(vlan=vlan)
        out.append(d)
    return out
