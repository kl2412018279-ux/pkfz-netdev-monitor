"""Email alerts.

To avoid noise, a device must fail several checks in a row before an alert is
sent, devices that are down only because their switch is down are grouped under
that switch, and one email is sent per check round at most. A recovery email
follows when things come back.
"""

import html
import logging
import re
import smtplib
import ssl
import threading
from email.message import EmailMessage

from . import config, db, repo
from .db import now
from .vault import vault

log = logging.getLogger(__name__)
UPSTREAM_RE = re.compile(r"^Cannot be reached because (?:switch|recorder|wireless bridge|firewall/router) (.+) is down$")

DEFAULTS = {
    "alert_enabled": "0",
    "smtp_host": "smtp.gmail.com",
    "smtp_port": "587",
    "smtp_security": "starttls",
    "smtp_user": "",
    "alert_to": "",
    "alert_after": "2",
    "alert_recovery": "1",
    "alert_warnings": "1",
    "alert_demo": "0",
}


def get_config() -> dict:
    cfg = {k: db.get_setting(k, v) for k, v in DEFAULTS.items()}
    cfg["has_password"] = bool(db.get_setting("smtp_password"))
    return cfg


def save_config(form: dict) -> list[str]:
    errors = []
    to = [a.strip() for a in re.split(r"[,;\s]+", form.get("alert_to", "")) if a.strip()]
    bad = [a for a in to if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", a)]
    if bad:
        errors.append(f"Not a valid email address: {', '.join(bad)}")
    try:
        port = int(form.get("smtp_port") or 587)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        errors.append("The mail server port must be a number (587 for Gmail).")
        port = 587
    try:
        after = max(1, min(10, int(form.get("alert_after") or 2)))
    except ValueError:
        after = 2
    if errors:
        return errors
    values = {
        "alert_enabled": "1" if form.get("alert_enabled") else "0",
        "smtp_host": (form.get("smtp_host") or "").strip(),
        "smtp_port": str(port),
        "smtp_security": form.get("smtp_security") if form.get("smtp_security") in ("starttls", "ssl", "none")
        else "starttls",
        "smtp_user": (form.get("smtp_user") or "").strip(),
        "alert_to": ", ".join(to),
        "alert_after": str(after),
        "alert_recovery": "1" if form.get("alert_recovery") else "0",
        "alert_warnings": "1" if form.get("alert_warnings") else "0",
        "alert_demo": "1" if form.get("alert_demo") else "0",
    }
    for k, v in values.items():
        db.set_setting(k, v)
    if form.get("smtp_password"):
        db.set_setting("smtp_password", vault.encrypt(form["smtp_password"]))
    return []


def recipients(cfg: dict) -> list[str]:
    return [a.strip() for a in cfg.get("alert_to", "").split(",") if a.strip()]


def friendly_error(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ("The mail server rejected the username/password. For Gmail you must use an App Password "
                "(Google Account > Security > 2-Step Verification > App passwords), not your normal password.")
    if isinstance(exc, (TimeoutError, ConnectionRefusedError, OSError)) and not isinstance(exc, smtplib.SMTPException):
        return (f"Could not reach the mail server ({exc}). The company network may block outgoing email, or this "
                f"laptop has no internet right now.")
    return str(exc)


def send(cfg: dict, subject: str, text: str, html_body: str | None = None) -> None:
    to = recipients(cfg)
    if not to:
        raise ValueError("No recipient email address is set.")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["smtp_user"] or to[0]
    msg["To"] = ", ".join(to)
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    password = ""
    if db.get_setting("smtp_password"):
        password = vault.decrypt(db.get_setting("smtp_password"))
    host, port = cfg["smtp_host"], int(cfg["smtp_port"])
    ctx = ssl.create_default_context()
    if cfg["smtp_security"] == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
    with server:
        if cfg["smtp_security"] == "starttls":
            server.starttls(context=ctx)
        if cfg["smtp_user"] and password:
            server.login(cfg["smtp_user"], password)
        server.send_message(msg)


def _log(subject: str, to: str, ok: bool, error: str = "") -> None:
    with db.db() as conn:
        conn.execute("INSERT INTO alert_log(at, subject, recipients, ok, error) VALUES(?, ?, ?, ?, ?)",
                     (now(), subject, to, 1 if ok else 0, error))
        conn.execute("DELETE FROM alert_log WHERE id NOT IN (SELECT id FROM alert_log ORDER BY id DESC LIMIT 500)")


def send_logged(cfg: dict, subject: str, text: str, html_body: str | None = None) -> str:
    """Send and record the result. Returns '' on success or a friendly error message."""
    try:
        send(cfg, subject, text, html_body)
        _log(subject, cfg["alert_to"], True)
        return ""
    except Exception as exc:  # noqa: BLE001
        err = friendly_error(exc)
        log.warning("alert email failed: %s", err)
        _log(subject, cfg["alert_to"], False, err)
        return err


def alert_log(limit: int = 50) -> list[dict]:
    with db.db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM alert_log ORDER BY id DESC LIMIT ?", (limit,))]


# ---------------------------------------------------------------------------
# Deciding what to alert about
# ---------------------------------------------------------------------------
def evaluate(devices: list[dict], cfg: dict) -> list[tuple[dict, str]]:
    """Update per-device alert state and return [(device, 'down'|'warning'|'recovered')] to notify."""
    after = int(cfg["alert_after"])
    with db.db() as conn:
        state = {r["device_id"]: dict(r) for r in conn.execute("SELECT * FROM alert_state")}
    changes, rows = [], []
    for d in devices:
        if not d["enabled"] or d["status"] in ("unknown", "paused"):
            continue
        st = d["status"]
        row = state.get(d["id"], {"bad_count": 0, "last_status": "", "notified": "up"})
        bad = st in ("down", "warning")
        bad_count = (row["bad_count"] + 1 if st == row["last_status"] else 1) if bad else 0
        notified = row["notified"]
        if bad and bad_count >= after and notified != st:
            if st == "down" or cfg["alert_warnings"] == "1":
                changes.append((d, st))
                notified = st
        elif st == "up" and notified in ("down", "warning"):
            if cfg["alert_recovery"] == "1":
                changes.append((d, "recovered"))
            notified = "up"
        rows.append((d["id"], bad_count, st, notified))
    with db.db() as conn:
        conn.executemany(
            "INSERT INTO alert_state(device_id, bad_count, last_status, notified) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(device_id) DO UPDATE SET bad_count=excluded.bad_count, last_status=excluded.last_status, "
            "notified=excluded.notified", rows)
    if cfg["alert_demo"] != "1":
        changes = [(d, k) for d, k in changes if not d.get("demo_scenario")]
    return changes


def compose(changes: list[tuple[dict, str]], devices: list[dict]) -> tuple[str, str, str]:
    """Build (subject, text, html). Devices down only because their switch is down are listed under it."""
    down_names = {d["name"] for d, k in changes if k == "down"}
    grouped: dict[str, list[dict]] = {}
    main = []
    for d, kind in changes:
        m = UPSTREAM_RE.match(d.get("headline") or "")
        if kind == "down" and m and m.group(1) in down_names:
            grouped.setdefault(m.group(1), []).append(d)
        else:
            main.append((d, kind))

    order = {"down": 0, "warning": 1, "recovered": 2}
    main.sort(key=lambda x: (order[x[1]], x[0]["name"]))
    total = len(devices)
    up = sum(1 for d in devices if d["status"] == "up")

    parts = {"down": [], "warning": [], "recovered": []}
    for d, kind in main:
        extra = f" (+{len(grouped[d['name']])} affected)" if grouped.get(d["name"]) else ""
        parts[kind].append(d["name"] + extra)
    label = {"down": "DOWN", "warning": "WARNING", "recovered": "RECOVERED"}
    subject = "[PKFZ Monitor] " + " | ".join(f"{label[k]}: {', '.join(v)}" for k, v in parts.items() if v)
    if len(subject) > 180:
        subject = subject[:177] + "..."

    text_lines, html_parts = [], []
    url = f"http://{config.HOST}:{config.PORT}"
    for d, kind in main:
        latest = repo.latest_result(d["id"]) if kind != "recovered" else None
        finding = latest["diagnosis"][0] if latest and latest["diagnosis"] else {}
        where = ", ".join(x for x in (d.get("location"),
                                      f"{d['uplink_switch']} port {d['uplink_port']}" if d.get("uplink_switch") else "")
                          if x)
        head = f"{label[kind]}: {d['name']} ({d['ip']})" + (f" - {where}" if where else "")
        text_lines.append(head)
        if kind == "recovered":
            text_lines.append("  Working normally again.")
        else:
            text_lines.append(f"  Problem: {d.get('headline')}")
            if finding.get("cause"):
                text_lines.append(f"  Why: {finding['cause']}")
            for i, step in enumerate(finding.get("steps", [])[:4], 1):
                text_lines.append(f"  {i}. {step}")
        if grouped.get(d["name"]):
            text_lines.append(f"  Also down because of this switch: {', '.join(x['name'] for x in grouped[d['name']])}")
        text_lines.append(f"  Details: {url}/devices/{d['id']}")
        text_lines.append("")

        color = {"down": "#b91c1c", "warning": "#b45309", "recovered": "#15803d"}[kind]
        h = [f'<div style="border-left:4px solid {color};padding:6px 12px;margin:0 0 14px">',
             f'<b style="color:{color}">{label[kind]}</b> <b>{html.escape(d["name"])}</b> '
             f'({html.escape(d["ip"])}){" &middot; " + html.escape(where) if where else ""}<br>']
        if kind == "recovered":
            h.append("Working normally again.")
        else:
            h.append(f"<b>{html.escape(d.get('headline') or '')}</b><br>{html.escape(finding.get('cause', ''))}")
            if finding.get("steps"):
                h.append("<ol>" + "".join(f"<li>{html.escape(s)}</li>" for s in finding["steps"][:4]) + "</ol>")
        if grouped.get(d["name"]):
            h.append(f"<div>Also down because of this switch: "
                     f"{html.escape(', '.join(x['name'] for x in grouped[d['name']]))}</div>")
        h.append("</div>")
        html_parts.append("".join(h))

    footer = (f"Now: {up} of {total} devices OK. Open the monitor on the monitoring laptop ({url}) for details. "
              f"Fixes are never applied automatically.")
    text = "\n".join(text_lines) + footer
    html_body = (f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px">{"".join(html_parts)}'
                 f'<p style="color:#637087">{html.escape(footer)}</p></div>')
    return subject, text, html_body


def after_round(devices: list[dict]) -> None:
    """Called by the monitor after every check round."""
    cfg = get_config()
    changes = evaluate(devices, cfg)
    if cfg["alert_enabled"] != "1" or not vault.unlocked:
        return

    real = [d for d in devices if d["enabled"] and (cfg["alert_demo"] == "1" or not d.get("demo_scenario"))]
    down = sum(1 for d in real if d["status"] == "down")
    outage = len(real) >= 5 and down / len(real) >= 0.8
    if outage:
        if db.get_setting("outage_notified") != "1":
            db.set_setting("outage_notified", "1")
            subject = f"[PKFZ Monitor] Cannot reach {down} of {len(real)} devices"
            text = ("Almost every device stopped answering at the same time. That usually means the monitoring "
                    "laptop itself lost its connection to the PKFZ network (unplugged, Wi-Fi changed, VPN off), "
                    "or the core network is down.\n\nCheck the laptop's network connection first.")
            threading.Thread(target=send_logged, args=(cfg, subject, text), daemon=True).start()
        return
    if down / max(1, len(real)) < 0.5:
        db.set_setting("outage_notified", "0")
    if changes:
        subject, text, html_body = compose(changes, real)
        threading.Thread(target=send_logged, args=(cfg, subject, text, html_body), daemon=True).start()
