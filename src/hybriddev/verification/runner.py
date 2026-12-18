"""Deterministic verification. Argument arrays only. A missing tool is a FAILURE, never a pass."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from hybriddev.core.proc import run_capture
from hybriddev.security.policy import redact
from hybriddev.verification.isolation import isolated_command


@dataclass
class VerifyResult:
    command: list[str]
    status: str  # passed | failed | unavailable | timeout
    exit_code: int
    duration: float
    output: str


async def run_verification(cmds: list[list[str]], cwd: Path, timeout: float, isolation: str = "host") -> list[VerifyResult]:
    from hybriddev.plugins.loader import VERIFIERS
    results = []
    for argv in cmds:
        t0 = time.time()
        command = argv
        if isolation == "bubblewrap":
            try:
                command = isolated_command(argv, cwd)
            except (OSError, ValueError) as exc:
                results.append(VerifyResult(argv, "unavailable", 127, 0.0, str(exc)))
                continue
        elif isolation != "host":
            raise ValueError(f"unknown verifier isolation {isolation!r}")
        if argv[0].startswith("plugin:"):  # verification tool supplied by a trusted plugin
            fn = VERIFIERS.get(argv[0][7:])
            if fn is None:
                results.append(VerifyResult(argv, "unavailable", 127, 0.0, f"no verifier plugin named {argv[0][7:]!r} is loaded"))
                continue
            try:
                ok, msg = fn(cwd)
            except Exception as e:
                ok, msg = False, f"verifier raised {e!r}"
            results.append(VerifyResult(argv, "passed" if ok else "failed", 0 if ok else 1, time.time() - t0, redact(msg)[-4000:]))
            continue
        rc, out, err = await run_capture(command, cwd=cwd, timeout=timeout)
        status = "passed" if rc == 0 else "unavailable" if rc == 127 else "timeout" if rc == -1 else "failed"
        results.append(VerifyResult(argv, status, rc, time.time() - t0, redact((out + err)[-4000:])))
    return results


async def establish_baseline(store, task_id: str, commands: list[list[str]], ws, timeout: float, isolation: str = "host") -> None:
    """Run approved checks against the recorded Git base in a disposable detached worktree."""
    import json
    import tempfile

    from hybriddev.workspace.manager import git

    if not commands or ws.mode != "worktree" or not ws.base_commit:
        return
    existing = {r["command"] for r in store.q("SELECT command FROM verification_baselines WHERE task_id=? AND revision=?",
                                             (task_id, ws.base_commit))}
    needed = [cmd for cmd in commands if json.dumps(cmd) not in existing]
    if not needed:
        return
    with tempfile.TemporaryDirectory(prefix="hybrid-baseline-") as parent:
        checkout = Path(parent) / "base"
        rc, _, err = await git(ws.path, "worktree", "add", "--detach", str(checkout), ws.base_commit)
        if rc:
            raise RuntimeError(f"baseline checkout failed: {redact(err)[-400:]}")
        try:
            results = await run_verification(needed, checkout, timeout, isolation)
            with store.tx() as c:
                for result in results:
                    c.execute("INSERT OR REPLACE INTO verification_baselines VALUES(?,?,?,?,?,?,?,?)",
                              (task_id, ws.base_commit, json.dumps(result.command), result.status, result.exit_code,
                               result.duration, result.output, time.time()))
        finally:
            # This checkout is generated exclusively for baseline verification.
            await git(ws.path, "worktree", "remove", "--force", str(checkout))
