"""Read and write draw.io (diagrams.net) network diagrams.

Import: .drawio / .xml files (plain or compressed), and .png / .svg files exported
from draw.io with the diagram embedded. Each shape becomes a device (name, IP and
type are read from its label, custom properties and shape style); connecting
lines become "plugged into" links. The result is compared with the device list.

Export: a layered diagram (core -> access -> cameras) with live status colours,
which opens and can be edited in draw.io.
"""

import base64
import html
import ipaddress
import re
import struct
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime

from . import config
from .netutil import normalize_port

IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
PORT_RE = re.compile(r"\b((?:X?GE|GigabitEthernet|XGigabitEthernet|Eth(?:ernet)?|Gi|Fa|Te|G)\s?\d+(?:/\d+){1,2})\b",
                     re.I)
CHANNEL_RE = re.compile(r"\b(?:CH|Channel|D)\s?(\d{1,2})\b", re.I)
MAX_FILE = 20 * 1024 * 1024

RANK = {"router": 0, "core_switch": 0, "switch": 1, "access_switch": 1, "nvr": 2, "dvr": 2, "server": 2,
        "other": 3, "ip_camera": 4, "analog_camera": 5}


class DrawioError(Exception):
    pass


# ---------------------------------------------------------------------------
# File decoding
# ---------------------------------------------------------------------------
def _from_png(data: bytes) -> str:
    """draw.io stores the diagram in a PNG text chunk with keyword 'mxfile'."""
    pos = 8
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype in (b"tEXt", b"zTXt", b"iTXt") and chunk.startswith(b"mxfile\x00"):
            body = chunk[len(b"mxfile\x00"):]
            if ctype == b"zTXt":
                body = zlib.decompressobj().decompress(body[1:], MAX_FILE * 3)
            elif ctype == b"iTXt":
                # compression flag, method, language\0, translated keyword\0, text
                flag = body[0]
                body = body[2:].split(b"\x00", 2)[2]
                if flag:
                    body = zlib.decompressobj().decompress(body, MAX_FILE * 3)
            return urllib.parse.unquote(body.decode("latin-1"))
    raise DrawioError("This PNG has no draw.io diagram inside. In draw.io, export as PNG with "
                      "\"Include a copy of my diagram\" ticked, or save as .drawio.")


def _from_svg(text: str) -> str:
    m = re.search(r'<svg[^>]*\scontent="([^"]+)"', text, re.S)
    if not m:
        raise DrawioError("This SVG has no draw.io diagram inside. Export it from draw.io with "
                          "\"Include a copy of my diagram\" ticked, or save as .drawio.")
    return html.unescape(m.group(1))


def _safe_xml(text: str) -> ET.Element:
    if "<!DOCTYPE" in text[:1000].upper() or "<!ENTITY" in text:
        raise DrawioError("The file contains XML features that are not allowed.")
    return ET.fromstring(text.strip())


def _inflate(text: str) -> str:
    """Compressed diagrams: base64 -> raw deflate -> URL-encoded XML (size-limited)."""
    d = zlib.decompressobj(-15)
    raw = d.decompress(base64.b64decode(text), MAX_FILE * 3)
    if d.unconsumed_tail:
        raise DrawioError("A page of the diagram is too big.")
    return urllib.parse.unquote(raw.decode("utf-8"))


def models_from_file(data: bytes, filename: str = "") -> list[tuple[str, ET.Element]]:
    """Return [(page name, mxGraphModel element)]."""
    if len(data) > MAX_FILE:
        raise DrawioError("The file is too big.")
    if data.startswith(b"\x89PNG"):
        text = _from_png(data)
    else:
        text = data.decode("utf-8-sig", errors="replace")
        head = text.lstrip()[:2000]
        if not head.startswith(("<mxfile", "<mxGraphModel")) and "<svg" in head:
            text = _from_svg(text)
    try:
        root = _safe_xml(text)
    except ET.ParseError as exc:
        raise DrawioError(f"This is not a draw.io file (could not read it: {exc}).") from exc

    if root.tag == "mxGraphModel":
        return [("Page-1", root)]
    if root.tag != "mxfile":
        raise DrawioError("This is not a draw.io file (no <mxfile> found).")
    pages = []
    for i, diagram in enumerate(root.findall("diagram"), start=1):
        name = diagram.get("name") or f"Page-{i}"
        model = diagram.find("mxGraphModel")
        if model is None and (diagram.text or "").strip():
            try:
                model = _safe_xml(_inflate(diagram.text.strip()))
            except (ValueError, zlib.error, ET.ParseError) as exc:
                raise DrawioError(f"Could not decompress page '{name}': {exc}") from exc
        if model is not None:
            pages.append((name, model))
    if not pages:
        raise DrawioError("The draw.io file has no pages.")
    return pages


# ---------------------------------------------------------------------------
# Shapes -> devices
# ---------------------------------------------------------------------------
def label_lines(value: str) -> list[str]:
    text = value or ""
    text = re.sub(r"<br\s*/?>|</div>|</p>|</li>|<div[^>]*>|<p[^>]*>", "\n", text, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return [ln.strip() for ln in text.replace("\xa0", " ").splitlines() if ln.strip()]


def _style(style: str) -> dict:
    out = {}
    for part in (style or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
        elif part.strip():
            out[part.strip()] = "1"
    return out


def guess_type(name: str, text: str, style: str) -> str:
    s = (style or "").lower()
    t = f"{name} {text}".upper()
    words = set(re.split(r"[^A-Z0-9]+", t))
    if "NVR" in words or "nvr" in s:
        return "nvr"
    if words & {"DVR", "XVR"} or "dvr" in s:
        return "dvr"
    if words & {"ANALOG", "ANALOGUE", "ANA", "TVI", "CVI", "AHD"} or re.search(r"\bANA-?\d", t):
        return "analog_camera"
    if words & {"CAM", "CCTV", "IPC", "CAMERA", "PTZ"} or re.search(r"\b(?:CAM|CCTV|IPC)-?\d", t) \
            or any(k in s for k in ("camera", "cctv", "surveillance")):
        return "ip_camera"
    if "CORE" in words or re.search(r"\bCORE", t):
        return "core_switch"
    if words & {"ACC", "ACCESS", "EDGE", "POE"} or re.search(r"\bACC-?", t):
        return "access_switch"
    if words & {"SW", "SWITCH"} or re.search(r"\bSW-?\d", t) or "switch" in s:
        return "switch"
    if words & {"ROUTER", "FIREWALL", "FW", "GATEWAY"} or any(k in s for k in ("router", "firewall")):
        return "router"
    if words & {"SERVER", "PC", "WORKSTATION"} or "server" in s:
        return "server"
    return "other"


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


def parse(data: bytes, filename: str = "") -> dict:
    """Read a diagram into {"nodes": [...], "links": [...], "pages": [...], "skipped": int}."""
    nodes, links, pages = {}, [], []
    skipped = 0
    for page, model in models_from_file(data, filename):
        pages.append(page)
        root = model.find("root")
        if root is None:
            continue
        cells = {}
        for el in root:
            if el.tag == "mxCell":
                cell, attrs = el, {}
            elif el.tag in ("object", "UserObject"):
                cell = el.find("mxCell")
                if cell is None:
                    continue
                attrs = {k: v for k, v in el.attrib.items() if k not in ("id", "label", "placeholders")}
                cell = ET.Element("mxCell", {**cell.attrib, "id": el.get("id", ""), "value": el.get("label", "")})
                cell.extend(list(el.find("mxCell")))
            else:
                continue
            cells[cell.get("id")] = (cell, attrs)

        def ancestor_node(cid):
            seen = set()
            while cid and cid not in seen:
                seen.add(cid)
                key = f"{page}:{cid}"
                if key in nodes:
                    return key
                cid = cells.get(cid, (ET.Element("x"), {}))[0].get("parent")
            return None

        containers = {}
        for cid, (cell, attrs) in cells.items():
            st = _style(cell.get("style", ""))
            if cell.get("vertex") == "1" and ("swimlane" in st or st.get("container") == "1" or "group" in st):
                containers[cid] = (label_lines(cell.get("value", "")) or [""])[0]

        edge_ids = {cid for cid, (cell, _) in cells.items() if cell.get("edge") == "1"}
        for cid, (cell, attrs) in cells.items():
            if cell.get("vertex") != "1" or cid in containers or cell.get("parent") in edge_ids \
                    or "edgeLabel" in (cell.get("style") or ""):
                continue  # containers are locations; labels on lines are not devices
            style = cell.get("style", "")
            st = _style(style)
            lines = label_lines(cell.get("value", ""))
            text = " ".join(lines)
            lower_attrs = {k.lower(): v.strip() for k, v in attrs.items() if v and v.strip()}
            ip = lower_attrs.get("ip") or lower_attrs.get("ip address") or lower_attrs.get("ipaddress") or ""
            if not ip:
                m = IP_RE.search(text)
                ip = m.group(1) if m and _is_ip(m.group(1)) else ""
            name = lower_attrs.get("name") or lower_attrs.get("hostname") or ""
            if not name:
                for ln in lines:
                    if ln.lower().startswith(("ip", "vlan", "mac", "port", "model", "sn", "s/n")):
                        continue
                    candidate = IP_RE.sub("", ln).strip(" -:,()/")  # "CAM-01 10.0.0.5" -> "CAM-01"
                    if candidate:
                        name = candidate
                        break
            name = re.sub(r"\s+", "-", name.strip())[:60]
            if "text" in st and not ip:
                skipped += 1
                continue  # free text / labels
            if not name and not ip:
                skipped += 1
                continue  # decoration
            dtype = lower_attrs.get("type") if lower_attrs.get("type") in config.DEVICE_TYPES else \
                guess_type(name, text, style)
            vlan = lower_attrs.get("vlan", "")
            if not vlan:
                m = re.search(r"\bVLAN\s*:?\s*(\d{1,4})\b", text, re.I)
                vlan = m.group(1) if m else ""
            geo = cell.find("mxGeometry")
            y = float(geo.get("y", 0)) if geo is not None else 0.0
            parent = cell.get("parent")
            location = lower_attrs.get("location", "") or containers.get(parent, "")
            nodes[f"{page}:{cid}"] = {
                "key": f"{page}:{cid}", "page": page, "name": name or f"DEVICE-{ip.split('.')[-1]}",
                "ip": ip, "type": dtype, "vlan": vlan, "location": location,
                "mac": lower_attrs.get("mac", ""), "model": lower_attrs.get("model", ""),
                "vendor": lower_attrs.get("vendor", ""), "y": y, "uplink": "", "uplink_port": "",
            }

        for cid, (cell, attrs) in cells.items():
            if cell.get("edge") != "1":
                continue
            a, b = ancestor_node(cell.get("source")), ancestor_node(cell.get("target"))
            if not a or not b or a == b:
                continue
            label = " ".join(label_lines(cell.get("value", "")))
            # Port labels are often separate child text cells of the edge.
            for child_id, (child, _) in cells.items():
                if child.get("parent") == cid:
                    label += " " + " ".join(label_lines(child.get("value", "")))
            links.append({"a": a, "b": b, "label": label.strip()})

    # Turn links into "plugged into": the more central device is the parent.
    for link in links:
        a, b = nodes[link["a"]], nodes[link["b"]]
        ra, rb = RANK.get(a["type"], 3), RANK.get(b["type"], 3)
        if ra == rb:
            if a["y"] == b["y"]:
                continue  # side by side (e.g. two core switches): not a parent/child link
            parent, child = (a, b) if a["y"] < b["y"] else (b, a)
        else:
            parent, child = (a, b) if ra < rb else (b, a)
        current = nodes.get(child.get("_uplink_key", ""))
        if current and RANK.get(current["type"], 3) <= RANK.get(parent["type"], 3):
            continue  # keep the most central parent (e.g. two cores: keep the first)
        child["_uplink_key"] = parent["key"]
        child["uplink"] = parent["name"]
        ports = [normalize_port(p) for p in PORT_RE.findall(link["label"])]
        chans = CHANNEL_RE.findall(link["label"])
        if child["type"] == "analog_camera" and chans:
            child["uplink_port"] = f"CH{int(chans[0])}"
        elif ports:
            child["uplink_port"] = ports[0]

    return {"nodes": list(nodes.values()), "links": links, "pages": pages, "skipped": skipped}


# ---------------------------------------------------------------------------
# Compare with the device list
# ---------------------------------------------------------------------------
FIELDS = [("ip", "IP address"), ("device_type", "Type"), ("uplink_switch", "Plugged into"),
          ("uplink_port", "Port / channel"), ("vlan", "VLAN"), ("location", "Location")]


def compare(parsed: dict, devices: list[dict]) -> dict:
    by_ip = {d["ip"]: d for d in devices if d["ip"]}
    by_name = {d["name"].lower(): d for d in devices}
    matched, new, used = [], [], set()
    final_name = {}  # drawing node key -> device name it will have

    for n in parsed["nodes"]:
        d = by_ip.get(n["ip"]) if n["ip"] else None
        how = "IP address"
        if d is None:
            d = by_name.get(n["name"].lower())
            how = "name"
        if d is not None and d["id"] not in used:
            used.add(d["id"])
            final_name[n["key"]] = d["name"]
            matched.append({"node": n, "device": d, "how": how})
        else:
            final_name[n["key"]] = n["name"]
            new.append({"node": n})

    def drawing_values(n):
        uplink = final_name.get(n.get("_uplink_key", ""), n["uplink"])
        return {"ip": n["ip"], "device_type": n["type"] if n["type"] != "other" else "", "uplink_switch": uplink,
                "uplink_port": n["uplink_port"], "vlan": n["vlan"], "location": n["location"]}

    for m in matched:
        dv = drawing_values(m["node"])
        diffs = []
        for f, label in FIELDS:
            drawn, actual = dv[f], (m["device"].get(f) or "")
            if f == "uplink_port":
                drawn, actual = normalize_port(drawn), normalize_port(actual)
            if drawn and drawn != actual:
                diffs.append({"field": f, "label": label, "drawing": dv[f], "records": m["device"].get(f) or ""})
        m["diffs"] = diffs
        m["values"] = dv
    for x in new:
        x["values"] = drawing_values(x["node"])
        x["name"] = x["node"]["name"]
        x["importable"] = bool(x["node"]["ip"]) or x["node"]["type"] == "analog_camera"
    missing = [d for d in devices if d["id"] not in used and not d.get("demo_scenario")]
    return {"matched": matched, "new": new, "missing": missing}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
TYPE_STYLE = {
    "core_switch": ("#1e3a8a", "#ffffff"), "access_switch": ("#2563eb", "#ffffff"), "switch": ("#3b82f6", "#ffffff"),
    "router": ("#0f766e", "#ffffff"), "nvr": ("#6d28d9", "#ffffff"), "dvr": ("#7c3aed", "#ffffff"),
    "ip_camera": ("#e0f2fe", "#0c4a6e"), "analog_camera": ("#f1f5f9", "#334155"), "server": ("#e2e8f0", "#1e293b"),
    "other": ("#f8fafc", "#1e293b"),
}
STATUS_STROKE = {"up": "#16a34a", "warning": "#d97706", "down": "#dc2626"}
W, H, GX, GY, COLS = 170, 64, 24, 80, 5


def export(devices: list[dict], with_status: bool = True, title: str = "PKFZ network") -> str:
    by_name = {d["name"]: dict(d, children=[]) for d in devices}
    roots = []
    for d in by_name.values():
        parent = by_name.get(d.get("uplink_switch") or "")
        if parent is not None and parent is not d:
            parent["children"].append(d)
        else:
            roots.append(d)

    seen = set()

    def guard(n):  # break uplink loops
        seen.add(n["name"])
        n["children"] = [c for c in n["children"] if c["name"] not in seen]
        for c in n["children"]:
            guard(c)

    for r in roots:
        guard(r)
    roots += [d for d in by_name.values() if d["name"] not in seen]
    for r in roots:
        if r["name"] not in seen:
            guard(r)

    def sort_key(n):
        return (RANK.get(n["device_type"], 3), n["name"])

    def measure(n):
        kids = sorted(n["children"], key=sort_key)
        groups = [c for c in kids if c["children"]]
        leaves = [c for c in kids if not c["children"]]
        width = 0
        for g in groups:
            width += measure(g) + GX
        if leaves:
            cols = min(COLS, len(leaves))
            width += cols * W + (cols - 1) * GX + GX
        n["_groups"], n["_leaves"] = groups, leaves
        n["_w"] = max(W, width - GX if width else W)
        return n["_w"]

    pos = {}

    def place(n, x, y):
        pos[n["name"]] = (x + (n["_w"] - W) / 2, y)
        cx, cy = x, y + H + GY
        for g in n["_groups"]:
            place(g, cx, cy)
            cx += g["_w"] + GX
        for i, leaf in enumerate(n["_leaves"]):
            pos[leaf["name"]] = (cx + (i % COLS) * (W + GX), cy + (i // COLS) * (H + GX))

    x = 40
    roots.sort(key=sort_key)
    for r in roots:
        measure(r)
        place(r, x, 100)
        x += r["_w"] + GX * 3

    model = ET.Element("mxGraphModel", {"dx": "1400", "dy": "900", "grid": "1", "gridSize": "10", "guides": "1",
                                        "tooltips": "1", "connect": "1", "arrows": "1", "fold": "1", "page": "0",
                                        "pageScale": "1", "math": "0", "shadow": "0"})
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", {"id": "0"})
    ET.SubElement(root, "mxCell", {"id": "1", "parent": "0"})

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    legend = f"<b>{html.escape(title)}</b><br>Generated {stamp}"
    if with_status:
        legend += ("<br><font color='#16a34a'>&#9632;</font> OK &nbsp; <font color='#d97706'>&#9632;</font> Warning"
                   " &nbsp; <font color='#dc2626'>&#9632;</font> Down")
    cell = ET.SubElement(root, "mxCell", {"id": "legend", "value": legend, "parent": "1", "vertex": "1",
                                          "style": "text;html=1;align=left;verticalAlign=top;fontSize=12;"})
    ET.SubElement(cell, "mxGeometry", {"x": "40", "y": "20", "width": "420", "height": "60", "as": "geometry"})

    for d in devices:
        if d["name"] not in pos:
            continue
        fill, font = TYPE_STYLE.get(d["device_type"], TYPE_STYLE["other"])
        stroke, sw = "#64748b", "1"
        if with_status and d.get("status") in STATUS_STROKE:
            stroke, sw = STATUS_STROKE[d["status"]], "3"
        style = (f"rounded=1;whiteSpace=wrap;html=1;fillColor={fill};fontColor={font};strokeColor={stroke};"
                 f"strokeWidth={sw};arcSize=12;fontSize=11;")
        type_label = config.DEVICE_TYPES.get(d["device_type"], d["device_type"]).split(" (")[0]
        label = f"<b>{html.escape(d['name'])}</b>"
        if d.get("ip"):
            label += f"<br>{html.escape(d['ip'])}"
        label += f"<br><font style='font-size:9px'>{html.escape(type_label)}</font>"
        attrs = {"id": f"dev{d['id']}", "label": label, "name": d["name"], "ip": d.get("ip") or "",
                 "type": d["device_type"], "vlan": d.get("vlan") or "", "location": d.get("location") or "",
                 "mac": d.get("mac") or "", "vendor": d.get("vendor") or "", "model": d.get("model") or ""}
        if with_status and d.get("status"):
            attrs["status"] = d["status"]
            if d.get("headline"):
                attrs["tooltip"] = d["headline"]
        obj = ET.SubElement(root, "object", attrs)
        c = ET.SubElement(obj, "mxCell", {"style": style, "parent": "1", "vertex": "1"})
        x0, y0 = pos[d["name"]]
        ET.SubElement(c, "mxGeometry", {"x": f"{x0:.0f}", "y": f"{y0:.0f}", "width": str(W), "height": str(H),
                                        "as": "geometry"})

    for d in devices:
        parent = by_name.get(d.get("uplink_switch") or "")
        if not parent or d["name"] not in pos or parent["name"] not in pos or parent["name"] == d["name"]:
            continue
        e = ET.SubElement(root, "mxCell", {
            "id": f"link{d['id']}", "value": d.get("uplink_port") or "", "parent": "1", "edge": "1",
            "source": f"dev{parent['id']}", "target": f"dev{d['id']}",
            "style": "edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;endArrow=none;strokeColor=#94a3b8;"
                     "fontSize=9;labelBackgroundColor=#ffffff;"})
        ET.SubElement(e, "mxGeometry", {"relative": "1", "as": "geometry"})

    mxfile = ET.Element("mxfile", {"host": "PKFZ Network Monitor", "type": "device"})
    diagram = ET.SubElement(mxfile, "diagram", {"id": uuid.uuid4().hex[:20], "name": "Network"})
    diagram.append(model)
    return ET.tostring(mxfile, encoding="unicode")


# Parsed uploads waiting for the user to choose what to import.
_pending: dict[str, dict] = {}


def remember(result: dict) -> str:
    token = uuid.uuid4().hex[:12]
    if len(_pending) > 20:
        _pending.pop(next(iter(_pending)))
    _pending[token] = result
    return token


def recall(token: str) -> dict | None:
    return _pending.get(token)
