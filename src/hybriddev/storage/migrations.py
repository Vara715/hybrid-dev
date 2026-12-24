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
    (10, """CREATE TABLE trusted_plugins(name TEXT PRIMARY KEY, path TEXT NOT NULL, sha256 TEXT NOT NULL);"""),
    (11, """CREATE TABLE IF NOT EXISTS model_registry(
             provider TEXT NOT NULL, model TEXT NOT NULL, catalogued INTEGER NOT NULL DEFAULT 1,
             available INTEGER NOT NULL DEFAULT 0, auth_required INTEGER,
             pricing_status TEXT NOT NULL DEFAULT 'unknown', free INTEGER NOT NULL DEFAULT 0,
             tool_calling TEXT NOT NULL DEFAULT 'unknown', reasoning TEXT NOT NULL DEFAULT 'unknown',
             input_types TEXT NOT NULL DEFAULT '["text"]', context_limit INTEGER,
             qualified INTEGER NOT NULL DEFAULT 0, experimental INTEGER NOT NULL DEFAULT 1,
             enabled INTEGER NOT NULL DEFAULT 1, reliability REAL,
             task_performance TEXT NOT NULL DEFAULT '{}', avg_duration REAL,
             rate_limited_until REAL, last_success REAL, last_failure REAL,
             privacy TEXT NOT NULL DEFAULT 'unknown', notes TEXT NOT NULL DEFAULT '[]',
             source TEXT NOT NULL DEFAULT 'discovered', updated_at REAL NOT NULL,
             PRIMARY KEY(provider, model));
           CREATE TABLE IF NOT EXISTS model_qualifications(
             id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, model TEXT NOT NULL,
             suite TEXT NOT NULL, suite_version TEXT NOT NULL, passed INTEGER NOT NULL,
             score REAL NOT NULL, results TEXT NOT NULL, started REAL NOT NULL, finished REAL NOT NULL);
           CREATE INDEX IF NOT EXISTS idx_model_qualifications_model ON model_qualifications(provider, model, id);
           CREATE TABLE IF NOT EXISTS model_stats(
             provider TEXT NOT NULL, model TEXT NOT NULL, category TEXT NOT NULL,
             success REAL NOT NULL DEFAULT 0, total REAL NOT NULL DEFAULT 0, avg_duration REAL,
             n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(provider, model, category));
           ALTER TABLE routing_decisions ADD COLUMN model TEXT;"""),
]
LATEST = MIGRATIONS[-1][0]


def _schema_version(c: sqlite3.Connection) -> int:
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('tasks','meta')")}
    if "meta" in tables:
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row:
            return int(row[0])
    return int("tasks" in tables)


def current_version(path: Path) -> int:
    if not path.exists() or path.stat().st_size == 0:
        return 0
    c = sqlite3.connect(path, timeout=30)
    try:
        return _schema_version(c)
    finally:
        c.close()


def migrate(store: Store) -> int:
    if current_version(store.path) == LATEST:
        return LATEST
    with store.tx() as c:
        # A competing process can finish an upgrade while this connection waits
        # for BEGIN IMMEDIATE. Only the writer that still sees old data backs it up.
        cur = _schema_version(c)
        if cur == LATEST:
            return cur
        if cur > LATEST:
            raise RuntimeError(f"database schema {cur} is newer than supported version {LATEST}")
        if cur >= 1:
            backup(store, store.path.with_suffix(f".bak-v{cur}"))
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


def prune(store: Store, older_than_days: int = 30, *, dry_run: bool = True, now: float | None = None) -> dict[str, int | bool | float]:
    """Prune old events, read notifications, and expired quota observations. Never removes audit logs, approvals, or tasks."""
    import time

    if older_than_days < 1:
        raise ValueError("older_than_days must be at least 1")
    cutoff = (time.time() if now is None else now) - older_than_days * 86400
    queries = {
        "events": ("SELECT COUNT(*) n FROM events WHERE ts < ?", "DELETE FROM events WHERE ts < ?"),
        "notifications": (
            "SELECT COUNT(*) n FROM notifications WHERE read=1 AND last_ts < ?",
            "DELETE FROM notifications WHERE read=1 AND last_ts < ?",
        ),
        "quota_obs": (
            "SELECT COUNT(*) n FROM quota_obs WHERE kind NOT IN ('auth_required','reset') AND until IS NOT NULL AND until < ? AND ts < ?",
            "DELETE FROM quota_obs WHERE kind NOT IN ('auth_required','reset') AND until IS NOT NULL AND until < ? AND ts < ?",
        ),
    }
    counts: dict[str, int] = {}
    if dry_run:
        for table, (count_sql, _) in queries.items():
            args = (cutoff, cutoff) if table == "quota_obs" else (cutoff,)
            counts[table] = int(store.one(count_sql, args)["n"])
    else:
        with store.tx() as c:
            for table, (count_sql, delete_sql) in queries.items():
                args = (cutoff, cutoff) if table == "quota_obs" else (cutoff,)
                counts[table] = int(c.execute(count_sql, args).fetchone()["n"])
                if counts[table]:
                    c.execute(delete_sql, args)
            store.audit("user", "db.prune", f"days={older_than_days} deleted={counts}")
    return {"dry_run": dry_run, "older_than_days": older_than_days, "cutoff": cutoff, **counts}
