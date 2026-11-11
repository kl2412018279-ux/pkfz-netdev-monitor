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

RANK = {"router": 0, "core_switch": 1, "distribution_switch": 2, "switch": 3, "access_switch": 3,
        "wireless_bridge": 3, "nvr": 4, "dvr": 4, "server": 4, "other": 5, "ip_camera": 6, "analog_camera": 7}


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
    if words & {"WLB", "BRIDGE", "PTP", "CPE"} or "wireless_bridge" in s:
        return "wireless_bridge"
    if "CORE" in words or re.search(r"\bCORE", t):
        return "core_switch"
    if re.search(r"\bdSW\b", f"{name} {text}"):
        return "switch"  # lowercase "dSW": a small unmanaged ("dump") switch
    if words & {"DSW", "DISTRIBUTION", "AGG", "AGGREGATION"}:
        return "distribution_switch"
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


def name_from_lines(lines: list[str], keep_spaces: bool = False) -> str:
    """First non-IP line is the name; a line ending in '-' continues on the next one
    ("PKFZ-WLB-" + "Garbage" -> "PKFZ-WLB-Garbage")."""
    parts = []
    for ln in lines:
        if ln.lower().startswith(("ip", "vlan", "mac", "port", "model", "sn", "s/n")):
            continue
        candidate = IP_RE.sub("", ln).strip(" :,()/")
        if not candidate:
            continue
        if parts and parts[-1].endswith("-"):
            parts[-1] += candidate
            continue
        if parts:
            break
        parts.append(candidate)
    name = parts[0].strip("-") if parts else ""
    return name if keep_spaces else re.sub(r"\s+", "-", name)[:60]


def _looks_like_device_name(name: str) -> bool:
    """Without an IP, only names like 'PKFZ-dSW-Garbage' or 'SW1' count, not legend text like
    '48 Port Access Switch' or area labels like 'MAIN GATE'."""
    return bool(name) and " " not in name and ("-" in name or any(c.isdigit() for c in name))


Box = tuple[float, float, float, float]  # x, y, width, height (absolute)


def _gap(a: Box, b: Box) -> float:
    dx = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]), 0)
    dy = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]), 0)
    return (dx * dx + dy * dy) ** 0.5


def _point_gap(p: tuple[float, float], b: Box) -> float:
    return _gap((p[0], p[1], 0, 0), b)


def _seg_crosses(a, b, box: Box, inset: float = 10.0) -> bool:
    """Does the segment a-b pass through the box (shrunk a little, so grazing a border doesn't count)?"""
    x0, y0, x1, y1 = box[0] + inset, box[1] + inset, box[0] + box[2] - inset, box[1] + box[3] - inset
    if x0 >= x1 or y0 >= y1:
        return False
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return False
    return True


def _seg_dist(p, a, b) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5


ICON_HINTS = (("wireless_bridge", "wireless_bridge"), ("firewall", "router"), ("router", "router"),
              ("l3_switch", "core_switch"), ("layer_3", "core_switch"), ("switch", "switch"),
              ("camera", "ip_camera"), ("nvr", "nvr"), ("server", "server"))


def type_from_style(style: str) -> str:
    s = (style or "").lower()
    return next((t for key, t in ICON_HINTS if key in s), "other")


def parse(data: bytes, filename: str = "") -> dict:
    """Read a diagram into {"nodes": [...], "links": [...], "pages": [...], "skipped": int}.

    Handles labels inside shapes or in separate text boxes next to an icon, custom properties,
    lines attached to shapes or simply drawn on top of them, and lines that meet at junctions.
    """
    nodes: dict[str, dict] = {}
    links = []
    pages = []
    skipped = 0
    all_items: dict[str, dict] = {}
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
                inner = el.find("mxCell")
                if inner is None:
                    continue
                attrs = {k: v for k, v in el.attrib.items() if k not in ("id", "label", "placeholders")}
                cell = ET.Element("mxCell", {**inner.attrib, "id": el.get("id", ""), "value": el.get("label", "")})
                cell.extend(list(inner))
            else:
                continue
            cells[cell.get("id")] = (cell, attrs)

        def offset(cid, depth=0) -> tuple[float, float]:
            """Absolute position of a cell's coordinate system (groups nest coordinates)."""
            cell = cells.get(cid, (None, None))[0]
            if cell is None or cell.get("vertex") != "1" or depth > 20:
                return 0.0, 0.0
            g = cell.find("mxGeometry")
            px, py = offset(cell.get("parent"), depth + 1)
            return px + float(g.get("x", 0) if g is not None else 0), py + float(g.get("y", 0) if g is not None else 0)

        def box(cid) -> Box | None:
            cell = cells[cid][0]
            g = cell.find("mxGeometry")
            if g is None or g.get("relative") == "1":
                return None
            px, py = offset(cell.get("parent"))
            return (px + float(g.get("x", 0)), py + float(g.get("y", 0)), float(g.get("width", 0)),
                    float(g.get("height", 0)))

        edge_ids = {cid for cid, (c, _) in cells.items() if c.get("edge") == "1"}
        containers, labeled, icons, texts, zones, line_shapes = {}, [], [], [], [], []
        for cid, (cell, attrs) in cells.items():
            if cell.get("vertex") != "1" or cell.get("parent") in edge_ids:
                continue
            style = cell.get("style", "")
            st = _style(style)
            if "edgeLabel" in st:
                continue
            b = box(cid)
            if b is None:
                continue
            if "line" in st or st.get("shape") == "line":
                line_shapes.append((cid, b, (st.get("strokeColor") or "default").lower()))
                continue
            lines = label_lines(cell.get("value", ""))
            if not lines and not attrs and "text" not in st and "shape" not in st and "image" not in st \
                    and b[2] < 300 and b[3] < 300:
                continue  # small plain decoration
            if "swimlane" in st or st.get("container") == "1" or "group" in st:
                containers[cid] = (lines or [""])[0]
                continue
            has_props = any(k.lower() in ("ip", "name", "hostname") for k in attrs)
            if "text" in st:
                texts.append((cid, b, lines, attrs))
            elif lines or has_props:
                labeled.append((cid, b, lines, attrs, style))
            elif "shape" in st or "image" in st:
                icons.append((cid, b, style))
            elif b[2] >= 300 and b[3] >= 300:
                zones.append(b)  # big plain rectangles: areas of the site

        # Pair each unlabeled icon with the closest text label next to it.
        pairs = sorted((_gap(ib, tb), ii, ti) for ii, (_, ib, _) in enumerate(icons)
                       for ti, (_, tb, tl, _) in enumerate(texts) if tl)
        icon_text, used_text = {}, set()
        for gap, ii, ti in pairs:
            ib = icons[ii][1]
            if gap > max(60.0, 0.6 * max(ib[2], ib[3])) or ii in icon_text or ti in used_text:
                continue
            icon_text[ii] = ti
            used_text.add(ti)

        items: dict[str, dict] = {}   # everything a line can end on: devices and anonymous icons
        alias: dict[str, str] = {}    # cell id -> item key

        def add_device(key, b, lines, attrs, style, cell_ids):
            nonlocal skipped
            text = " ".join(lines)
            la = {k.lower(): v.strip() for k, v in attrs.items() if v and v.strip()}
            ip = la.get("ip") or la.get("ip address") or la.get("ipaddress") or ""
            if not ip:
                m = IP_RE.search(text)
                ip = m.group(1) if m and _is_ip(m.group(1)) else ""
            raw_name = la.get("name") or la.get("hostname") or name_from_lines(lines, keep_spaces=True)
            name = re.sub(r"\s+", "-", raw_name)[:60]
            items[key] = {"box": b, "device": None, "style": style}
            for c in cell_ids:
                alias[c] = key
            dtype = la.get("type") if la.get("type") in config.DEVICE_TYPES else guess_type(name, text, style)
            if not ip and not _looks_like_device_name(raw_name) and dtype != "analog_camera":
                skipped += 1
                return  # legend entry, area label or decoration: lines may still pass through it
            if dtype == "other":
                dtype = type_from_style(style)
            vlan = la.get("vlan", "")
            if not vlan:
                m = re.search(r"\bVLAN\s*:?\s*(\d{1,4})\b", text, re.I)
                vlan = m.group(1) if m else ""
            model_m = re.search(r"\(([A-Z0-9][A-Z0-9-]{4,})\)", text)
            node = {"key": key, "page": page, "name": name or f"DEVICE-{ip.split('.')[-1]}", "ip": ip,
                    "type": dtype, "vlan": vlan, "location": la.get("location", ""), "mac": la.get("mac", ""),
                    "location_guessed": False, "uplink_approx": False,
                    "model": la.get("model", "") or (model_m.group(1) if model_m else ""),
                    "vendor": la.get("vendor", ""), "y": b[1], "uplink": "", "uplink_port": "", "cable": ""}
            items[key]["device"] = node
            nodes[key] = node

        for cid, b, lines, attrs, style in labeled:
            add_device(f"{page}:{cid}", b, lines, attrs, style, [cid])
        for ii, (cid, b, style) in enumerate(icons):
            if ii in icon_text:
                tcid, _, tlines, tattrs = texts[icon_text[ii]]
                add_device(f"{page}:{cid}", b, tlines, tattrs, style, [cid, tcid])
            else:
                items[f"{page}:{cid}"] = {"box": b, "device": None, "style": style}  # unnamed: lines pass through
                alias[cid] = f"{page}:{cid}"
        for ti, (cid, b, lines, attrs) in enumerate(texts):
            if ti in used_text:
                continue
            if IP_RE.search(" ".join(lines)) or any(k.lower() == "ip" for k in attrs):
                add_device(f"{page}:{cid}", b, lines, attrs, "", [cid])  # name + IP without an icon
            else:
                skipped += 1

        # Locations: containers, or the big area rectangle with an area label (e.g. "MAIN GATE") inside.
        area_labels = [(b, " ".join(lines)) for ti, (cid, b, lines, _) in enumerate(texts)
                       if ti not in used_text and lines and not IP_RE.search(" ".join(lines))
                       and len(" ".join(lines)) <= 40]
        for key, node in list(nodes.items()):
            if node["page"] != page or node["location"]:
                continue
            cell = cells[key.split(":", 1)[1]][0]
            if cell.get("parent") in containers:
                node["location"] = containers[cell.get("parent")]
                continue
            b = items[key]["box"]
            cx, cy = b[0] + b[2] / 2, b[1] + b[3] / 2
            inside = [z for z in zones if z[0] <= cx <= z[0] + z[2] and z[1] <= cy <= z[1] + z[3]]
            if inside:
                z = min(inside, key=lambda z: z[2] * z[3])
                labels = [(lb, t) for lb, t in area_labels
                          if z[0] <= lb[0] + lb[2] / 2 <= z[0] + z[2] and z[1] <= lb[1] + lb[3] / 2 <= z[1] + z[3]]
                if labels:
                    main = max(labels, key=lambda x: len(x[1]))[1]
                    nearest = min(labels, key=lambda x: _gap(x[0], b))[1]
                    node["location"] = main if nearest == main else f"{main} ({nearest})"
                    node["location_guessed"] = True  # from the area it is drawn in: a hint, not a fact

        # Cable legend: a short coloured line with a description next to it.
        def edge_points(cid):
            cell = cells[cid][0]
            g = cell.find("mxGeometry")
            ox, oy = offset(cell.get("parent"))
            pts, src, tgt = [], None, None
            if g is not None:
                for pt in g.iter("mxPoint"):
                    xy = (ox + float(pt.get("x", 0)), oy + float(pt.get("y", 0)))
                    if pt.get("as") == "sourcePoint":
                        src = xy
                    elif pt.get("as") == "targetPoint":
                        tgt = xy
                    elif pt.get("as") is None:
                        pts.append(xy)
            for end, ref in (("s", cell.get("source")), ("t", cell.get("target"))):
                if ref and ref in cells and box(ref):
                    b = box(ref)
                    center = (b[0] + b[2] / 2, b[1] + b[3] / 2)
                    if end == "s":
                        src = center
                    else:
                        tgt = center
            return src, pts, tgt

        legend_found: dict[str, set] = {}
        cable_re = re.compile(r"fib|cable|cat\s?\d|utp|copper|wireless", re.I)
        for cid, b, color in line_shapes:
            near = sorted((_gap(b, tb), " ".join(tl)) for _, tb, tl, _ in texts if tl and cable_re.search(" ".join(tl)))
            if near and near[0][0] <= 120:
                legend_found.setdefault(color, set()).add(near[0][1])
        legend_lines = {cid for cid, b, color in line_shapes
                        if any(_gap(b, tb) <= 120 for _, tb, tl, _ in texts if tl and cable_re.search(" ".join(tl)))}
        for cid in edge_ids:
            cell = cells[cid][0]
            if cell.get("source") or cell.get("target"):
                continue
            src, pts, tgt = edge_points(cid)
            if not src or not tgt:
                continue
            seg = (min(src[0], tgt[0]), min(src[1], tgt[1]), abs(src[0] - tgt[0]), abs(src[1] - tgt[1]))
            near = [(_gap(seg, tb), " ".join(tl)) for _, tb, tl, _ in texts if tl]
            near = [x for x in near if x[0] <= 40 and cable_re.search(x[1])]
            if near:
                color = (_style(cell.get("style", "")).get("strokeColor") or "default").lower()
                legend_found.setdefault(color, set()).add(min(near)[1])
        # Only trust a colour that means exactly one kind of cable.
        legend_colors = {c: next(iter(d)) for c, d in legend_found.items() if len(d) == 1}

        # Lines -> connections. Ends are snapped to the shape they touch; ends that touch
        # another line's end or body join a network of lines (junctions, buses).
        tol = 30.0

        def snap(p):
            best = None
            for key, it in items.items():
                if not key.startswith(f"{page}:"):
                    continue
                d = _point_gap(p, it["box"])
                if d <= tol and (best is None or d < best[0]):
                    best = (d, key)
            return best[1] if best else None

        nets = {}
        for cid in edge_ids:
            cell = cells[cid][0]
            src, pts, tgt = edge_points(cid)
            if src is None or tgt is None:
                continue
            ends = []
            for ref, p in ((cell.get("source"), src), (cell.get("target"), tgt)):
                key = alias.get(ref) if ref else None
                ends.append((key or snap(p), p))
            if all(k is None for k, _ in ends):
                seg = (min(src[0], tgt[0]), min(src[1], tgt[1]), abs(src[0] - tgt[0]), abs(src[1] - tgt[1]))
                if any(_gap(seg, tb) <= 40 for _, tb, tl, _ in texts if tl and cable_re.search(" ".join(tl))):
                    continue  # a legend sample line next to its description
            label = " ".join(label_lines(cell.get("value", "")))
            for child_id, (child, _) in cells.items():
                if child.get("parent") == cid:
                    label += " " + " ".join(label_lines(child.get("value", "")))
            color = (_style(cell.get("style", "")).get("strokeColor") or "default").lower()
            nets[cid] = {"poly": [src, *pts, tgt], "ends": ends, "label": label.strip(),
                         "cable": legend_colors.get(color, "")}
        for cid, b, color in line_shapes:  # lines drawn as shapes instead of connectors
            if cid in legend_lines:
                continue
            if b[2] >= b[3]:
                a, z = (b[0], b[1] + b[3] / 2), (b[0] + b[2], b[1] + b[3] / 2)
            else:
                a, z = (b[0] + b[2] / 2, b[1]), (b[0] + b[2] / 2, b[1] + b[3])
            nets[cid] = {"poly": [a, z], "ends": [(snap(a), a), (snap(z), z)], "label": "",
                         "cable": legend_colors.get(color, "")}

        # A line drawn straight through device icons (a "bus" or trunk) connects them all.
        page_items = {k: it for k, it in items.items() if k.startswith(f"{page}:")}
        for n in nets.values():
            ended = {k for k, _ in n["ends"] if k}
            poly = n["poly"]
            for key, it in page_items.items():
                if key not in ended and any(_seg_crosses(poly[i], poly[i + 1], it["box"]) for i in range(len(poly) - 1)):
                    n["ends"].append((key, None))

        parent_of = {cid: cid for cid in nets}

        def find(x):
            while parent_of[x] != x:
                parent_of[x] = parent_of[parent_of[x]]
                x = parent_of[x]
            return x

        loose = [(cid, p) for cid, n in nets.items() for key, p in n["ends"] if key is None and p is not None]
        for cid, p in loose:
            for other, n in nets.items():
                if other == cid:
                    continue
                poly = n["poly"]
                if any(_seg_dist(p, poly[i], poly[i + 1]) <= 12 for i in range(len(poly) - 1)):
                    parent_of[find(cid)] = find(other)

        groups: dict[str, dict] = {}
        for cid, n in nets.items():
            g = groups.setdefault(find(cid), {"items": [], "labels": [], "cable": ""})
            g["items"] += [k for k, _ in n["ends"] if k]
            if n["label"]:
                g["labels"].append(n["label"])
            g["cable"] = g["cable"] or n["cable"]
        all_items.update(items)
        for g in groups.values():
            members = list(dict.fromkeys(g["items"]))
            if len(members) >= 2:
                links.append({"items": members, "label": " ".join(g["labels"]), "cable": g["cable"]})

    # Devices connected through unnamed icons (e.g. a wireless signal symbol) are still connected.
    adj: dict[str, dict[str, dict]] = {}
    for link in links:
        for a in link["items"]:
            for b in link["items"]:
                if a != b:
                    adj.setdefault(a, {})[b] = link
    # Unnamed device icons (e.g. switches drawn without a label) are worth pointing out.
    unnamed = []
    for key, neigh in adj.items():
        if key in nodes:
            continue
        kind = type_from_style(all_items.get(key, {}).get("style", ""))
        keys = [k for k in neigh if k in nodes]
        if kind != "other" and keys:
            unnamed.append({"type": kind, "neighbours": keys})
    for key in [k for k in adj if k not in nodes]:
        neigh = adj.pop(key)
        for a, la in neigh.items():
            adj.get(a, {}).pop(key, None)
            for b in neigh:
                if a != b and a in adj:
                    adj[a].setdefault(b, {**la, "via_unnamed": True})

    # Hierarchy: start from the most central device (firewall/router, then core) and walk outwards.
    seen: set[str] = set()
    for start in sorted(nodes, key=lambda k: (RANK.get(nodes[k]["type"], 3), -len(adj.get(k, {})), nodes[k]["y"])):
        if start in seen:
            continue
        seen.add(start)
        queue = [start]
        while queue:
            cur = queue.pop(0)
            nxt = sorted(adj.get(cur, {}), key=lambda k: (RANK.get(nodes[k]["type"], 3), nodes[k]["y"]))
            for child in nxt:
                if child in seen or child not in nodes:
                    continue
                rc, rp = RANK.get(nodes[child]["type"], 5), RANK.get(nodes[cur]["type"], 5)
                if rc == rp and rc <= RANK["core_switch"]:
                    continue  # a redundant pair (two cores, two firewalls): peers, not parent and child
                seen.add(child)
                queue.append(child)
                link = adj[cur][child]
                c = nodes[child]
                c["_uplink_key"], c["uplink"] = cur, nodes[cur]["name"]
                c["cable"] = link.get("cable", "")
                c["uplink_approx"] = bool(link.get("via_unnamed"))  # through an icon the drawing doesn't name
                if len(link["items"]) == 2:
                    ports = [normalize_port(p) for p in PORT_RE.findall(link["label"])]
                    chans = CHANNEL_RE.findall(link["label"])
                    if c["type"] == "analog_camera" and chans:
                        c["uplink_port"] = f"CH{int(chans[0])}"
                    elif ports:
                        c["uplink_port"] = ports[0]

    # Make names unique (two bridges both labelled "PKFZ-WLB-Garbage").
    counts: dict[str, int] = {}
    for n in nodes.values():
        counts[n["name"].lower()] = counts.get(n["name"].lower(), 0) + 1
    seq: dict[str, int] = {}
    for n in sorted(nodes.values(), key=lambda n: (n["y"], n["key"])):
        base = n["name"]
        if counts[base.lower()] > 1:
            seq[base.lower()] = seq.get(base.lower(), 0) + 1
            n["name"] = f"{base}-{n['ip'].split('.')[-1]}" if n["ip"] else f"{base}-{seq[base.lower()]}"
    for n in nodes.values():
        if n.get("_uplink_key"):
            n["uplink"] = nodes[n["_uplink_key"]]["name"]

    links_out = [{"a": l["items"][0], "b": l["items"][1], "label": l["label"]} for l in links if len(l["items"]) >= 2]
    for u in unnamed:
        u["neighbours"] = sorted(nodes[k]["name"] for k in u["neighbours"])
    unnamed.sort(key=lambda u: -len(u["neighbours"]))
    unconnected = sorted(n["name"] for n in nodes.values() if not n["uplink"]
                         and not any(m.get("_uplink_key") == n["key"] for m in nodes.values()))
    return {"nodes": list(nodes.values()), "links": links_out, "pages": pages, "skipped": skipped,
            "unnamed": unnamed, "unconnected": unconnected}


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

    switchy = config.SWITCH_TYPES

    def same_kind(drawn_type, actual_type):
        # The drawing usually only shows "a switch"; core/distribution/access is a detail of the records.
        return drawn_type == actual_type or (drawn_type in switchy and actual_type in switchy)

    for m in matched:
        dv = drawing_values(m["node"])
        n = m["node"]
        diffs = []
        for f, label in FIELDS:
            drawn, actual = dv[f], (m["device"].get(f) or "")
            if f == "device_type" and same_kind(drawn, actual):
                continue
            if f == "location" and n.get("location_guessed"):
                continue
            if f == "uplink_switch" and n.get("uplink_approx"):
                continue
            if f == "uplink_port":
                drawn, actual = normalize_port(drawn), normalize_port(actual)
            if drawn and drawn != actual:
                diffs.append({"field": f, "label": label, "drawing": dv[f], "records": m["device"].get(f) or ""})
        m["diffs"] = diffs
        m["drawn"] = dv
    for x in new:
        x["drawn"] = drawing_values(x["node"])
        x["name"] = x["node"]["name"]
        x["importable"] = bool(x["node"]["ip"]) or x["node"]["type"] == "analog_camera"
    missing = [d for d in devices if d["id"] not in used and not d.get("demo_scenario")]
    return {"matched": matched, "new": new, "missing": missing}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
TYPE_STYLE = {
    "core_switch": ("#1e3a8a", "#ffffff"), "distribution_switch": ("#1d4ed8", "#ffffff"),
    "access_switch": ("#2563eb", "#ffffff"), "switch": ("#3b82f6", "#ffffff"), "wireless_bridge": ("#0e7490", "#ffffff"),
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
