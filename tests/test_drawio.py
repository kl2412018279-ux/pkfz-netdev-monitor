import base64
import struct
import urllib.parse
import zlib

import pytest

from app import drawio

PLAIN = """<mxfile host="app.diagrams.net"><diagram id="a" name="Server room"><mxGraphModel><root>
<mxCell id="0"/><mxCell id="1" parent="0"/>
<mxCell id="title" value="PKFZ CCTV network" style="text;html=1;" vertex="1" parent="1">
  <mxGeometry x="0" y="0" width="200" height="30" as="geometry"/></mxCell>
<mxCell id="core" value="CORE-SW-01&lt;br&gt;10.10.0.1" style="shape=mxgraph.cisco.switches.layer_3_switch;html=1;"
  vertex="1" parent="1"><mxGeometry x="300" y="40" width="80" height="50" as="geometry"/></mxCell>
<mxCell id="core2" value="CORE-SW-02&lt;br&gt;10.10.0.2" style="rounded=1;" vertex="1" parent="1">
  <mxGeometry x="500" y="40" width="80" height="50" as="geometry"/></mxCell>
<mxCell id="gate" value="Gate A" style="swimlane;html=1;" vertex="1" parent="1">
  <mxGeometry x="100" y="200" width="600" height="300" as="geometry"/></mxCell>
<object label="ACC-SW-01" ip="10.10.0.11" id="acc" vlan="1"><mxCell style="rounded=1;" vertex="1" parent="gate">
  <mxGeometry x="20" y="40" width="80" height="50" as="geometry"/></mxCell></object>
<mxCell id="cam1" value="&lt;div&gt;&lt;b&gt;CAM-A01&lt;/b&gt;&lt;/div&gt;&lt;div&gt;10.10.20.101&lt;/div&gt;&lt;div&gt;VLAN 20&lt;/div&gt;"
  style="shape=image;image=img/lib/clip_art/networking/Security_Camera_128x128.png;" vertex="1" parent="gate">
  <mxGeometry x="20" y="160" width="60" height="60" as="geometry"/></mxCell>
<mxCell id="cam9" value="CAM-NEW-09 10.10.20.199" style="rounded=1;" vertex="1" parent="gate">
  <mxGeometry x="120" y="160" width="60" height="60" as="geometry"/></mxCell>
<mxCell id="dvr" value="DVR-01&lt;br&gt;10.10.21.250" style="rounded=1;" vertex="1" parent="1">
  <mxGeometry x="800" y="200" width="80" height="50" as="geometry"/></mxCell>
<mxCell id="ana" value="Analog cam loading bay" style="rounded=1;" vertex="1" parent="1">
  <mxGeometry x="800" y="300" width="80" height="50" as="geometry"/></mxCell>
<mxCell id="e1" value="GE0/0/1" style="endArrow=none;" edge="1" parent="1" source="core" target="acc">
  <mxGeometry relative="1" as="geometry"/></mxCell>
<mxCell id="e2" value="" style="endArrow=none;" edge="1" parent="1" source="cam1" target="acc">
  <mxGeometry relative="1" as="geometry"/></mxCell>
<mxCell id="e2l" value="GigabitEthernet0/0/1" style="edgeLabel;" vertex="1" connectable="0" parent="e2">
  <mxGeometry relative="1" as="geometry"/></mxCell>
<mxCell id="e3" value="g0/0/9" edge="1" parent="1" source="acc" target="cam9"><mxGeometry relative="1" as="geometry"/></mxCell>
<mxCell id="e4" value="CH3" edge="1" parent="1" source="dvr" target="ana"><mxGeometry relative="1" as="geometry"/></mxCell>
<mxCell id="e5" edge="1" parent="1" source="core" target="core2"><mxGeometry relative="1" as="geometry"/></mxCell>
<mxCell id="e6" value="GE0/0/10" edge="1" parent="1" source="core2" target="dvr"><mxGeometry relative="1" as="geometry"/></mxCell>
</root></mxGraphModel></diagram></mxfile>"""


def nodes_by_name(parsed):
    return {n["name"]: n for n in parsed["nodes"]}


def test_parse_plain_diagram():
    p = drawio.parse(PLAIN.encode())
    n = nodes_by_name(p)
    assert set(n) == {"CORE-SW-01", "CORE-SW-02", "ACC-SW-01", "CAM-A01", "CAM-NEW-09", "DVR-01",
                      "Analog-cam-loading-bay"}
    assert p["skipped"] == 1  # the title text
    assert n["CORE-SW-01"]["type"] == "core_switch" and n["CORE-SW-01"]["ip"] == "10.10.0.1"
    assert n["ACC-SW-01"]["ip"] == "10.10.0.11" and n["ACC-SW-01"]["type"] == "access_switch"
    assert n["ACC-SW-01"]["uplink"] == "CORE-SW-01" and n["ACC-SW-01"]["uplink_port"] == "GE0/0/1"
    assert n["ACC-SW-01"]["location"] == "Gate A"
    assert n["CAM-A01"]["type"] == "ip_camera" and n["CAM-A01"]["vlan"] == "20"
    assert n["CAM-A01"]["uplink"] == "ACC-SW-01" and n["CAM-A01"]["uplink_port"] == "GE0/0/1"
    assert n["CAM-NEW-09"]["uplink_port"] == "GE0/0/9"
    assert n["Analog-cam-loading-bay"]["type"] == "analog_camera"
    assert n["Analog-cam-loading-bay"]["uplink"] == "DVR-01" and n["Analog-cam-loading-bay"]["uplink_port"] == "CH3"
    assert n["CORE-SW-02"]["uplink"] == ""  # two cores side by side: no parent
    assert n["DVR-01"]["uplink"] == "CORE-SW-02"


def compress(xml_text):
    model = xml_text[xml_text.index("<mxGraphModel>"):xml_text.index("</diagram>")]
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    data = c.compress(urllib.parse.quote(model).encode()) + c.flush()
    return f'<mxfile><diagram id="x" name="P1">{base64.b64encode(data).decode()}</diagram></mxfile>'


def test_parse_compressed():
    assert len(drawio.parse(compress(PLAIN).encode())["nodes"]) == 7


def test_parse_png_and_svg_exports():
    payload = urllib.parse.quote(PLAIN).encode()
    chunk = b"mxfile\x00" + payload
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4s", 13, b"IHDR") + b"\x00" * 13 + b"\x00" * 4
    png += struct.pack(">I4s", len(chunk), b"tEXt") + chunk + b"\x00" * 4
    assert len(drawio.parse(png)["nodes"]) == 7
    import html
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" content="{html.escape(PLAIN, quote=True)}"><g/></svg>'
    assert len(drawio.parse(svg.encode())["nodes"]) == 7


def test_rejects_bad_files():
    with pytest.raises(drawio.DrawioError):
        drawio.parse(b"hello")
    with pytest.raises(drawio.DrawioError):
        drawio.parse(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><mxfile/>')
    with pytest.raises(drawio.DrawioError):
        drawio.parse(b"\x89PNG\r\n\x1a\n")


def test_compare():
    devices = [
        {"id": 1, "name": "CORE-SW-01", "ip": "10.10.0.1", "device_type": "core_switch", "uplink_switch": "",
         "uplink_port": "", "vlan": "", "location": "", "status": "up"},
        {"id": 2, "name": "ACCESS-1", "ip": "10.10.0.11", "device_type": "access_switch",
         "uplink_switch": "CORE-SW-01", "uplink_port": "GigabitEthernet0/0/1", "vlan": "1", "location": "Gate A",
         "status": "up"},
        {"id": 3, "name": "CAM-A01", "ip": "10.10.20.111", "device_type": "ip_camera", "uplink_switch": "ACCESS-1",
         "uplink_port": "GE0/0/1", "vlan": "20", "location": "Gate A", "status": "down"},
        {"id": 4, "name": "OLD-CAM", "ip": "10.10.20.50", "device_type": "ip_camera", "uplink_switch": "",
         "uplink_port": "", "vlan": "", "location": "", "status": "down"},
    ]
    r = drawio.compare(drawio.parse(PLAIN.encode()), devices)
    matched = {m["device"]["name"]: m for m in r["matched"]}
    assert matched["ACCESS-1"]["how"] == "IP address" and matched["ACCESS-1"]["diffs"] == []
    assert matched["CAM-A01"]["how"] == "name"
    # CAM-A01's uplink is drawn to ACC-SW-01, which is the device we call ACCESS-1 -> no false difference.
    assert [d["field"] for d in matched["CAM-A01"]["diffs"]] == ["ip"]
    assert {x["name"] for x in r["new"]} == {"CORE-SW-02", "CAM-NEW-09", "DVR-01", "Analog-cam-loading-bay"}
    new = {x["name"]: x for x in r["new"]}
    assert new["CAM-NEW-09"]["drawn"]["uplink_switch"] == "ACCESS-1"
    assert new["Analog-cam-loading-bay"]["importable"]
    assert [d["name"] for d in r["missing"]] == ["OLD-CAM"]


def test_export_round_trip():
    devices = [
        {"id": 1, "name": "CORE-SW-01", "ip": "10.10.0.1", "device_type": "core_switch", "uplink_switch": "",
         "uplink_port": "", "vlan": "1", "location": "Server room", "status": "up", "headline": ""},
        {"id": 2, "name": "ACC-SW-01", "ip": "10.10.0.11", "device_type": "access_switch",
         "uplink_switch": "CORE-SW-01", "uplink_port": "GE0/0/1", "vlan": "1", "location": "Gate A",
         "status": "up", "headline": ""},
        *[{"id": 10 + i, "name": f"CAM-A{i:02d}", "ip": f"10.10.20.{100 + i}", "device_type": "ip_camera",
           "uplink_switch": "ACC-SW-01", "uplink_port": f"GE0/0/{i}", "vlan": "20", "location": "Gate A",
           "status": "down" if i == 3 else "up", "headline": "x"} for i in range(1, 8)],
        {"id": 30, "name": "DVR-01", "ip": "10.10.21.250", "device_type": "dvr", "uplink_switch": "CORE-SW-01",
         "uplink_port": "GE0/0/10", "vlan": "21", "location": "", "status": "up", "headline": ""},
        {"id": 31, "name": "ANA-01", "ip": "", "device_type": "analog_camera", "uplink_switch": "DVR-01",
         "uplink_port": "CH1", "vlan": "", "location": "", "status": "up", "headline": ""},
    ]
    xml = drawio.export(devices)
    assert "#dc2626" in xml  # CAM-A03 drawn red
    parsed = drawio.parse(xml.encode())
    r = drawio.compare(parsed, devices)
    assert len(r["matched"]) == len(devices) and r["new"] == [] and r["missing"] == []
    assert all(m["diffs"] == [] for m in r["matched"]), [m["diffs"] for m in r["matched"] if m["diffs"]]
    # No two boxes overlap.
    import xml.etree.ElementTree as ET
    boxes = [(float(g.get("x")), float(g.get("y"))) for g in ET.fromstring(xml).iter("mxGeometry")
             if g.get("width") == str(drawio.W)]
    assert len(boxes) == len(set(boxes)) == len(devices)


# A drawing in the style many real network diagrams use: icons without labels, names in separate
# text boxes, lines drawn freehand on top of icons (not attached), a trunk line running through
# several switches, junctions, a legend, cable colours and labelled site areas.
def _icon(cid, x, y, kind="l2_switch"):
    style = ("shape=mxgraph.cisco.wireless.wireless_bridge;" if kind == "bridge" else
             "image;image=img/lib/clip_art/networking/Firewall_02_128x128.png;" if kind == "firewall" else
             "image;image=img/lib/clip_art/networking/Switch_128x128.png;" if kind == "core" else
             f"shape=mxgraph.cisco19.rect;prIcon={kind};")
    return (f'<mxCell id="{cid}" value="" style="{style}" vertex="1" parent="1">'
            f'<mxGeometry x="{x}" y="{y}" width="100" height="100" as="geometry"/></mxCell>')


def _text(cid, x, y, html_value, w=200):
    return (f'<mxCell id="{cid}" value="{html_value}" style="text;html=1;" vertex="1" parent="1">'
            f'<mxGeometry x="{x}" y="{y}" width="{w}" height="40" as="geometry"/></mxCell>')


def _line(cid, x1, y1, x2, y2, color="#b85450"):
    return (f'<mxCell id="{cid}" edge="1" parent="1" style="endArrow=none;strokeColor={color};">'
            f'<mxGeometry relative="1" as="geometry"><mxPoint x="{x1}" y="{y1}" as="sourcePoint"/>'
            f'<mxPoint x="{x2}" y="{y2}" as="targetPoint"/></mxGeometry></mxCell>')


BR = "&lt;br&gt;"
FREEHAND = "<mxfile><diagram name='P'><mxGraphModel><root><mxCell id='0'/><mxCell id='1' parent='0'/>" + "".join([
    _icon("fw", 0, 0, "firewall"), _text("fwt", 0, 105, f"SITE Firewall{BR}10.0.255.1"),
    _icon("core", 0, 300, "core"),  # unnamed core switch
    _icon("dsw", -400, 600), _text("dswt", -400, 705, f"SITE-DSW-GATE-01{BR}10.0.100.11"),
    _icon("sw1", -600, 900), _text("sw1t", -600, 1005, f"SITE-SW-LANE-01{BR}10.0.100.12"),
    _icon("sw2", -200, 900), _text("sw2t", -200, 1005, f"SITE-SW-LANE-02{BR}10.0.100.13"),
    _icon("r1", 400, 600), _text("r1t", 400, 705, f"SITE-SW-YARD-01{BR}10.0.100.23"),
    _icon("r2", 700, 600), _text("r2t", 700, 705, f"SITE-SW-YARD-02{BR}10.0.100.24"),
    _icon("r3", 1000, 600), _text("r3t", 1000, 705, f"SITE-SW-YARD-03{BR}10.0.100.25"),
    _icon("b1", 400, 300, "bridge"), _text("b1t", 400, 405, f"SITE-WLB-{BR}Garbage{BR}10.0.10.85"),
    _icon("b2", 800, 300, "bridge"), _text("b2t", 800, 405, f"SITE-WLB-{BR}Garbage{BR}10.0.10.86"),
    _icon("d1", 1100, 300), _text("d1t", 1100, 405, f"SITE-dSW-{BR}Garbage"),
    # Site areas: a big rectangle with an area label inside.
    '<mxCell id="zone" value="" style="whiteSpace=wrap;dashed=1;" vertex="1" parent="1">'
    '<mxGeometry x="-700" y="550" width="700" height="600" as="geometry"/></mxCell>',
    _text("zonet", -680, 560, "MAIN GATE"),
    # Legend: an icon with a description (not a device), and a cable colour sample.
    _icon("leg", 2000, 0, "core"), _text("legt", 2000, 105, f"Core Switch{BR}(S5731-H24T4XC)"),
    '<mxCell id="legline" value="" style="line;strokeColor=#b85450;" vertex="1" parent="1">'
    '<mxGeometry x="2000" y="400" width="200" height="10" as="geometry"/></mxCell>',
    _text("leglinet", 2000, 430, "New Single Mode Fibre Optic"),
    # Freehand lines: firewall-core, core-dsw, junction from dsw down to both lanes.
    _line("l1", 50, 100, 50, 300), _line("l2", 50, 400, -350, 600),
    _line("l3", -350, 700, -350, 800), _line("l4", -550, 800, -150, 800),
    _line("l5", -550, 800, -550, 900), _line("l6", -150, 800, -150, 900),
    # Trunk through the yard switches, fed from the core.
    _line("l7", 100, 350, 300, 650), _line("l8", 300, 650, 1150, 650, "#000000"),
    # Wireless link: switch r1 - bridge b1 ~ bridge b2 - dump switch d1.
    _line("l9", 450, 600, 450, 400), _line("l10", 500, 350, 800, 350, "#000000"),
    _line("l11", 900, 350, 1100, 350, "#000000"),
]) + "</root></mxGraphModel></diagram></mxfile>"


def test_parse_freehand_real_world_style():
    p = drawio.parse(FREEHAND.encode())
    n = nodes_by_name(p)
    assert set(n) == {"SITE-Firewall", "SITE-DSW-GATE-01", "SITE-SW-LANE-01", "SITE-SW-LANE-02", "SITE-SW-YARD-01",
                      "SITE-SW-YARD-02", "SITE-SW-YARD-03", "SITE-WLB-Garbage-85", "SITE-WLB-Garbage-86",
                      "SITE-dSW-Garbage"}  # legend "Core Switch" is not a device
    assert n["SITE-Firewall"]["type"] == "router" and n["SITE-DSW-GATE-01"]["type"] == "distribution_switch"
    assert n["SITE-dSW-Garbage"]["type"] == "switch" and n["SITE-WLB-Garbage-85"]["type"] == "wireless_bridge"
    # The unnamed core is reported, and devices behind it hang off the next named device.
    assert p["unnamed"][0]["type"] == "switch" and "SITE-Firewall" in p["unnamed"][0]["neighbours"]
    assert n["SITE-DSW-GATE-01"]["uplink"] == "SITE-Firewall"
    assert n["SITE-SW-LANE-01"]["uplink"] == n["SITE-SW-LANE-02"]["uplink"] == "SITE-DSW-GATE-01"  # junction
    assert {n[f"SITE-SW-YARD-0{i}"]["uplink"] for i in (1, 2, 3)} == {"SITE-Firewall"}  # trunk through icons
    assert n["SITE-WLB-Garbage-85"]["uplink"] == "SITE-SW-YARD-01"
    assert n["SITE-WLB-Garbage-86"]["uplink"] == "SITE-WLB-Garbage-85"
    assert n["SITE-dSW-Garbage"]["uplink"] == "SITE-WLB-Garbage-86"
    assert n["SITE-SW-LANE-01"]["location"] == "MAIN GATE"
    assert n["SITE-DSW-GATE-01"]["cable"] == "New Single Mode Fibre Optic"


def test_compare_ignores_guesses_and_generic_types():
    p = drawio.parse(FREEHAND.encode())
    devices = [{"id": 1, "name": "SITE-SW-YARD-01", "ip": "10.0.100.23", "device_type": "access_switch",
                "uplink_switch": "CORE-STACK", "uplink_port": "", "vlan": "", "location": "Yard building",
                "status": "up"},
               {"id": 2, "name": "SITE-SW-LANE-01", "ip": "10.0.100.12", "device_type": "access_switch",
                "uplink_switch": "SITE-DSW-GATE-01", "uplink_port": "", "vlan": "", "location": "Gate lane 1",
                "status": "up"}]
    r = drawio.compare(p, devices)
    # "switch" in the drawing vs "access switch" in the records, a location guessed from the area box, and a
    # link that runs through an unnamed icon are not reported as differences.
    assert all(m["diffs"] == [] for m in r["matched"]), [m["diffs"] for m in r["matched"]]
    devices[1]["uplink_switch"] = "SOMEWHERE-ELSE"
    r = drawio.compare(p, devices)
    assert [d["field"] for m in r["matched"] for d in m["diffs"]] == ["uplink_switch"]  # a real disagreement
