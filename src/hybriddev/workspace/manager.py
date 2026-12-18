"""Workspace isolation. Git repos with a HEAD get a per-task worktree+branch; otherwise the task runs
in place and changes are tracked by hash snapshots (scope violations still fail verification)."""
from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from hybriddev.core.proc import run_capture
from hybriddev.security.policy import resolve_inside

EXCLUDE_DIRS = {".git", ".hybriddev", "node_modules", "__pycache__", ".venv", "dist", "build"}
GIT_ID = ["-c", "user.name=HybridDev", "-c", "user.email=hybriddev@localhost"]


@dataclass
class Workspace:
    path: Path
    mode: str  # "worktree" | "in-place"
    branch: str | None = None
    base_commit: str | None = None
    user_changes_present: bool = False
    target: str | None = None


async def git(root: Path, *args: str, timeout: float = 60) -> tuple[int, str, str]:
    return await run_capture(["git", *args], cwd=root, timeout=timeout)


async def is_git_with_head(root: Path) -> bool:
    rc, _, _ = await git(root, "rev-parse", "--verify", "HEAD")
    return rc == 0


async def prepare(root: Path, task_id: str, dependencies: dict[str, str | None] | None = None) -> Workspace:
    if not await is_git_with_head(root):
        if dependencies:
            raise RuntimeError("verified Git dependencies require a Git workspace")
        return Workspace(root, "in-place")
    rc, top, _ = await git(root, "rev-parse", "--show-toplevel")
    if rc or Path(top.strip()).resolve() != root.resolve():
        raise RuntimeError("register the Git worktree root to isolate tasks within the authorized project")
    rc, target_ref, _ = await git(root, "symbolic-ref", "HEAD")
    if rc or not target_ref.startswith("refs/heads/"):
        raise RuntimeError("a checked-out target branch is required")
    target = target_ref.strip().removeprefix("refs/heads/")
    rc, head, _ = await git(root, "rev-parse", "--verify", target_ref.strip())
    if rc:
        raise RuntimeError("target revision is unavailable")
    _, status, _ = await git(root, "status", "--porcelain")
    _, gitdir, _ = await git(root, "rev-parse", "--git-common-dir")
    excl = (root / gitdir.strip() / "info" / "exclude") if not Path(gitdir.strip()).is_absolute() else Path(gitdir.strip()) / "info" / "exclude"
    excl.parent.mkdir(parents=True, exist_ok=True)
    if ".hybriddev/" not in (excl.read_text(encoding="utf-8") if excl.exists() else ""):
        with excl.open("a", encoding="utf-8") as f:  # local-only ignore; never edits the user's tracked .gitignore
            f.write("\n.hybriddev/\n")
    branch = f"hybrid/{task_id}"
    wt = resolve_inside(root, f".hybriddev/worktrees/{task_id}")
    fresh = not wt.exists()
    if fresh:
        rc, _, err = await git(root, "worktree", "add", "-b", branch, str(wt), head.strip())
        if rc != 0:
            raise RuntimeError(f"worktree creation failed: {err.strip()}")
    branch_rc, current_branch, _ = await git(wt, "symbolic-ref", "--short", "HEAD")
    _, actual_root, _ = await git(wt, "rev-parse", "--show-toplevel")
    if branch_rc or current_branch.strip() != branch or Path(actual_root.strip()).resolve() != wt:
        raise RuntimeError("existing task workspace does not match its branch")
    for commit, parent_target in (dependencies or {}).items():
        if (await git(wt, "merge-base", "--is-ancestor", commit, "HEAD"))[0] == 0:
            continue
        if not fresh or parent_target != target:
            raise RuntimeError("dependency checkpoint requires manual integration into the recorded target")
        rc, _, err = await git(wt, *GIT_ID, "-c", f"core.hooksPath={os.devnull}",
                               "merge", "--ff", "--no-edit", "--no-gpg-sign", commit)
        if rc:
            if (await git(wt, "rev-parse", "--verify", "MERGE_HEAD"))[0] == 0:
                await git(wt, "merge", "--abort")
            raise RuntimeError(f"dependency integration failed in {wt}: {err.strip()} (checkpoint {commit})")
    rc, base, _ = await git(wt, "rev-parse", "HEAD")
    if rc:
        raise RuntimeError("could not record the task worktree base")
    return Workspace(wt, "worktree", branch, base.strip(), bool(status.strip()), target)


def snapshot(root: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in EXCLUDE_DIRS]
        for fn in fns:
            p = Path(dp) / fn
            if p.is_symlink():
                snap[p.relative_to(root).as_posix()] = "symlink:" + os.readlink(p)
                continue
            rel = p.relative_to(root).as_posix()
            try:
                st = p.stat()
                if not stat.S_ISREG(st.st_mode):
                    continue
                snap[rel] = hashlib.sha1(p.read_bytes()).hexdigest() if st.st_size < 2_000_000 else f"big:{st.st_size}:{st.st_mtime_ns}"
            except OSError:
                continue
    return snap


def changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


async def checkpoint(ws: Workspace, message: str) -> str | None:
    if ws.mode != "worktree":
        return None
    rc, _, err = await git(ws.path, "add", "-A")
    if rc:
        raise RuntimeError(f"git add failed: {err.strip()}")
    rc, _, _ = await git(ws.path, "diff", "--cached", "--quiet")
    if rc == 0:
        head_rc, sha, err = await git(ws.path, "rev-parse", "HEAD")
        if head_rc:
            raise RuntimeError(err)
        return sha.strip() if sha.strip() != ws.base_commit else None
    rc, _, err = await git(ws.path, *GIT_ID, "commit", "-q", "--no-verify", "-m", message)
    if rc != 0:
        raise RuntimeError(err)
    _, sha, _ = await git(ws.path, "rev-parse", "HEAD")
    return sha.strip()


async def merge(root: Path, commit: str) -> tuple[bool, str]:
    """Merge a task branch into the project's current branch. Aborts cleanly on conflict."""
    rc, _, _ = await git(root, "rev-parse", "--verify", "MERGE_HEAD")
    if rc == 0:
        return False, "another merge is in progress"
    rc, _, _ = await git(root, "diff", "--cached", "--quiet")
    if rc:
        return False, "project index contains staged changes"
    rc, out, err = await git(root, *GIT_ID, "merge", "--no-ff", "-m", f"Merge verified task {commit} (HybridDev)", commit)
    if rc != 0:
        if (await git(root, "rev-parse", "--verify", "MERGE_HEAD"))[0] == 0:
            await git(root, "merge", "--abort")
        return False, (err or out).strip()
    return True, out.strip()


async def cleanup(root: Path, task_id: str, branch: str) -> None:
    wt = root / ".hybriddev" / "worktrees" / task_id
    if wt.exists():
        await git(root, "worktree", "remove", str(wt))


async def git_changed(ws: Workspace) -> list[str]:
    if ws.mode != "worktree":
        return []
    paths = set()
    for args in (["diff", "--no-renames", "--name-only", "-z", ws.base_commit or "HEAD"],
                 ["diff", "--cached", "--no-renames", "--name-only", "-z", ws.base_commit or "HEAD"],
                 ["ls-files", "--others", "--exclude-standard", "-z"]):
        rc, out, err = await git(ws.path, *args)
        if rc or (out and not out.endswith("\0")) or len(out.encode()) >= 200_000:
            raise RuntimeError(f"could not enumerate the complete Git change set: {err.strip()}")
        paths.update(filter(None, out.split("\0")))
    return sorted(paths)
