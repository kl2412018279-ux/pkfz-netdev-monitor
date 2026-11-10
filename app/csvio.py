"""Import and export the device inventory as CSV (opens in Excel)."""

import csv
import io

from . import config, repo

COLUMNS = [
    "name", "device_type", "ip", "vendor", "model", "mac", "location", "vlan", "uplink_switch", "uplink_port",
    "credential_profile", "check_ping", "check_ssh", "check_http", "check_rtsp", "ssh_port", "http_port",
    "http_scheme", "rtsp_port", "notes",
]

TEMPLATE_ROWS = [
    {"name": "CORE-SW-01", "device_type": "core_switch", "ip": "192.168.1.1", "vendor": "Huawei",
     "model": "S5300", "location": "Server room", "credential_profile": "Huawei switches"},
    {"name": "ACC-SW-01", "device_type": "access_switch", "ip": "192.168.1.11", "vendor": "Huawei",
     "model": "S5300", "location": "Gate A", "uplink_switch": "CORE-SW-01", "uplink_port": "GE0/0/1",
     "credential_profile": "Huawei switches"},
    {"name": "CAM-01", "device_type": "ip_camera", "ip": "192.168.20.101", "vendor": "Hikvision",
     "location": "Gate A pole 1", "vlan": "20", "uplink_switch": "ACC-SW-01", "uplink_port": "GE0/0/1",
     "credential_profile": "Cameras"},
]

_TRUE = {"1", "y", "yes", "true", "x", "on"}
_FALSE = {"0", "n", "no", "false", "off"}


def template_csv() -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS)
    w.writeheader()
    for row in TEMPLATE_ROWS:
        w.writerow(row)
    return buf.getvalue()


def export_csv() -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore")
    w.writeheader()
    for d in repo.list_devices():
        if d.get("demo_scenario"):
            continue
        row = dict(d)
        row["credential_profile"] = d.get("credential_name") or ""
        w.writerow(row)
    return buf.getvalue()


def _flag(value, default):
    v = (value or "").strip().lower()
    if v in _TRUE:
        return 1
    if v in _FALSE:
        return 0
    return default


def _int(value, default):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def import_csv(text: str) -> dict:
    """Add or update devices by name. Returns {"added", "updated", "errors": [..]}."""
    text = text.lstrip("﻿")  # Excel adds a BOM
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "name" not in [f.strip().lower() for f in reader.fieldnames]:
        return {"added": 0, "updated": 0, "errors": ["The file needs a header row with at least 'name' and 'ip'."]}
    creds = {c["name"].lower(): c["id"] for c in repo.list_credentials()}
    added = updated = 0
    errors = []
    for line_no, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        name, ip = row.get("name", ""), row.get("ip", "")
        if not name and not ip:
            continue
        dtype = row.get("device_type") or "other"
        if not name or (not ip and dtype != "analog_camera"):
            errors.append(f"Line {line_no}: needs both a name and an IP address.")
            continue
        if dtype not in config.DEVICE_TYPES:
            errors.append(f"Line {line_no} ({name}): unknown device_type '{dtype}'. "
                          f"Use one of: {', '.join(config.DEVICE_TYPES)}.")
            continue
        existing = repo.get_device_by_name(name)
        data = repo.device_defaults(dtype) if not existing else {f: existing[f] for f in repo.DEVICE_FIELDS}
        data.update(name=name, ip=ip, device_type=dtype)
        for f in ("vendor", "model", "mac", "location", "vlan", "uplink_switch", "uplink_port", "notes"):
            if row.get(f):
                data[f] = row[f]
        for f in ("check_ping", "check_ssh", "check_http", "check_rtsp"):
            data[f] = _flag(row.get(f), data[f])
        for f in ("ssh_port", "http_port", "rtsp_port"):
            data[f] = _int(row.get(f), data[f])
        if row.get("http_scheme") in ("http", "https"):
            data["http_scheme"] = row["http_scheme"]
        profile = row.get("credential_profile", "")
        if profile:
            if profile.lower() in creds:
                data["credential_id"] = creds[profile.lower()]
            else:
                errors.append(f"Line {line_no} ({name}): credential profile '{profile}' does not exist yet. "
                              f"Device imported without a login. Create the profile, then edit the device.")
        if existing:
            repo.save_device(data, existing["id"])
            updated += 1
        else:
            repo.save_device(data)
            added += 1
    return {"added": added, "updated": updated, "errors": errors}
