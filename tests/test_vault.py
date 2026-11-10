import pytest

from app import repo
from app.vault import Vault, VaultLocked


def test_setup_unlock_and_encrypt():
    v = Vault()
    assert not v.is_initialized()
    v.initialize("correct horse")
    token = v.encrypt("s3cret")
    assert token != "s3cret"
    v.lock()
    with pytest.raises(VaultLocked):
        v.decrypt(token)
    assert not v.unlock("wrong password")
    assert v.unlock("correct horse")
    assert v.decrypt(token) == "s3cret"


def test_short_password_rejected():
    with pytest.raises(ValueError):
        Vault().initialize("short")


def test_change_password_reencrypts():
    v = Vault()
    v.initialize("old-password")
    cid = repo.save_credential("Switches", "admin", v.encrypt("Huawei@123"), "")
    assert not v.change_password("not-it", "new-password")
    assert v.change_password("old-password", "new-password")
    v.lock()
    assert not v.unlock("old-password")
    assert v.unlock("new-password")
    assert v.decrypt(repo.get_credential(cid)["secret"]) == "Huawei@123"
