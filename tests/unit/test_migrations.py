import sqlite3

from hybriddev.storage.db import SCHEMA, Store
from hybriddev.storage.migrations import LATEST, backup, current_version


def test_fresh_db_is_latest_and_idempotent(tmp_path):
    s = Store(tmp_path / "a.db")
    assert current_version(s.path) == LATEST
    Store(tmp_path / "a.db")  # reopening must not fail or re-backup
    assert not list(tmp_path.glob("*.bak-*"))


def test_legacy_unversioned_db_is_upgraded_with_backup(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript(SCHEMA)
    c.execute("INSERT INTO projects VALUES('p1','n','/x',5,0)")
    c.commit()
    c.close()
    assert current_version(p) == 1
    s = Store(p)
    assert current_version(p) == LATEST
    assert s.one("SELECT name FROM projects WHERE id='p1'")["name"] == "n"   # data preserved
    assert list(tmp_path.glob("old.bak-v1"))                                  # backup taken


def test_online_backup_is_restorable(tmp_path):
    s = Store(tmp_path / "a.db")
    s.add_project(tmp_path)
    b = backup(s, tmp_path / "out" / "copy.db")
    assert Store(b).one("SELECT COUNT(*) n FROM projects")["n"] == 1


def test_simultaneous_upgrade_preserves_one_preupgrade_backup(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from hybriddev.storage import migrations

    path = tmp_path / "shared.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO projects VALUES('old','existing','/project',5,0)")
    first_read = Barrier(2)
    def synchronized_version(database):
        version = current_version(database)
        first_read.wait(timeout=5)
        return version

    monkeypatch.setattr(migrations, "current_version", synchronized_version)
    with ThreadPoolExecutor(max_workers=2) as pool:
        stores = list(pool.map(Store, [path, path]))
    assert all(db.one("SELECT name FROM projects WHERE id='old'")["name"] == "existing" for db in stores)
    assert current_version(path) == LATEST
    backup_file, = tmp_path.glob("*.bak-*")
    assert current_version(backup_file) == 1
    with sqlite3.connect(backup_file) as conn:
        assert conn.execute("SELECT name FROM projects").fetchone()[0] == "existing"
