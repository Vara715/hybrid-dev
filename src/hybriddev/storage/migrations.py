"""Versioned, forward-only schema migrations with an automatic pre-upgrade backup.
(Lightweight in-house runner instead of Alembic: the schema is plain SQLite and stays dependency-free.)"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hybriddev.storage.db import Store


def _m1() -> str:
    from hybriddev.storage.db import SCHEMA
    return SCHEMA  # idempotent (CREATE ... IF NOT EXISTS): also adopts databases created before versioning


MIGRATIONS: list[tuple[int, str]] = [
    (2, """CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);
           CREATE INDEX IF NOT EXISTS idx_tasks_run ON tasks(run_id, seq);
           CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id, state);
           CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
           CREATE INDEX IF NOT EXISTS idx_attempts_task ON attempts(task_id);"""),
    (3, """CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
             run_id TEXT REFERENCES runs(id), source TEXT NOT NULL, kind TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER,
             sensitive INTEGER NOT NULL DEFAULT 0, meta TEXT, text TEXT, created_at REAL NOT NULL);
           CREATE INDEX IF NOT EXISTS idx_documents_run ON documents(run_id);
           CREATE TABLE IF NOT EXISTS reviews(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
             attempt INTEGER, provider TEXT, verdict TEXT NOT NULL, findings TEXT, ts REAL NOT NULL);
           CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, last_ts REAL NOT NULL,
             kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT, dedupe_key TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 1,
             read INTEGER NOT NULL DEFAULT 0, delivered INTEGER NOT NULL DEFAULT 0);
           CREATE INDEX IF NOT EXISTS idx_notif_key ON notifications(dedupe_key, last_ts);"""),
    (4, """CREATE TABLE IF NOT EXISTS document_images(document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
             content BLOB NOT NULL);"""),
    (5, """CREATE TABLE IF NOT EXISTS provider_calls(id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL,
             role TEXT NOT NULL, task_id TEXT NOT NULL, started REAL NOT NULL);
           CREATE INDEX IF NOT EXISTS idx_calls_window ON provider_calls(provider,started);"""),
    (6, """CREATE TABLE IF NOT EXISTS verification_baselines(task_id TEXT REFERENCES tasks(id), revision TEXT,
             command TEXT, status TEXT, exit_code INTEGER, duration REAL, output TEXT, ts REAL,
             PRIMARY KEY(task_id, revision, command));"""),
    (7, """CREATE TABLE IF NOT EXISTS memory_context(entry_id TEXT PRIMARY KEY REFERENCES memory_entries(id) ON DELETE CASCADE,
             revision TEXT, include_in_context INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL);"""),
    (8, """ALTER TABLE approvals ADD COLUMN source_branch TEXT;
           ALTER TABLE approvals ADD COLUMN target_branch TEXT;
           ALTER TABLE approvals ADD COLUMN checkpoint TEXT;"""),
    (9, """CREATE TABLE python_files(project_id TEXT NOT NULL, path TEXT NOT NULL,
             symbols TEXT NOT NULL, imports TEXT NOT NULL, PRIMARY KEY(project_id,path),
             FOREIGN KEY(project_id,path) REFERENCES indexed_files(project_id,path) ON DELETE CASCADE);
           UPDATE indexed_files SET sha='' WHERE path LIKE '%.py';"""),
]
LATEST = MIGRATIONS[-1][0]


def current_version(path: Path) -> int:
    if not path.exists() or path.stat().st_size == 0:
        return 0
    c = sqlite3.connect(path)
    try:
        r = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(r[0]) if r else (1 if c.execute("SELECT 1 FROM sqlite_master WHERE name='tasks'").fetchone() else 0)
    except sqlite3.OperationalError:
        return 0
    finally:
        c.close()


def migrate(store: Store) -> int:
    cur = current_version(store.path)
    if cur > LATEST:
        raise RuntimeError(f"database schema {cur} is newer than supported version {LATEST}")
    if cur == LATEST:
        return cur
    if cur >= 1:  # existing data: keep a restorable copy before touching it
        backup(store, store.path.with_suffix(f".bak-v{cur}"))
    with store.tx() as c:
        scripts = ([_m1()] if cur == 0 else []) + [sql for ver, sql in MIGRATIONS if ver > cur]
        for script in scripts:
            # All migration scripts consist of individual DDL statements. executescript()
            # would implicitly commit the transaction before executing them.
            for statement in script.split(";"):
                if statement.strip():
                    c.execute(statement)
        c.execute("INSERT INTO meta VALUES('schema_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(LATEST),))
    return LATEST


def backup(store: Store, dest: Path) -> Path:
    """Consistent online backup using SQLite's backup API (safe while the daemon is running)."""
    if dest.resolve() == store.path.resolve():
        raise ValueError("backup destination must differ from the current database")
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(store.path)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest
