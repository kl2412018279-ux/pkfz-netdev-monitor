from app import authguard, monitor, repo, switchdata
from app.vault import vault
from tests.fake_huawei import FakeSwitch


def _switch(port, cred_id):
    d = repo.device_defaults("access_switch")
    d.update(name="SW-REAL", ip="127.0.0.1", vendor="Huawei", ssh_port=port, credential_id=cred_id, check_ping=0)
    return repo.get_device(repo.save_device(d))


def test_wrong_password_pauses_logins_until_password_changed():
    vault.initialize("master-pass")
    cid = repo.save_credential("Switches", "admin", vault.encrypt("wrong"), "")
    with FakeSwitch() as sw:
        device = _switch(sw.port, cid)
        snap = switchdata.collect_switch(device)
        assert not snap["ok"] and "rejected" in snap["error"]
        logins = sw.commands.count("screen-length 0 temporary")

        # Automatic reads and SSH checks no longer try to log in.
        snap = switchdata.collect_switch(device)
        assert "paused" in snap["error"]
        r = monitor.run_device_checks(device)
        assert r[0]["data"]["auth_failed"] and "paused" in r[0]["message"]

        # Saving the right password lifts the pause.
        repo.save_credential("Switches", "admin", vault.encrypt("Huawei@123"), "", cid)
        snap = switchdata.collect_switch(device)
        assert snap["ok"]
        assert authguard.paused(device, repo.get_credential(cid)) == 0
    assert logins == 0  # the rejected attempt never got a shell


def test_manual_read_still_tries_once():
    vault.initialize("master-pass")
    cid = repo.save_credential("Switches", "admin", vault.encrypt("wrong"), "")
    with FakeSwitch() as sw:
        device = _switch(sw.port, cid)
        switchdata.collect_switch(device)
        snap = switchdata.collect_switch(device, force=True)
        assert "rejected" in snap["error"]  # a real attempt, not the pause message
