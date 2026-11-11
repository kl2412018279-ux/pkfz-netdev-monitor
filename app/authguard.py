"""Stop retrying a rejected password, so the device does not lock the account.

Many recorders (e.g. Hikvision) and switches lock a user, or block this laptop's IP,
after a few failed logins. After a rejected password we pause automatic logins
to that device for a while. Saving a new password in Logins (or linking another
login) lifts the pause immediately, and the manual "Read now" buttons always try once.
"""

import hashlib
import json
import time

from . import db

PAUSE_SECONDS = 30 * 60


def _key(device_id: int) -> str:
    return f"authfail:{device_id}"


def _fingerprint(cred: dict) -> str:
    raw = f"{cred.get('id')}|{cred.get('username')}|{cred.get('secret') or ''}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def paused(device: dict, cred: dict) -> int:
    """Seconds left in the pause, or 0 if logging in is allowed."""
    value = db.get_setting(_key(device["id"]))
    if not value:
        return 0
    try:
        data = json.loads(value)
    except ValueError:
        return 0
    if data.get("fp") != _fingerprint(cred):
        clear(device)  # the login was changed: try again
        return 0
    return max(0, int(data.get("until", 0) - time.time()))


def record_failure(device: dict, cred: dict) -> None:
    db.set_setting(_key(device["id"]), json.dumps({"fp": _fingerprint(cred), "until": time.time() + PAUSE_SECONDS}))
    db.audit("login_rejected", f"{device['name']}: automatic logins paused for {PAUSE_SECONDS // 60} minutes")


def clear(device: dict) -> None:
    with db.db() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (_key(device["id"]),))


def message(seconds_left: int) -> str:
    minutes = max(1, round(seconds_left / 60))
    return (f"The saved password was rejected, so automatic logins to this device are paused for {minutes} more "
            f"minute(s) to avoid locking the account. Save the correct password in Logins to try again now.")
