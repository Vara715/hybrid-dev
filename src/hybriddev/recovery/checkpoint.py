"""Restore a completed task's verified revision in a new detached worktree."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from hybriddev.storage.db import Store
from hybriddev.workspace.manager import git


async def restore_checkpoint(store: Store, task_id: str) -> dict[str, str]:
    task = store.one(
        "SELECT t.*, p.root FROM tasks t JOIN projects p ON t.project_id=p.id WHERE t.id=?",
        (task_id,),
    )
    if task is None:
        raise ValueError("unknown task")
    if task["state"] != "SUCCEEDED" or not task["branch"]:
        raise ValueError("recovery requires a successful Git-backed task")
    result = json.loads(task["result"] or "{}")
    commit = result.get("commit") if isinstance(result, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise ValueError("task has no recorded checkpoint commit")
    recorded = store.meta_get(f"checkpoint/{task_id}")
    if recorded and recorded != commit:
        raise ValueError("checkpoint record differs from the accepted task result")
    evidence = store.q("SELECT status FROM verification_results WHERE task_id=? AND attempt=?",
                         (task_id, task["attempts"]))
    if not evidence or any(row["status"] != "passed" for row in evidence):
        raise ValueError("no passing verification recorded for the accepted attempt")

    root = Path(task["root"])
    rc, top, _ = await git(root, "rev-parse", "--show-toplevel")
    if rc or Path(top.strip()).resolve() != root:
        raise ValueError("registered project root is unavailable or has moved")
    rc, kind, _ = await git(root, "--no-replace-objects", "cat-file", "-t", commit)
    if rc or kind.strip() != "commit":
        raise ValueError("verified commit is unavailable in the registered repository")

    from hybriddev.security.policy import PathViolation, ensure_no_symlink_inside

    parent = root / ".hybriddev" / "recovery"
    try:
        ensure_no_symlink_inside(root, parent)
    except PathViolation as exc:
        raise ValueError(f"recovery directory contains a symbolic link: {exc}") from exc
    parent.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix=f"{commit[:12]}-", dir=parent))
    info = {"task_id": task_id, "commit": commit, "workspace": str(dest)}
    store.audit("user", "checkpoint.restore_requested", json.dumps(info))
    rc, _, err = await git(root, "--no-replace-objects", "-c", f"core.hooksPath={os.devnull}",
                           "worktree", "add", "--detach", str(dest), commit)
    if rc:
        store.emit("checkpoint.restore_failed", task["run_id"], task_id, info)
        raise ValueError(f"Git could not restore the checkpoint at {dest}: {err.strip()[:400]}")
    with store.tx():
        store.audit("user", "checkpoint.restored", json.dumps(info))
        store.emit("checkpoint.restored", task["run_id"], task_id, info)
    return info
