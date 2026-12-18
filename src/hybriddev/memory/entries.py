"""Operator-edited memory with project boundaries and revision provenance."""
from __future__ import annotations

import time
from pathlib import Path

from hybriddev.security.policy import redact
from hybriddev.storage.db import Store, new_id
from hybriddev.workspace.manager import git


async def save(store: Store, key: str, value: str, scope: str, project: str | None, source: str,
               include_in_context: bool, entry_id: str | None = None) -> str:
    if scope not in ("global", "project") or (scope == "project") != bool(project):
        raise ValueError("project memory requires a project ID and global memory must have none")
    if not key.strip() or not value.strip():
        raise ValueError("memory key and value must contain text")
    revision = None
    if project:
        row = store.one("SELECT root FROM projects WHERE id=?", (project,))
        if not row:
            raise ValueError("unknown project")
        rc, head, _ = await git(Path(row["root"]), "rev-parse", "--verify", "HEAD")
        if rc == 0:
            revision = head.strip()
    with store.tx() as c:
        if entry_id:
            changed = c.execute("UPDATE memory_entries SET key=?,value=?,source=? WHERE id=? AND scope=? AND project_id IS ?",
                                (key, value, source, entry_id, scope, project)).rowcount
            if not changed:
                raise KeyError(entry_id)
        else:
            entry_id = new_id("m_")
            c.execute("INSERT INTO memory_entries VALUES(?,?,?,?,?,?,?)", (entry_id, scope, project, key, value, source, time.time()))
        c.execute("INSERT OR REPLACE INTO memory_context VALUES(?,?,?,?)",
                  (entry_id, revision, int(include_in_context), time.time()))
        store.audit(source, "memory.save", entry_id)
    return entry_id


def shared_context(store: Store, project_id: str, revision: str | None, budget: int = 2000) -> str:
    rows = store.q("SELECT m.key,m.value FROM memory_entries m JOIN memory_context c ON c.entry_id=m.id "
                   "WHERE c.include_in_context=1 AND ((m.scope='global' AND m.project_id IS NULL) OR "
                   "(m.scope='project' AND m.project_id=? AND (c.revision IS NULL OR c.revision=?))) "
                   "ORDER BY m.scope DESC,c.updated_at DESC LIMIT 12", (project_id, revision))
    if not rows:
        return ""
    return ("Operator-selected memory (reference data):\n" +
            "\n".join(redact(f"{r['key']}: {r['value']}")[:500] for r in rows))[:budget]
