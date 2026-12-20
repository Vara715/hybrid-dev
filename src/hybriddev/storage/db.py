"""SQLite (WAL) persistence. One authoritative store shared by CLI, daemon, API and TUI."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from hybriddev.core.models import TRANSITIONS, InvalidTransition, TaskState

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, root TEXT NOT NULL UNIQUE,
  priority INTEGER NOT NULL DEFAULT 5, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
  prompt TEXT NOT NULL, mode TEXT NOT NULL, profile TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ACTIVE',
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, key TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
  project_id TEXT NOT NULL REFERENCES projects(id), seq INTEGER NOT NULL, spec TEXT NOT NULL,
  state TEXT NOT NULL, assigned_provider TEXT, assigned_model TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  escalated INTEGER NOT NULL DEFAULT 0, failure_context TEXT, result TEXT, workspace TEXT, branch TEXT,
  base_commit TEXT, lease_owner TEXT, lease_expires REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE(run_id, key));
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
CREATE TABLE IF NOT EXISTS task_deps(task_id TEXT NOT NULL REFERENCES tasks(id), depends_on TEXT NOT NULL REFERENCES tasks(id),
  PRIMARY KEY(task_id, depends_on));
CREATE TABLE IF NOT EXISTS transitions(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
  from_state TEXT, to_state TEXT NOT NULL, reason TEXT, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, task_id TEXT, kind TEXT NOT NULL,
  payload TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
  provider TEXT NOT NULL, model TEXT, started REAL NOT NULL, finished REAL, outcome TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS routing_decisions(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
  provider TEXT, score REAL, explanation TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS quota_obs(id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, kind TEXT NOT NULL,
  detail TEXT, until REAL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, run_id TEXT, task_id TEXT, action TEXT NOT NULL, risk TEXT,
  description TEXT, status TEXT NOT NULL DEFAULT 'PENDING', applied INTEGER NOT NULL DEFAULT 0,
  decided_by TEXT, decided_at REAL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS verification_results(id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
  attempt INTEGER, command TEXT NOT NULL, status TEXT NOT NULL, exit_code INTEGER, duration REAL, output TEXT, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS provider_stats(provider TEXT NOT NULL, category TEXT NOT NULL, success REAL NOT NULL DEFAULT 0,
  total REAL NOT NULL DEFAULT 0, avg_duration REAL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(provider, category));
CREATE TABLE IF NOT EXISTS memory_entries(id TEXT PRIMARY KEY, scope TEXT NOT NULL, project_id TEXT, key TEXT NOT NULL,
  value TEXT NOT NULL, source TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS indexed_files(project_id TEXT NOT NULL, path TEXT NOT NULL, sha TEXT NOT NULL, size INTEGER,
  PRIMARY KEY(project_id, path));
CREATE VIRTUAL TABLE IF NOT EXISTS file_fts USING fts5(project_id UNINDEXED, path UNINDEXED, content);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT, action TEXT NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:10]


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()
        path.parent.mkdir(parents=True, exist_ok=True)
        from hybriddev.storage.migrations import migrate
        migrate(self)

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        if active := getattr(self._local, "connection", None):
            yield active
            return
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            # Concurrent first opens can both try to upgrade a shared lock while
            # enabling WAL. SQLite returns BUSY immediately for that operation.
            deadline = time.monotonic() + 30
            while True:
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            c.execute("PRAGMA foreign_keys=ON")
            yield c
        finally:
            c.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        if active := getattr(self._local, "connection", None):
            savepoint = "sp_" + uuid.uuid4().hex
            active.execute(f"SAVEPOINT {savepoint}")
            try:
                yield active
            except BaseException:
                active.execute(f"ROLLBACK TO {savepoint}")
                raise
            finally:
                active.execute(f"RELEASE {savepoint}")
            return
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            self._local.connection = c
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            finally:
                del self._local.connection

    def q(self, sql: str, args: tuple | list = ()) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute(sql, args).fetchall()

    def one(self, sql: str, args: tuple | list = ()) -> sqlite3.Row | None:
        r = self.q(sql, args)
        return r[0] if r else None

    # ---- projects / runs ----
    def add_project(self, root: Path, name: str | None = None) -> str:
        root = root.resolve()
        row = self.one("SELECT id FROM projects WHERE root=?", (str(root),))
        if row:
            return row["id"]
        pid = new_id("p_")
        with self.tx() as c:
            c.execute("INSERT INTO projects VALUES(?,?,?,?,?)", (pid, name or root.name, str(root), 5, time.time()))
        return pid

    def create_run(self, project_id: str, prompt: str, mode: str, profile: str) -> str:
        rid = new_id("r_")
        with self.tx() as c:
            c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?)", (rid, project_id, prompt, mode, profile, "ACTIVE", time.time()))
        self.emit("run.created", rid, None, {"mode": mode, "profile": profile})
        return rid

    def add_tasks(self, run_id: str, project_id: str, specs: list[dict[str, Any]]) -> dict[str, str]:
        """Insert validated task specs and dependency edges atomically. Returns key -> task id."""
        ids = {s["id"]: new_id("t_") for s in specs}
        now = time.time()
        with self.tx() as c:
            existing = c.execute("SELECT key,id,seq FROM tasks WHERE run_id=?", (run_id,)).fetchall()
            known = {r["key"]: r["id"] for r in existing} | ids
            first = max((r["seq"] for r in existing), default=-1) + 1
            for i, s in enumerate(specs, first):
                state = TaskState.BLOCKED if s["dependencies"] else TaskState.READY
                c.execute("INSERT INTO tasks(id,key,run_id,project_id,seq,spec,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                          (ids[s["id"]], s["id"], run_id, project_id, i, json.dumps(s), state.value, now, now))
                c.execute("INSERT INTO transitions(task_id,from_state,to_state,reason,ts) VALUES(?,?,?,?,?)",
                          (ids[s["id"]], "CREATED", state.value, "plan accepted", now))
            for s in specs:
                for d in s["dependencies"]:
                    c.execute("INSERT INTO task_deps VALUES(?,?)", (ids[s["id"]], known[d]))
        return ids

    # ---- state machine ----
    def transition(self, task_id: str, to: TaskState, reason: str = "", **fields: Any) -> None:
        with self.tx() as c:
            row = c.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            cur = TaskState(row["state"])
            if to not in TRANSITIONS[cur]:
                raise InvalidTransition(f"{cur.value} -> {to.value} not allowed for {task_id}")
            sets = ["state=?", "updated_at=?"]
            args: list[Any] = [to.value, time.time()]
            for k, v in fields.items():
                sets.append(f"{k}=?")
                args.append(v)
            c.execute(f"UPDATE tasks SET {','.join(sets)} WHERE id=?", (*args, task_id))
            c.execute("INSERT INTO transitions(task_id,from_state,to_state,reason,ts) VALUES(?,?,?,?,?)",
                      (task_id, cur.value, to.value, reason, time.time()))
            run = c.execute("SELECT run_id FROM tasks WHERE id=?", (task_id,)).fetchone()["run_id"]
            c.execute("INSERT INTO events(run_id,task_id,kind,payload,ts) VALUES(?,?,?,?,?)",
                      (run, task_id, "task.state", json.dumps({"from": cur.value, "to": to.value, "reason": reason}), time.time()))
            tkey = c.execute("SELECT key FROM tasks WHERE id=?", (task_id,)).fetchone()["key"]
        if to in (TaskState.FAILED, TaskState.INTERRUPTED):
            from hybriddev.notifications.engine import record
            if to == TaskState.FAILED:
                record(self, "task_failed", f"Task failed: {tkey}", reason, key=f"task_failed:{task_id}")
            else:
                record(self, "recovery", f"Task interrupted: {tkey}", reason, key=f"interrupted:{task_id}")

    def set_fields(self, task_id: str, **fields: Any) -> None:
        sets = ",".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE tasks SET {sets}, updated_at=? WHERE id=?", (*fields.values(), time.time(), task_id))

    def task(self, task_id: str) -> sqlite3.Row:
        r = self.one("SELECT * FROM tasks WHERE id=? OR (key=? AND 0)", (task_id, task_id))
        if not r:
            raise KeyError(task_id)
        return r

    def deps(self, task_id: str) -> list[str]:
        return [r["depends_on"] for r in self.q("SELECT depends_on FROM task_deps WHERE task_id=?", (task_id,))]

    # ---- events / audit ----
    def emit(self, kind: str, run_id: str | None, task_id: str | None, payload: dict[str, Any] | None = None) -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO events(run_id,task_id,kind,payload,ts) VALUES(?,?,?,?,?)",
                            (run_id, task_id, kind, json.dumps(payload or {}), time.time()))
            return int(cur.lastrowid or 0)

    def events_after(self, seq: int, run_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM events WHERE seq>?", [seq]
        if run_id:
            sql += " AND run_id=?"
            args.append(run_id)
        rows = self.q(sql + " ORDER BY seq LIMIT ?", (*args, limit))
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def audit(self, actor: str, action: str, detail: str = "") -> None:
        with self.tx() as c:
            c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (time.time(), actor, action, detail))

    # ---- approvals ----
    def create_approval(self, run_id: str, task_id: str | None, action: str, risk: str, description: str,
                        *, merge_binding: tuple[str, str, str] | None = None) -> str:
        from hybriddev.notifications.engine import record

        aid = new_id("a_")
        with self.tx() as c:
            c.execute("INSERT INTO approvals(id,run_id,task_id,action,risk,description,created_at) VALUES(?,?,?,?,?,?,?)",
                      (aid, run_id, task_id, action, risk, description, time.time()))
            if merge_binding is not None:
                c.execute("UPDATE approvals SET source_branch=?,target_branch=?,checkpoint=? WHERE id=?",
                          (*merge_binding, aid))
            self.emit("approval.required", run_id, task_id, {"approval": aid, "action": action, "risk": risk})
            record(self, "approval_required", f"Approval required: {action}", description or "", key=f"approval:{aid}")
        return aid

    def decide_approval(self, approval_id: str, approve: bool, actor: str = "user") -> None:
        status = "APPROVED" if approve else "REJECTED"
        with self.tx() as c:
            r = c.execute("SELECT status,run_id,task_id FROM approvals WHERE id=?", (approval_id,)).fetchone()
            if not r:
                raise KeyError(approval_id)
            if r["status"] == status:
                return
            if r["status"] != "PENDING":
                raise ValueError(f"approval already {r['status']}")
            c.execute("UPDATE approvals SET status=?, decided_by=?, decided_at=? WHERE id=?",
                      (status, actor, time.time(), approval_id))
            self.audit(actor, "approval.approve" if approve else "approval.reject", approval_id)
            self.emit("approval.decided", r["run_id"], r["task_id"], {"approval": approval_id, "status": status})

    # ---- meta ----
    def meta_set(self, key: str, value: str) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def meta_get(self, key: str) -> str | None:
        r = self.one("SELECT value FROM meta WHERE key=?", (key,))
        return r["value"] if r else None
