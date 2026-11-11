"""Documented port settings ("how each switch port should be set up").

Import the company's VLAN sheet once. Every time a switch is read, its live port
settings (link type, VLAN, allowed trunk VLANs) are compared with the sheet, and
any port that no longer matches is reported in plain language. The sheet is also
used as the expected VLAN for devices plugged into those ports.

Accepted formats:
- the sheet as copied from Excel: blocks starting with a line like
  "3)  <device>  SW-FLOOR-01  <location>  192.168.1.2", followed by rows
  "<n>  GE 1/0/1  Access  110  <trunk VLANs>"
- a simple CSV with columns: switch, port, link_type, vlan, trunk_vlans
"""

import csv
import io
import re

from . import db, repo
from .db import now
from .netutil import normalize_port

PORT_TOKEN = re.compile(r"^(?:X?GE|Gi|XGi|GigabitEthernet|XGigabitEthernet|Eth|Ethernet|\d{2,3}GE|MultiGE)\s*\d+(?:/\d+)+$",
                        re.I)
IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
DYNAMIC = {"desirable", "auto", "negotiation-desirable", "negotiation-auto"}


def norm_link_type(text: str) -> str:
    t = (text or "").strip().lower()
    return t.replace("negotiation-", "")


def vlan_ranges(text: str) -> list[tuple[int, int]]:
    """'10 -12 & 100 - 109', '1,  20,  10 - 12', '1 10-13 20 100-110' -> merged ranges."""
    pairs = []
    for a, b in re.findall(r"(\d+)\s*(?:-\s*(\d+))?", (text or "").replace("to", "-")):
        lo, hi = int(a), int(b) if b else int(a)
        pairs.append((min(lo, hi), max(lo, hi)))
    pairs.sort()
    merged: list[tuple[int, int]] = []
    for lo, hi in pairs:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def ranges_text(r: list[tuple[int, int]]) -> str:
    return " ".join(f"{a}" if a == b else f"{a}-{b}" for a, b in r) or "(none)"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
def _cells(line: str) -> list[str]:
    parts = line.split("\t") if "\t" in line else re.split(r"\s{2,}", line)
    return [p.strip() for p in parts]


def parse_sheet(text: str) -> list[dict]:
    """Return [{"title", "name", "ip", "ports": [{"port","link_type","vlan","trunk"}]}]."""
    text = text.lstrip("﻿")
    first = text.strip().splitlines()[0].lower() if text.strip() else ""
    if first.startswith("switch") and "port" in first and "," in first:
        return _parse_csv(text)
    blocks, cur = [], None
    for raw in text.splitlines():
        if not raw.strip():
            continue
        cells = _cells(raw)
        head = re.match(r"^\s*\d+\)\s*", raw)
        if head:
            ip = next((m.group(1) for c in cells for m in [IP_RE.search(c)] if m), "")
            rest = [c for c in cells[1:] if c and not IP_RE.fullmatch(c)]
            cur = {"title": rest[0] if rest else "", "name": rest[1] if len(rest) > 1 else "", "ip": ip,
                   "ports": []}
            blocks.append(cur)
            continue
        if cur is None:
            continue
        port_i = next((i for i, c in enumerate(cells) if PORT_TOKEN.match(c)), None)
        if port_i is None:
            continue  # header rows, "Port No" and other text
        port = normalize_port(cells[port_i])
        tail = cells[port_i + 1:] + ["", "", ""]
        cur["ports"].append({"port": port, "link_type": norm_link_type(tail[0]), "vlan": tail[1].strip(),
                             "trunk": tail[2].strip()})
    return blocks


def _parse_csv(text: str) -> list[dict]:
    blocks: dict[str, dict] = {}
    for row in csv.DictReader(io.StringIO(text)):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        sw, port = row.get("switch", ""), row.get("port", "")
        if not sw or not port:
            continue
        b = blocks.setdefault(sw, {"title": "", "name": "" if IP_RE.fullmatch(sw) else sw,
                                   "ip": sw if IP_RE.fullmatch(sw) else "", "ports": []})
        b["ports"].append({"port": normalize_port(port), "link_type": norm_link_type(row.get("link_type", "")),
                           "vlan": row.get("vlan", ""), "trunk": row.get("trunk_vlans", "")})
    return list(blocks.values())


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def import_sheet(text: str) -> dict:
    """Store the sheet for the switches in the device list (matched by IP, then name)."""
    devices = repo.list_devices()
    by_ip = {d["ip"]: d for d in devices if d["ip"]}
    by_name = {d["name"].lower(): d for d in devices}
    report = {"switches": 0, "ports": 0, "unknown": [], "empty": []}
    grouped: dict[int, list[dict]] = {}
    for b in parse_sheet(text):
        d = by_ip.get(b["ip"]) or by_name.get(b["name"].lower())
        label = b["name"] or b["ip"] or b["title"]
        if not d:
            entry = f"{label} ({b['ip']})" if b["ip"] else label
            if entry not in report["unknown"]:
                report["unknown"].append(entry)
            continue
        ports = [p for p in b["ports"] if p["link_type"] or p["vlan"]]
        if not ports:
            report["empty"].append(d["name"])
        # Several blocks can belong to one device (e.g. two stacked core switches sharing one IP).
        grouped.setdefault(d["id"], []).extend(ports)
    with db.db() as conn:
        for device_id, ports in grouped.items():
            conn.execute("DELETE FROM port_baseline WHERE device_id = ?", (device_id,))
            for p in ports:
                conn.execute(
                    "INSERT OR REPLACE INTO port_baseline(device_id, port, link_type, vlan, trunk_vlans, updated_at) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (device_id, p["port"], p["link_type"], p["vlan"], p["trunk"], now()))
            if ports:
                report["switches"] += 1
                report["ports"] += len(ports)
    db.audit("port_settings_imported", f"{report['ports']} ports on {report['switches']} switches")
    return report


def for_device(device_id: int) -> dict[str, dict]:
    with db.db() as conn:
        rows = conn.execute("SELECT * FROM port_baseline WHERE device_id = ?", (device_id,)).fetchall()
    return {r["port"]: dict(r) for r in rows}


def all_baselines() -> dict[int, dict[str, dict]]:
    with db.db() as conn:
        rows = conn.execute("SELECT * FROM port_baseline").fetchall()
    out: dict[int, dict[str, dict]] = {}
    for r in rows:
        out.setdefault(r["device_id"], {})[r["port"]] = dict(r)
    return out


def summary() -> list[dict]:
    with db.db() as conn:
        rows = conn.execute("SELECT d.id, d.name, COUNT(*) AS ports, MAX(b.updated_at) AS updated_at "
                            "FROM port_baseline b JOIN devices d ON d.id = b.device_id GROUP BY d.id ORDER BY d.name"
                            ).fetchall()
    return [dict(r) for r in rows]


def clear_all() -> None:
    with db.db() as conn:
        conn.execute("DELETE FROM port_baseline")
    db.audit("port_settings_cleared")


# ---------------------------------------------------------------------------
# Comparison with what the switch reports
# ---------------------------------------------------------------------------
def compare_port(doc: dict, live: dict | None) -> list[dict]:
    """Differences between the documented and live settings of one port (empty = matches)."""
    if live is None:
        return [{"what": "port", "documented": "exists", "live": "not found on the switch"}]
    diffs = []
    d_type, l_type = norm_link_type(doc.get("link_type")), norm_link_type(live.get("link_type"))
    d_vlan, l_vlan = (doc.get("vlan") or "").strip(), (live.get("pvid") or "").strip()
    if d_type and l_type and d_type != l_type and not (d_type in DYNAMIC and l_type in DYNAMIC):
        diffs.append({"what": "link type", "documented": d_type, "live": l_type})
    if d_vlan and l_vlan and d_vlan != l_vlan:
        diffs.append({"what": "VLAN", "documented": d_vlan, "live": l_vlan})
    if d_type == "trunk" and l_type == "trunk" and doc.get("trunk_vlans") and live.get("trunk_vlans"):
        d_r, l_r = vlan_ranges(doc["trunk_vlans"]), vlan_ranges(live["trunk_vlans"])
        if d_r and l_r and d_r != l_r:
            diffs.append({"what": "allowed VLANs", "documented": ranges_text(d_r), "live": ranges_text(l_r)})
    return diffs


def compare_switch(baseline: dict[str, dict], live_ports: dict[str, dict]) -> dict:
    result = {"checked": 0, "differences": [], "missing": []}
    for port, doc in sorted(baseline.items()):
        if not (doc.get("link_type") or doc.get("vlan")):
            continue
        live = live_ports.get(port)
        if live is None:
            result["missing"].append(port)
            continue
        result["checked"] += 1
        diffs = compare_port(doc, live)
        if diffs:
            result["differences"].append({"port": port, "diffs": diffs, "live": live, "doc": doc})
    return result


def findings_for_switch(device: dict, facts) -> list[dict]:
    """Plain-language findings for a switch whose ports differ from the documented setup."""
    if facts is None:
        return []
    base = facts.baselines.get(device["id"])
    if not base or not facts.is_fresh(device["name"]):
        return []
    live = facts.switches[device["name"]]["snapshot"]["data"].get("ports", {})
    res = compare_switch(base, live)
    out = []
    if res["differences"]:
        lines = []
        for d in res["differences"][:8]:
            parts = ", ".join(f"{x['what']} {x['live']} (documented {x['documented']})" for x in d["diffs"])
            lines.append(f"{d['port']}: {parts}")
        more = f" and {len(res['differences']) - 8} more" if len(res["differences"]) > 8 else ""
        actions = []
        sw_id = device["id"]
        for d in res["differences"]:
            live_p, doc = d["live"], d["doc"]
            if (norm_link_type(live_p.get("link_type")) == "access" and norm_link_type(doc.get("link_type")) == "access"
                    and any(x["what"] == "VLAN" for x in d["diffs"]) and (doc.get("vlan") or "").isdigit()):
                actions.append({"kind": "set_access_vlan", "switch_id": sw_id, "port": d["port"],
                                "vlan": doc["vlan"]})
            if len(actions) >= 3:
                break
        out.append({
            "severity": "warning",
            "title": f"{len(res['differences'])} port(s) differ from the documented setup",
            "cause": "Compared with the imported VLAN sheet: " + "; ".join(lines) + more + ". A port in the wrong "
                     "VLAN cuts off whatever is plugged into it (for example a camera or a lane switch).",
            "steps": [
                "If the change was planned, import the updated VLAN sheet so the records match again.",
                "If nobody planned it, ask who changed the switch before changing anything back.",
                "For an access port, you can move it back to the documented VLAN with the button below "
                "(you review and approve it first).",
            ],
            "actions": actions,
        })
    if res["missing"] and len(res["missing"]) == len([p for p in base.values() if p.get("link_type") or p.get("vlan")]):
        out.append({"severity": "info", "title": "Documented ports were not found on this switch",
                    "cause": f"None of the {len(res['missing'])} ports in the VLAN sheet (e.g. {res['missing'][0]}) "
                             f"exist on the switch. The port names in the sheet may not match this switch.",
                    "steps": ["Compare the port names on this page with the VLAN sheet."], "actions": []})
    return out
