"""Encrypted credential vault.

Device passwords are encrypted with a key derived from the master password
(scrypt + Fernet/AES). The master password itself is never stored; only a
random salt and an encrypted check value are kept, so a stolen database is
useless without the master password. There is no recovery if it is forgotten.
"""

import base64
import os
import threading

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import db

_CHECK_PLAINTEXT = b"pkfz-vault-ok"
MIN_PASSWORD_LENGTH = 8


class VaultLocked(Exception):
    pass


def _derive_key(password: str, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1)
    return base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))


class Vault:
    def __init__(self) -> None:
        self._fernet: Fernet | None = None
        self._lock = threading.Lock()

    # -- state ---------------------------------------------------------------
    def is_initialized(self) -> bool:
        return db.get_setting("vault_salt") is not None

    @property
    def unlocked(self) -> bool:
        return self._fernet is not None

    # -- setup / unlock ------------------------------------------------------
    def initialize(self, password: str) -> None:
        if self.is_initialized():
            raise RuntimeError("Vault already set up")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Master password must be at least {MIN_PASSWORD_LENGTH} characters")
        salt = os.urandom(16)
        fernet = Fernet(_derive_key(password, salt))
        db.set_setting("vault_salt", base64.b64encode(salt).decode())
        db.set_setting("vault_check", fernet.encrypt(_CHECK_PLAINTEXT).decode())
        with self._lock:
            self._fernet = fernet

    def _fernet_for(self, password: str) -> Fernet | None:
        salt = base64.b64decode(db.get_setting("vault_salt") or "")
        fernet = Fernet(_derive_key(password, salt))
        try:
            ok = fernet.decrypt((db.get_setting("vault_check") or "").encode()) == _CHECK_PLAINTEXT
        except InvalidToken:
            ok = False
        return fernet if ok else None

    def unlock(self, password: str) -> bool:
        if not self.is_initialized():
            return False
        fernet = self._fernet_for(password)
        if fernet is None:
            return False
        with self._lock:
            self._fernet = fernet
        return True

    def lock(self) -> None:
        with self._lock:
            self._fernet = None

    # -- encrypt / decrypt ---------------------------------------------------
    def encrypt(self, plaintext: str) -> str:
        if self._fernet is None:
            raise VaultLocked()
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode()

    def decrypt(self, token: str | None) -> str:
        if not token:
            return ""
        if self._fernet is None:
            raise VaultLocked()
        return self._fernet.decrypt(token.encode()).decode("utf-8")

    def change_password(self, old: str, new: str) -> bool:
        """Re-encrypt every stored secret under a new master password."""
        if len(new) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Master password must be at least {MIN_PASSWORD_LENGTH} characters")
        old_fernet = self._fernet_for(old)
        if old_fernet is None:
            return False
        salt = os.urandom(16)
        new_fernet = Fernet(_derive_key(new, salt))
        with db.db() as conn:
            for row in conn.execute("SELECT id, secret FROM credentials").fetchall():
                if row["secret"]:
                    plain = old_fernet.decrypt(row["secret"].encode())
                    conn.execute(
                        "UPDATE credentials SET secret = ? WHERE id = ?",
                        (new_fernet.encrypt(plain).decode(), row["id"]),
                    )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'vault_salt'",
                (base64.b64encode(salt).decode(),),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'vault_check'",
                (new_fernet.encrypt(_CHECK_PLAINTEXT).decode(),),
            )
        with self._lock:
            self._fernet = new_fernet
        return True


vault = Vault()
