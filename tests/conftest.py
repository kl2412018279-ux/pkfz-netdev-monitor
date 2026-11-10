import pytest


@pytest.fixture(autouse=True)
def temp_data_dir(tmp_path, monkeypatch):
    from app import config, db
    from app.vault import vault

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "monitor.db")
    db.init_db()
    vault.lock()
    yield tmp_path
    vault.lock()
