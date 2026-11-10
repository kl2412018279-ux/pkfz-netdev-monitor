"""Database access for devices, credentials, and check results."""

import json

from . import config
from .db import db, now

DEVICE_FIELDS = [
    "name", "device_type", "vendor", "model", "ip", "mac", "location", "vlan", "uplink_switch",
    "uplink_port", "credential_id", "check_ping", "check_ssh", "check_http", "check_rtsp", "ssh_port",
    "http_port", "http_scheme", "rtsp_port", "notes", "enabled", "demo_scenario",
]


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------
def list_credentials() -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            "SELECT c.id, c.name, c.username, c.notes, c.created_at, "
            "(SELECT COUNT(*) FROM devices d WHERE d.credential_id = c.id) AS device_count "
            "FROM credentials c ORDER BY c.name"
        ).fetchall()
    return [dict(r) for r in rows]


def get_credential(cred_id: int) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM credentials WHERE id = ?", (cred_id,)).fetchone()
    return dict(row) if row else None


def get_credential_by_name(name: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM credentials WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


def save_credential(name: str, username: str, secret_enc: str | None, notes: str,
                    cred_id: int | None = None) -> int:
    with db() as conn:
        if cred_id is None:
            cur = conn.execute(
                "INSERT INTO credentials(name, username, secret, notes, created_at) VALUES(?, ?, ?, ?, ?)",
                (name, username, secret_enc, notes, now()),
            )
            return cur.lastrowid
        if secret_enc is None:  # keep existing password
            conn.execute("UPDATE credentials SET name=?, username=?, notes=? WHERE id=?",
                         (name, username, notes, cred_id))
        else:
            conn.execute("UPDATE credentials SET name=?, username=?, secret=?, notes=? WHERE id=?",
                         (name, username, secret_enc, notes, cred_id))
        return cred_id


def delete_credential(cred_id: int) -> None:
    with db() as conn:
        conn.execute("DELETE FROM credentials WHERE id = ?", (cred_id,))


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------
_LATEST_SQL = """
SELECT d.*, c.name AS credential_name,
       r.status AS status, r.headline AS headline, r.checked_at AS checked_at
FROM devices d
LEFT JOIN credentials c ON c.id = d.credential_id
LEFT JOIN check_results r ON r.id = (
    SELECT id FROM check_results WHERE device_id = d.id ORDER BY id DESC LIMIT 1)
"""


def _decorate(row) -> dict:
    d = dict(row)
    d["type_label"] = config.DEVICE_TYPES.get(d["device_type"], d["device_type"])
    if not d["enabled"]:
        d["status"] = "paused"
    elif not d.get("status"):
        d["status"] = "unknown"
    return d


def list_devices() -> list[dict]:
    with db() as conn:
        rows = conn.execute(_LATEST_SQL + " ORDER BY d.name").fetchall()
    return [_decorate(r) for r in rows]


def get_device(device_id: int) -> dict | None:
    with db() as conn:
        row = conn.execute(_LATEST_SQL + " WHERE d.id = ?", (device_id,)).fetchone()
    return _decorate(row) if row else None


def get_device_by_name(name: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT id FROM devices WHERE name = ?", (name,)).fetchone()
    return get_device(row["id"]) if row else None


def save_device(data: dict, device_id: int | None = None) -> int:
    values = [data.get(f) for f in DEVICE_FIELDS]
    with db() as conn:
        if device_id is None:
            cols = ", ".join(DEVICE_FIELDS + ["created_at"])
            marks = ", ".join("?" * (len(DEVICE_FIELDS) + 1))
            cur = conn.execute(f"INSERT INTO devices({cols}) VALUES({marks})", values + [now()])
            return cur.lastrowid
        old = conn.execute("SELECT name FROM devices WHERE id = ?", (device_id,)).fetchone()
        sets = ", ".join(f"{f} = ?" for f in DEVICE_FIELDS)
        conn.execute(f"UPDATE devices SET {sets} WHERE id = ?", values + [device_id])
        # Keep uplink references valid when a switch is renamed.
        if old and old["name"] != data["name"]:
            conn.execute("UPDATE devices SET uplink_switch = ? WHERE uplink_switch = ?",
                         (data["name"], old["name"]))
        return device_id


def delete_device(device_id: int) -> None:
    with db() as conn:
        conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))


def device_defaults(device_type: str) -> dict:
    ping, ssh, http, rtsp = config.DEFAULT_CHECKS.get(device_type, (1, 0, 0, 0))
    return {
        "name": "", "device_type": device_type, "vendor": "", "model": "", "ip": "", "mac": "",
        "location": "", "vlan": "", "uplink_switch": "", "uplink_port": "", "credential_id": None,
        "check_ping": ping, "check_ssh": ssh, "check_http": http, "check_rtsp": rtsp, "ssh_port": 22,
        "http_port": 80, "http_scheme": "http", "rtsp_port": 554, "notes": "", "enabled": 1,
        "demo_scenario": None,
    }


# ---------------------------------------------------------------------------
# Check results
# ---------------------------------------------------------------------------
def store_result(device_id: int, status: str, headline: str, results: list, diagnosis: list) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO check_results(device_id, checked_at, status, headline, results, diagnosis) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (device_id, now(), status, headline, json.dumps(results), json.dumps(diagnosis)),
        )
        conn.execute(
            "DELETE FROM check_results WHERE device_id = ? AND id NOT IN ("
            "SELECT id FROM check_results WHERE device_id = ? ORDER BY id DESC LIMIT ?)",
            (device_id, device_id, config.HISTORY_KEEP_PER_DEVICE),
        )


def latest_result(device_id: int) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM check_results WHERE device_id = ? ORDER BY id DESC LIMIT 1",
                           (device_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["results"] = json.loads(d["results"])
    d["diagnosis"] = json.loads(d["diagnosis"])
    return d


def history(device_id: int, limit: int = 30) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            "SELECT checked_at, status, headline FROM check_results WHERE device_id = ? "
            "ORDER BY id DESC LIMIT ?", (device_id, limit)).fetchall()
    return [dict(r) for r in rows]


def audit_log(limit: int = 200) -> list[dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
