import pytest

from app import alerts, db, repo
from app.vault import vault


@pytest.fixture
def cfg():
    vault.initialize("master-pass")
    alerts.save_config({"alert_enabled": "on", "alert_to": "ops@example.com", "smtp_user": "me@example.com",
                        "smtp_password": "app-pass", "smtp_host": "smtp.example.com", "smtp_port": "587",
                        "smtp_security": "starttls", "alert_after": "2", "alert_recovery": "on",
                        "alert_warnings": "on"})
    return alerts.get_config()


def dev(i, name, status, headline="", demo=None, switch=""):
    return {"id": i, "name": name, "ip": f"10.0.0.{i}", "status": status, "headline": headline, "enabled": 1,
            "demo_scenario": demo, "location": "", "uplink_switch": switch, "uplink_port": ""}


def seed(*names):
    for n in names:
        d = repo.device_defaults("ip_camera")
        d.update(name=n, ip="10.0.0.1")
        repo.save_device(d)


def test_config_validation(cfg):
    assert alerts.save_config({"alert_to": "not-an-email"})
    assert cfg["has_password"] and "app-pass" not in (db.get_setting("smtp_password") or "")
    assert alerts.recipients(cfg) == ["ops@example.com"]


def test_alert_only_after_repeated_failures_and_recovery(cfg):
    seed("CAM-1")
    down = [dev(1, "CAM-1", "down", "CAM-1 is not responding at all")]
    assert alerts.evaluate(down, cfg) == []            # 1st failure: wait
    assert [k for _, k in alerts.evaluate(down, cfg)] == ["down"]  # 2nd: alert
    assert alerts.evaluate(down, cfg) == []            # already notified
    assert [k for _, k in alerts.evaluate([dev(1, "CAM-1", "up")], cfg)] == ["recovered"]
    assert alerts.evaluate([dev(1, "CAM-1", "up")], cfg) == []


def test_blip_does_not_alert(cfg):
    seed("CAM-1")
    alerts.evaluate([dev(1, "CAM-1", "down")], cfg)
    assert alerts.evaluate([dev(1, "CAM-1", "up")], cfg) == []
    assert alerts.evaluate([dev(1, "CAM-1", "down")], cfg) == []


def test_compose_groups_under_dead_switch(cfg):
    seed("SW-3", "CAM-1", "CAM-2")
    changes = [(dev(1, "SW-3", "down", "No cable link on CORE port GE0/0/2"), "down"),
               (dev(2, "CAM-1", "down", "Cannot be reached because switch SW-3 is down", switch="SW-3"), "down"),
               (dev(3, "CAM-2", "down", "Cannot be reached because switch SW-3 is down", switch="SW-3"), "down")]
    subject, text, html_body = alerts.compose(changes, [c[0] for c in changes])
    assert subject == "[PKFZ Monitor] DOWN: SW-3 (+2 affected)"
    assert "Also down because of this switch: CAM-1, CAM-2" in text
    assert "<b>" in html_body


def test_after_round_sends_one_email(cfg, monkeypatch):
    seed("CAM-1", "CAM-2")
    sent = []
    monkeypatch.setattr(alerts, "send", lambda c, s, t, h=None: sent.append(s))
    monkeypatch.setattr(alerts.threading, "Thread", _ImmediateThread)
    devs = [dev(1, "CAM-1", "down", "x"), dev(2, "CAM-2", "up")]
    alerts.after_round(devs)
    alerts.after_round(devs)
    assert sent == ["[PKFZ Monitor] DOWN: CAM-1"]
    assert alerts.alert_log()[0]["ok"] == 1


def test_whole_network_down_sends_single_laptop_warning(cfg, monkeypatch):
    seed(*[f"CAM-{i}" for i in range(6)])
    sent = []
    monkeypatch.setattr(alerts, "send", lambda c, s, t, h=None: sent.append(s))
    monkeypatch.setattr(alerts.threading, "Thread", _ImmediateThread)
    devs = [dev(i + 1, f"CAM-{i}", "down") for i in range(6)]
    for _ in range(3):
        alerts.after_round(devs)
    assert sent == ["[PKFZ Monitor] Cannot reach 6 of 6 devices"]


def test_demo_devices_excluded_by_default(cfg):
    seed("CAM-1")
    d = [dev(1, "CAM-1", "down", demo="cable_unplugged")]
    alerts.evaluate(d, cfg)
    assert alerts.evaluate(d, cfg) == []


def test_friendly_gmail_error():
    import smtplib
    msg = alerts.friendly_error(smtplib.SMTPAuthenticationError(535, b"bad"))
    assert "App Password" in msg


class _ImmediateThread:
    def __init__(self, target, args=(), daemon=None, **kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)
