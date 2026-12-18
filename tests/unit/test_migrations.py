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
