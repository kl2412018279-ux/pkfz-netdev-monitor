"""SQLite storage. One short-lived connection per operation (thread safe)."""

import sqlite3
from contextlib import contextmanager
from datetime import datetime

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS credentials (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    username   TEXT NOT NULL DEFAULT '',
    secret     TEXT,              -- encrypted with the vault key
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    device_type   TEXT NOT NULL DEFAULT 'other',
    vendor        TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    ip            TEXT NOT NULL,
    mac           TEXT NOT NULL DEFAULT '',
    location      TEXT NOT NULL DEFAULT '',
    vlan          TEXT NOT NULL DEFAULT '',
    uplink_switch TEXT NOT NULL DEFAULT '',   -- name of the switch it plugs into
    uplink_port   TEXT NOT NULL DEFAULT '',
    credential_id INTEGER REFERENCES credentials(id) ON DELETE SET NULL,
    check_ping    INTEGER NOT NULL DEFAULT 1,
    check_ssh     INTEGER NOT NULL DEFAULT 0,
    check_http    INTEGER NOT NULL DEFAULT 0,
    check_rtsp    INTEGER NOT NULL DEFAULT 0,
    ssh_port      INTEGER NOT NULL DEFAULT 22,
    http_port     INTEGER NOT NULL DEFAULT 80,
    http_scheme   TEXT NOT NULL DEFAULT 'http',
    rtsp_port     INTEGER NOT NULL DEFAULT 554,
    notes         TEXT NOT NULL DEFAULT '',
    enabled       INTEGER NOT NULL DEFAULT 1,
    demo_scenario TEXT,                       -- set only for simulated demo devices
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS check_results (
    id         INTEGER PRIMARY KEY,
    device_id  INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    checked_at TEXT NOT NULL,
    status     TEXT NOT NULL,      -- up / warning / down
    headline   TEXT NOT NULL,
    results    TEXT NOT NULL,      -- JSON list of individual checks
    diagnosis  TEXT NOT NULL       -- JSON list of findings
);
CREATE INDEX IF NOT EXISTS idx_results_device ON check_results(device_id, id);

CREATE TABLE IF NOT EXISTS switch_snapshots (
    device_id    INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    collected_at TEXT NOT NULL,
    ok           INTEGER NOT NULL,
    error        TEXT NOT NULL DEFAULT '',
    data         TEXT NOT NULL,     -- parsed snapshot (JSON)
    raw          TEXT NOT NULL,     -- raw command outputs (JSON)
    good_at      REAL               -- unix time of the last successful read
);

CREATE TABLE IF NOT EXISTS actions (
    id          INTEGER PRIMARY KEY,
    created_at  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    switch_id   INTEGER,
    switch_name TEXT NOT NULL,
    port        TEXT NOT NULL,
    device_name TEXT NOT NULL DEFAULT '',
    params      TEXT NOT NULL DEFAULT '{}',
    commands    TEXT NOT NULL,
    status      TEXT NOT NULL,      -- running / done / failed
    output      TEXT NOT NULL DEFAULT '',
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS alert_state (
    device_id   INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    bad_count   INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL DEFAULT '',
    notified    TEXT NOT NULL DEFAULT 'up'
);

CREATE TABLE IF NOT EXISTS alert_log (
    id         INTEGER PRIMARY KEY,
    at         TEXT NOT NULL,
    subject    TEXT NOT NULL,
    recipients TEXT NOT NULL,
    ok         INTEGER NOT NULL,
    error      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS port_baseline (
    device_id   INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    port        TEXT NOT NULL,      -- short form, e.g. GE1/0/7
    link_type   TEXT NOT NULL DEFAULT '',
    vlan        TEXT NOT NULL DEFAULT '',
    trunk_vlans TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (device_id, port)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id     INTEGER PRIMARY KEY,
    at     TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db():
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)


def get_setting(key: str, default: str | None = None) -> str | None:
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def audit(action: str, detail: str = "") -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO audit_log(at, action, detail) VALUES(?, ?, ?)", (now(), action, detail)
        )
