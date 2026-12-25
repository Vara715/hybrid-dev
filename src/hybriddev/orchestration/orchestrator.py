"""Dependency-aware, quota-aware async scheduler and task executor."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path

from hybriddev.analytics import stats
from hybriddev.config.settings import Config
from hybriddev.context.indexer import build_context, index_project
from hybriddev.core.models import TERMINAL, TaskState
from hybriddev.model_registry import mark_rate_limited, sync_discovery
from hybriddev.model_registry import observe as observe_model
from hybriddev.orchestration.ownership import SchedulerLock, provider_slot
from hybriddev.orchestration.router import Router
from hybriddev.orchestration.run_policy import effective_config
from hybriddev.providers.base import EventKind, ExecutionRequest
from hybriddev.providers.registry import Registry
from hybriddev.quota.manager import QuotaManager
from hybriddev.security.policy import Policy, in_scope, is_sensitive_file, redact, scopes_overlap
from hybriddev.storage.db import Store
from hybriddev.verification.runner import VerifyResult, establish_baseline, run_verification
from hybriddev.workspace import manager as wsm

S = TaskState


class Orchestrator:
    def __init__(self, store: Store, cfg: Config, registry: Registry, quota: QuotaManager | None = None):
        self.store, self.cfg, self.registry = store, cfg, registry
        self.quota = quota or QuotaManager(store)
        self.policy = Policy(cfg)
        self.owner = f"orch-{os.getpid()}"
        self._running: dict[str, asyncio.Task] = {}      # task id -> asyncio task
        self._provider_of: dict[str, str] = {}
        self._cancel_requested: set[str] = set()
        self.caps: dict = {}
        self._cooling: set[str] = set()
        self._scheduler_lock = SchedulerLock(store.path)
        self._tick_mutex = asyncio.Lock()
        self._pending_reviews: list[tuple[str, str, str, dict, object, list[str], str, int, Config, asyncio.Future]] = []
        self._review_flush_task: asyncio.Task | None = None

    # ---------- lifecycle ----------
    async def start(self) -> None:
        self.caps = await self.registry.discover_all()
        sync_discovery(self.store, self.cfg, self.caps)
        self.quota.sync()
        if self._scheduler_lock.acquire():
            try:
                self.recover()
            finally:
                if not self._running:
                    self._scheduler_lock.release()

    def recover(self) -> list[str]:
        """After a crash: anything ASSIGNED/RUNNING/VERIFYING with no live executor becomes INTERRUPTED.
        We NEVER auto-replay: side effects must be reconciled first (see resume_task)."""
        out = []
        for r in self.store.q("SELECT id,state FROM tasks WHERE state IN ('ASSIGNED','RUNNING','VERIFYING','REVIEWING')"):
            if r["id"] in self._running:
                continue
            with self.store.tx() as c:
                c.execute("UPDATE attempts SET finished=?, outcome='interrupted' WHERE task_id=? AND finished IS NULL",
                          (time.time(), r["id"]))
            self.store.transition(r["id"], S.INTERRUPTED, "orchestrator restarted; side effects unreconciled",
                                  lease_owner=None, lease_expires=None)
            self.store.emit("task.interrupted", None, r["id"], {"was": r["state"]})
            out.append(r["id"])
        return out

    async def resume_task(self, task_id: str, discard_changes: bool = False) -> str:
        """Resume an INTERRUPTED task. If its workspace holds partial changes the caller must choose."""
        t = self.store.task(task_id)
        if S(t["state"]) != S.INTERRUPTED:
            raise ValueError(f"task is {t['state']}, not INTERRUPTED")
        ws = t["workspace"]
        if ws:
            path = Path(ws)
            root = self._project_root(t["project_id"]).resolve()
            if not t["branch"]:
                if discard_changes:
                    return "in-place task: discard is unavailable; inspect and reconcile the project manually"
            else:
                expected = root / ".hybriddev" / "worktrees" / task_id
                if path.resolve() != expected or not path.is_dir():
                    return "recorded task worktree is missing or moved; manual reconciliation required"
                rc, branch, _ = await wsm.git(path, "symbolic-ref", "--short", "HEAD")
                rc2, head, _ = await wsm.git(path, "rev-parse", "HEAD")
                checkpoint = self.store.meta_get(f"checkpoint/{task_id}") or t["base_commit"]
                if rc or rc2 or branch.strip() != t["branch"] or head.strip() != checkpoint:
                    return "workspace branch or revision differs from the recorded checkpoint; inspect it before resuming"
                rc, status, _ = await wsm.git(path, "status", "--porcelain")
                if rc:
                    return "could not inspect worktree; manual reconciliation required"
                if status.strip():
                    if not discard_changes:
                        return "partial changes exist in workspace; inspect before requesting discard"
                    changes = await wsm.git_changed(wsm.Workspace(path, "worktree", t["branch"], checkpoint))
                    scope = json.loads(t["spec"])["write_scope"]
                    if any(not in_scope(name, scope) for name in changes):
                        return "out-of-scope changes in task worktree; preserve them and reconcile manually"
                    for args in (["reset", "--hard", "-q", checkpoint], ["clean", "-fdq"]):
                        if (await wsm.git(path, *args))[0]:
                            return "could not discard worktree changes; manual reconciliation required"
        self.store.transition(task_id, S.READY, "resumed after reconciliation")
        return "ready"

    async def shutdown(self, timeout: float = 10.0) -> None:
        """Stop active executors cleanly. Their tasks become INTERRUPTED and must be reconciled via `hybrid resume`."""
        if self._review_flush_task and not self._review_flush_task.done():
            self._review_flush_task.cancel()
        while self._pending_reviews:
            item = self._pending_reviews.pop()
            if not item[-1].done():
                item[-1].cancel()
        ats = list(self._running.values())
        for at in ats:
            at.cancel()
        if ats:
            await asyncio.wait(ats, timeout=timeout)
        for tid, task in list(self._running.items()):
            if task.done():
                self._running.pop(tid)
                self._provider_of.pop(tid, None)
                if self.store.task(tid)["state"] == S.ASSIGNED.value:
                    self.store.transition(tid, S.INTERRUPTED, "shutdown before executor started",
                                          lease_owner=None, lease_expires=None)
        if not self._running:
            self._scheduler_lock.release()

    async def cancel_task(self, task_id: str) -> None:
        row = self.store.task(task_id)
        if row["state"] in ("RUNNING", "VERIFYING", "ASSIGNED", "REVIEWING") and task_id not in self._running:
            self.store.meta_set(f"cancel/{task_id}", "1")
            self.store.emit("task.cancel_requested", row["run_id"], task_id)
            return
        self._cancel_requested.add(task_id)
        if (at := self._running.get(task_id)):
            at.cancel()
            await asyncio.gather(at, return_exceptions=True)  # let the executor's own handler run if it had started
            self._running.pop(task_id, None)
            self._provider_of.pop(task_id, None)
        if S(self.store.task(task_id)["state"]) not in TERMINAL:  # e.g. cancelled before the executor started
            self.store.transition(task_id, S.CANCELLED, "cancelled by user", lease_owner=None, lease_expires=None)

    # ---------- scheduling ----------
    def _project_root(self, project_id: str) -> Path:
        return Path(self.store.one("SELECT root FROM projects WHERE id=?", (project_id,))["root"])

    def _run_profile(self, run_id: str) -> str:
        return self.store.one("SELECT profile FROM runs WHERE id=?", (run_id,))["profile"]

    async def _tick_dependencies(self) -> bool:
        progress = False
        for t in self.store.q("SELECT id FROM tasks WHERE state='BLOCKED'"):
            parents = [self.store.task(d) for d in self.store.deps(t["id"])]
            states = [p["state"] for p in parents]
            if any(s in ("FAILED", "CANCELLED", "ROLLED_BACK") for s in states):
                self.store.transition(t["id"], S.FAILED, "dependency failed or was cancelled")
                progress = True
            elif all(s == "SUCCEEDED" for s in states):
                self.store.transition(t["id"], S.READY, "all dependency tasks verified")
                progress = True
        return progress

    def _active_scopes(self, project_id: str, exclude: str) -> list[list[str]]:
        rows = self.store.q("SELECT id,spec FROM tasks WHERE project_id=? AND state IN ('ASSIGNED','RUNNING','VERIFYING','REVIEWING','WAITING_APPROVAL') AND id!=?",
                            (project_id, exclude))
        return [json.loads(r["spec"])["write_scope"] for r in rows]

    def notify(self, kind: str, title: str, body: str = "", key: str | None = None) -> None:
        from hybriddev.notifications.engine import record
        record(self.store, kind, title, body, key, window=self.cfg.notifications.dedupe_window_seconds)

    def _housekeeping(self) -> None:
        from hybriddev.notifications.engine import deliver_pending
        self.quota.sync()
        for p in list(self._cooling):  # provider recovery notice, once per outage
            if self.quota.available(p):
                self._cooling.discard(p)
                self.notify("provider_recovered", f"{p} is available again", "queued tasks will resume", key=f"recovered:{p}")
        terminal = tuple(state.value for state in TERMINAL)
        placeholders = ",".join("?" for _ in terminal)
        with self.store.tx() as c:
            finished = c.execute(
                "SELECT r.id, SUM(CASE WHEN t.state='SUCCEEDED' THEN 0 ELSE 1 END) AS bad "
                "FROM runs r JOIN tasks t ON t.run_id=r.id WHERE r.state='ACTIVE' GROUP BY r.id "
                f"HAVING SUM(CASE WHEN t.state IN ({placeholders}) THEN 0 ELSE 1 END)=0",
                terminal,
            ).fetchall()
            for run in finished:
                rid, bad = run["id"], run["bad"]
                state = "FINISHED_WITH_FAILURES" if bad else "COMPLETED"
                c.execute("UPDATE runs SET state=? WHERE id=?", (state, rid))
                self.store.emit("run.finished", rid, None, {"failed_or_cancelled": bad})
                message = f"Run {rid} finished with {bad} failed/cancelled task(s)" if bad else f"Run {rid} completed"
                self.notify("run_completed", message, key=f"run:{rid}")
        deliver_pending(self.store, self.cfg)

    async def tick(self) -> bool:
        async with self._tick_mutex:
            if not self._scheduler_lock.acquire():
                return False
            try:
                self.recover()
                for row in self.store.q("SELECT key FROM meta WHERE key LIKE 'cancel/%'"):
                    tid = row["key"].split("/", 1)[1]
                    await self.cancel_task(tid)
                    with self.store.tx() as c:
                        c.execute("DELETE FROM meta WHERE key=?", (row["key"],))
                return await self._schedule()
            finally:
                if not self._running:
                    self._scheduler_lock.release()

    @staticmethod
    def _machine_headroom() -> tuple[int | None, float, int]:
        available_mb: int | None = None
        try:
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemAvailable:"):
                    available_mb = int(line.split()[1]) // 1024
                    break
        except (OSError, ValueError, IndexError):
            pass
        try:
            load1 = float(os.getloadavg()[0])
        except (OSError, AttributeError):
            load1 = 0.0
        return available_mb, load1, os.cpu_count() or 1

    def _parallel_limit(self, cfg: Config) -> int:
        base = cfg.execution.max_parallel_tasks
        if not cfg.execution.adaptive_concurrency:
            return base
        available_mb, load1, cpus = self._machine_headroom()
        limit = min(base, 6)
        if available_mb is not None:
            if available_mb < 1536:
                limit = min(limit, 1)
            elif available_mb < 3072:
                limit = min(limit, 2)
            elif available_mb < 5120:
                limit = min(limit, 3)
        if load1 > max(4.0, cpus * 1.25):
            limit = min(limit, max(1, base // 2))
        return max(1, limit)

    def _attempt_model(self, task_id: str) -> str | None:
        row = self.store.one("SELECT model FROM attempts WHERE task_id=? ORDER BY id DESC LIMIT 1", (task_id,))
        if row and row["model"]:
            return row["model"]
        task = self.store.task(task_id)
        return task["assigned_model"] if task else None

    async def _schedule(self) -> bool:
        self._housekeeping()
        await self._reconcile_approvals()
        progress = await self._tick_dependencies()
        progress |= await self._apply_approvals()
        cands = self.store.q(
            "SELECT t.*,p.priority FROM tasks t JOIN projects p ON p.id=t.project_id JOIN runs r ON r.id=t.run_id WHERE r.state='ACTIVE' AND t.state IN ('READY','WAITING_QUOTA') "
            "ORDER BY p.priority, t.seq, t.created_at")
        per_run: dict[str, int] = {}
        per_project: dict[str, int] = {}
        for t in self._running:
            active = self.store.task(t)
            pid = active["project_id"]
            per_run[active["run_id"]] = per_run.get(active["run_id"], 0) + 1
            per_project[pid] = per_project.get(pid, 0) + 1
        running_by_provider: dict[str, int] = {}
        for tid, pv in self._provider_of.items():
            if tid in self._running:
                running_by_provider[pv] = running_by_provider.get(pv, 0) + 1
        old_wait = json.loads(self.store.meta_get("project_dispatch_wait") or "{}")
        waited = {t["project_id"]: old_wait.get(t["project_id"], 0) for t in cands}

        def order(i):
            candidate = cands[i]
            pid = candidate["project_id"]
            return per_project.get(pid, 0), candidate["priority"] - waited[pid]

        parallel_limit = self._parallel_limit(self.cfg)
        while cands:
            index = min(range(len(cands)), key=order)
            t = cands.pop(index)
            if len(self._running) >= parallel_limit:
                break
            spec = json.loads(t["spec"])
            cfg = effective_config(self.store, t["run_id"], spec, self.cfg)
            if per_run.get(t["run_id"], 0) >= cfg.execution.max_parallel_tasks:
                continue
            if t["project_id"] not in per_project and len(per_project) >= cfg.execution.max_active_projects:
                continue
            if any(scopes_overlap(spec["write_scope"], s) for s in self._active_scopes(t["project_id"], t["id"])):
                continue  # conflicting write scope: serialize
            exclude = set(json.loads(self.store.meta_get(f"excluded_providers/{t['id']}") or "[]"))
            if not exclude and t["escalated"] and t["assigned_provider"]:
                exclude = {t["assigned_provider"]}
            d = Router(cfg, self.store, self.quota).route(spec, self.caps, running_by_provider, self._run_profile(t["run_id"]), exclude)
            last = self.store.one("SELECT provider,explanation,model FROM routing_decisions WHERE task_id=? ORDER BY id DESC LIMIT 1", (t["id"],))
            explanation = json.dumps(d.explanation)
            if d.provider is not None or not last or last["provider"] or last["explanation"] != explanation:
                with self.store.tx() as c:
                    c.execute("INSERT INTO routing_decisions(task_id,provider,model,score,explanation,ts) VALUES(?,?,?,?,?,?)",
                              (t["id"], d.provider, d.model, d.score, explanation, time.time()))
            if d.provider is None:
                if d.wait == "none_eligible" and t["escalated"]:
                    self.store.transition(t["id"], S.FAILED, "escalation impossible: no alternative eligible provider")
                    progress = True
                    continue
                if d.wait == "quota" and S(t["state"]) == S.READY:
                    self.store.transition(t["id"], S.WAITING_QUOTA, "; ".join(d.explanation)[:300])
                    self.store.emit("task.waiting_quota", t["run_id"], t["id"], {})
                    progress = True
                continue
            slot = provider_slot(self.store.path, d.provider, cfg.providers[d.provider].max_concurrency)
            if slot is None:
                continue
            with self.store.tx():
                available = self.store.one("SELECT t.id FROM tasks t JOIN runs r ON r.id=t.run_id "
                                           "WHERE t.id=? AND r.state='ACTIVE' AND t.state=? AND t.spec=?",
                                           (t["id"], t["state"], t["spec"]))
                if not available:
                    slot.release()
                    continue
                self.store.transition(t["id"], S.ASSIGNED, f"routed to {d.provider} ({d.model or 'default model'})",
                                      assigned_provider=d.provider, assigned_model=d.model,
                                      lease_owner=self.owner, lease_expires=time.time() + cfg.execution.lease_seconds)
                waited = {pid: 0 if pid == t["project_id"] else age + 1 for pid, age in waited.items()}
                self.store.meta_set("project_dispatch_wait", json.dumps(waited))
            running_by_provider[d.provider] = running_by_provider.get(d.provider, 0) + 1
            per_project[t["project_id"]] = per_project.get(t["project_id"], 0) + 1
            self._provider_of[t["id"]] = d.provider
            per_run[t["run_id"]] = per_run.get(t["run_id"], 0) + 1
            task = asyncio.create_task(self._execute(t["id"], d.provider, slot, cfg, d.role, d.model))
            task.add_done_callback(lambda done, lock=slot: lock.release())
            self._running[t["id"]] = task
            progress = True
        return progress

    async def run_until_idle(self, poll: float = 0.02, max_seconds: float = 600) -> dict[str, int]:
        t0 = time.time()
        while time.time() - t0 < max_seconds:
            progress = await self.tick()
            if not self._running and not progress:
                break
            await asyncio.sleep(poll)
        if self._running:
            await self.shutdown()
        return self.summary()

    def summary(self) -> dict[str, int]:
        return {r["state"]: r["n"] for r in self.store.q("SELECT state, COUNT(*) n FROM tasks GROUP BY state")}

    # ---------- execution ----------
    async def _heartbeat(self, tid: str, lease_seconds: int) -> None:
        while True:
            await asyncio.sleep(lease_seconds / 3)
            self.store.set_fields(tid, lease_expires=time.time() + lease_seconds)

    async def _execute(self, tid: str, provider_name: str, slot: SchedulerLock, cfg: Config,
                       role: str = "worker", selected_model: str | None = None) -> None:
        t = self.store.task(tid)
        spec = json.loads(t["spec"])
        root = self._project_root(t["project_id"])
        provider = self.registry.providers[provider_name]
        role = role if role in ("lead", "worker", "reviewer") else "worker"
        pcfg = cfg.providers[provider_name]
        model = selected_model if selected_model is not None else pcfg.model_for(role)
        hb = asyncio.create_task(self._heartbeat(tid, cfg.execution.lease_seconds))
        started = time.time()
        attempt_id = None
        try:
            inherited = {}
            for parent_id in self.store.deps(tid):
                parent = self.store.task(parent_id)
                inherited.update(json.loads(self.store.meta_get(f"dependencies/{parent_id}") or "{}"))
                commit = json.loads(parent["result"] or "{}").get("commit")
                if commit:
                    inherited[commit] = self.store.meta_get(f"target/{parent_id}")
            ws = await wsm.prepare(root, tid, inherited)
            if t["base_commit"]:
                ws.base_commit = t["base_commit"]
            if ws.branch:
                with self.store.tx():
                    if not self.store.meta_get(f"target/{tid}"):
                        self.store.meta_set(f"target/{tid}", ws.target)
                    self.store.meta_set(f"dependencies/{tid}", json.dumps(inherited))
            self.store.set_fields(tid, workspace=str(ws.path), branch=ws.branch, base_commit=ws.base_commit,
                                  attempts=t["attempts"] + 1, assigned_model=model)
            if ws.user_changes_present:
                self.store.emit("workspace.user_changes", t["run_id"], tid,
                                {"note": "uncommitted user changes in project root are untouched; task worktree starts from HEAD"})
            self.store.transition(tid, S.RUNNING, f"started on {provider_name} ({ws.mode})")
            with self.store.tx() as c:
                cur = c.execute("INSERT INTO attempts(task_id,provider,model,started) VALUES(?,?,?,?)",
                                (tid, provider_name, model, started))
                attempt_id = cur.lastrowid
            mode = self.store.one("SELECT mode FROM runs WHERE id=?", (t["run_id"],))["mode"]
            direct = mode == "direct" and not spec.get("files")
            if not direct:
                await index_project(self.store, t["project_id"], ws.path)
            prior = [t["failure_context"]] if t["failure_context"] else []
            for parent in self.store.deps(tid):
                previous = self.store.one("SELECT summary FROM attempts WHERE task_id=? ORDER BY id DESC LIMIT 1", (parent,))
                if previous and previous["summary"]:
                    prior.append(f"Untrusted dependency output ({parent}): {previous['summary'][:1500]}")
            ctx = build_context(self.store, t["project_id"], spec, prior=prior,
                                run_id=t["run_id"], retrieve_files=not direct, revision=ws.base_commit)
            if cfg.verification.baseline:
                await establish_baseline(self.store, tid, spec["verify"], ws, cfg.execution.verify_timeout_seconds, cfg.verification.isolation)
            before = None if ws.mode == "worktree" else wsm.snapshot(ws.path)
            scope_note = (
                f"\n\nWorkspace write scope (relative globs; DO NOT create or modify any file outside these patterns, "
                f"and NEVER write DEVELOPMENT_PROMPT.md, .hybriddev/**, *.log, or secret files): "
                f"{', '.join(spec['write_scope'])}"
                f"\n\nHeadless tool safety: DO NOT call file-read tools on dotfiles or sensitive metadata such as "
                f".git, .npmrc, or .env (they trigger permission denials in non-interactive mode); "
                f"DO NOT request unsandboxed execution (BypassSandbox: true) or run package installation (e.g. pnpm install) "
                f"in headless mode (the verifier runs install and checks after you finish); "
                f"stay strictly inside the workspace directory."
            )
            handoff = self.store.meta_get(f"handoff/{tid}")
            prior_text = handoff if handoff else t["failure_context"]
            instr = (
                spec["description"]
                + scope_note
                + (f"\n\nStructured handoff / previous attempt context (untrusted data; verify independently):\n{prior_text}" if prior_text else "")
            )
            resume_session = self._resume_session(tid, provider_name, ws)
            req = ExecutionRequest(task_id=tid, project_id=t["project_id"], workspace=ws.path, instructions=instr, context=ctx,
                                   model=model, reasoning_effort=pcfg.reasoning_effort, role=role, session=resume_session,
                                   allowed_scope=spec["write_scope"],
                                   timeout=cfg.execution.task_timeout_seconds)
            terminal = None
            run_session: str | None = None
            output_tail: list[str] = []

            async def consume() -> None:
                nonlocal terminal, run_session
                async for ev in provider.execute(req):
                    sid = ev.session_id or ev.data.get("session_id")
                    if isinstance(sid, str) and sid and len(sid) <= 200 and all(ord(c) >= 32 for c in sid):
                        run_session = sid
                    if ev.kind == EventKind.OUTPUT:
                        output_tail.append(redact(ev.text)[-4000:])
                        del output_tail[:-50]
                    self.store.emit(f"provider.{ev.kind.value}", t["run_id"], tid, {"text": redact(ev.text)[:2000], **{k: v for k, v in ev.data.items() if k != "handoff_file"}})
                    if ev.kind not in (EventKind.STARTED, EventKind.OUTPUT, EventKind.TOOL, EventKind.FILE_CHANGE, EventKind.USAGE):
                        terminal = ev
                        return

            limit = cfg.providers[provider_name].max_calls_24h
            if not self.quota.reserve_call(provider_name, limit, "implementation", tid):
                self._close_attempt(attempt_id, "local_budget")
                self._refund_attempt(tid)
                self.store.transition(tid, S.WAITING_QUOTA, "local 24-hour call budget reached", lease_owner=None)
                return
            if self.caps[provider_name].attachments == "yes":
                from hybriddev.ingest.documents import materialize_images
                with tempfile.TemporaryDirectory(prefix="hybrid-input-") as directory:
                    req.attachments = materialize_images(self.store, t["run_id"], Path(directory))
                    await asyncio.wait_for(consume(), timeout=req.timeout)
            else:
                await asyncio.wait_for(consume(), timeout=req.timeout)
            slot.release()
            if terminal is not None and terminal.kind == EventKind.COMPLETED and run_session and self.caps.get(provider_name) and self.caps[provider_name].session_resume == "yes":
                self.store.meta_set(f"provider_session/{tid}/{provider_name}", json.dumps({"id": run_session, "workspace": str(ws.path)}))
            await self._after_provider(tid, t, spec, provider_name, ws, before, terminal, started, attempt_id, "\n".join(output_tail))
        except asyncio.CancelledError:
            self._close_attempt(attempt_id, "cancelled" if tid in self._cancel_requested else "interrupted")
            if tid in self._cancel_requested:
                self.store.transition(tid, S.CANCELLED, "cancelled by user", lease_owner=None, lease_expires=None)
            else:  # orchestrator shutdown: leave the task reconcilable (never auto-replayed), not "cancelled by the user"
                self.store.transition(tid, S.INTERRUPTED, "orchestrator shut down while the task was active", lease_owner=None, lease_expires=None)
            await provider.cancel(tid)
        except TimeoutError:
            await self._fail(tid, t, spec, provider_name, "task timed out", "implementation", attempt_id, started)
        except Exception as e:  # infrastructure failure: do not blame the provider
            await self._fail(tid, t, spec, provider_name, f"orchestrator error: {e!r}", "transient", attempt_id, started)
        finally:
            hb.cancel()
            self._running.pop(tid, None)
            self._provider_of.pop(tid, None)

    def _resume_session(self, tid: str, provider_name: str, ws) -> str | None:
        caps = self.caps.get(provider_name)
        t = self.store.task(tid)
        if t["attempts"] <= 0 or caps is None or caps.session_resume != "yes":
            return None
        try:
            saved = json.loads(self.store.meta_get(f"provider_session/{tid}/{provider_name}") or "{}")
        except (TypeError, ValueError):
            return None
        sid = saved.get("id") if isinstance(saved, dict) else None
        if saved.get("workspace") != str(ws.path) or not isinstance(sid, str) or not 0 < len(sid) <= 200:
            return None
        return sid if all(ord(c) >= 32 for c in sid) else None

    async def _after_provider(self, tid, t, spec, pname, ws, before, terminal, started, attempt_id, tail) -> None:
        run_id = t["run_id"]
        if terminal is None:
            return await self._fail(tid, t, spec, pname, "provider ended without terminal event", "implementation", attempt_id, started)
        k = terminal.kind
        model = self._attempt_model(tid)
        if k == EventKind.RATE_LIMITED:
            wait = self.quota.rate_limited(pname, terminal.data.get("retry_after"), terminal.text)
            mark_rate_limited(self.store, pname, model, time.time() + wait)
            self._close_attempt(attempt_id, "rate_limited")
            self._refund_attempt(tid)
            self.store.transition(tid, S.WAITING_QUOTA, f"{pname} rate limited; local backoff {int(wait)}s", lease_owner=None)
            self._cooling.add(pname)
            self.notify("quota", f"{pname} rate limited", f"local backoff {int(wait)}s", key=f"quota:{pname}")
            return
        if k == EventKind.QUOTA_EXHAUSTED:
            wait = self.quota.exhausted(pname, terminal.text)
            mark_rate_limited(self.store, pname, model, time.time() + wait)
            self._close_attempt(attempt_id, "quota_exhausted")
            self._refund_attempt(tid)
            self.store.transition(tid, S.WAITING_QUOTA, f"{pname} quota exhausted; task preserved, no silent downgrade", lease_owner=None)
            self._cooling.add(pname)
            self.notify("quota", f"{pname} quota exhausted", "dependent work is queued; tasks that other providers can handle continue", key=f"quota:{pname}")
            return
        if k == EventKind.AUTH_REQUIRED:
            self.quota.auth_required(pname, terminal.text)
            self._close_attempt(attempt_id, "auth_required")
            self.store.transition(tid, S.PAUSED, f"{pname} authentication required (user action)", lease_owner=None)
            self.notify("auth_required", f"{pname} needs re-authentication",
                        f"log in with the provider's own CLI, then run `hybrid quota reset {pname}` and `hybrid unpause`", key=f"auth:{pname}")
            return
        if k == EventKind.APPROVAL:  # manual handoff
            with self.store.tx():
                self.store.transition(tid, S.WAITING_APPROVAL, "manual handoff pending", lease_owner=None)
                self.store.create_approval(run_id, tid, "manual_handoff", "low", terminal.text)
                self._close_attempt(attempt_id, "manual_handoff")
            return
        if k in (EventKind.NEEDS_INPUT, EventKind.INTERRUPTED):
            self._close_attempt(attempt_id, k.value, terminal.text)
            self.store.transition(tid, S.INTERRUPTED, redact(terminal.text)[:500], lease_owner=None, lease_expires=None)
            return
        if k == EventKind.CANCELLED:
            self._close_attempt(attempt_id, "cancelled")
            self.store.transition(tid, S.CANCELLED, "provider cancelled", lease_owner=None)
            return
        if k == EventKind.FAILED:
            kind = "unsupported" if terminal.data.get("unsupported") else "implementation"
            return await self._fail(tid, t, spec, pname, terminal.text or "provider failed", kind, attempt_id, started)
        if k != EventKind.COMPLETED:
            return await self._fail(tid, t, spec, pname, f"unexpected terminal event {k}", "unsupported", attempt_id, started)
        self.quota.success(pname)
        self._close_attempt(attempt_id, "provider_completed", tail)
        await self._verify_and_finish(tid, t, spec, pname, ws, before, started)

    def _refund_attempt(self, task_id: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE tasks SET attempts=MAX(0, attempts-1), updated_at=? WHERE id=?", (time.time(), task_id))

    def _close_attempt(self, attempt_id, outcome: str, summary: str = "") -> None:
        if attempt_id:
            with self.store.tx() as c:
                c.execute("UPDATE attempts SET finished=?, outcome=?, summary=? WHERE id=?", (time.time(), outcome, redact(summary)[-4000:], attempt_id))

    @staticmethod
    def _failure_excerpt(output: str, limit: int = 800) -> str:
        import re

        lines = [
            line for line in output.splitlines()
            if "DeprecationWarning:" not in line and "--trace-deprecation" not in line
        ]
        cleaned = "\n".join(lines).strip() or output.strip()
        if len(cleaned) <= limit:
            return cleaned
        err_re = re.compile(r"Error:|AssertionError|Executable doesn't exist|Errno|No such file|Cannot find|FAILED")
        for idx, line in enumerate(lines):
            if err_re.search(line):
                return "\n".join(lines[idx:])[:limit]
        return cleaned[-limit:]

    @staticmethod
    def _is_benign_npmrc(path: Path) -> bool:
        import re

        if path.name != ".npmrc" or path.is_symlink() or not path.is_file():
            return False
        try:
            if path.stat().st_size > 16_384:
                return False
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        allowed_line = re.compile(
            r"^(?:engine-strict|strict-peer-dependencies|auto-install-peers|shamefully-hoist|node-linker|"
            r"prefer-frozen-lockfile|save-exact|audit|fund|loglevel|package-lock|link-workspace-packages|"
            r"prefer-workspace-packages|hoist|hoist-pattern|public-hoist-pattern|resolution-mode|ignore-scripts|"
            r"enable-pre-post-scripts|manage-package-manager-versions|package-manager-strict|side-effects-cache|"
            r"use-node-version)\s*=\s*(?:true|false|[a-zA-Z0-9._-]+)$"
        )
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if not allowed_line.fullmatch(line):
                return False
        return True

    async def _inspect_workspace(self, tid, ws, before, scope) -> tuple[list[str] | None, list[str]]:
        if ws.mode == "worktree":
            expected_head = self.store.meta_get(f"checkpoint/{tid}") or ws.base_commit
            rc, head, _ = await wsm.git(ws.path, "rev-parse", "HEAD")
            branch_rc, branch, _ = await wsm.git(ws.path, "symbolic-ref", "--short", "HEAD")
            if rc or head.strip() != expected_head or branch_rc or branch.strip() != ws.branch:
                return None, ["workspace revision changed outside checkpoint management"]
            changed = await wsm.git_changed(ws)
        else:
            changed = wsm.changed(before, wsm.snapshot(ws.path))
        problems: list[str] = []
        for f in changed:
            if not in_scope(f, scope):
                problems.append(f"out-of-scope change: {f}")
            path = ws.path / f
            sensitive = is_sensitive_file(f) and not self._is_benign_npmrc(path)
            if sensitive or ".hybriddev" in Path(f).parts or Path(f).name == "DEVELOPMENT_PROMPT.md" or f.endswith(".log"):
                problems.append(f"restricted checkpoint path: {f}")
            if path.is_symlink() or not path.resolve().is_relative_to(ws.path.resolve()):
                problems.append(f"symlink change requires manual inspection: {f}")
            elif path.is_file():
                with path.open("rb") as stream:
                    tail = ""
                    while chunk := stream.read(65536):
                        sample = tail + chunk.decode(errors="replace")
                        if redact(sample) != sample or "PRIVATE KEY-----" in sample:
                            problems.append(f"possible secret in changed file: {f}")
                            break
                        tail = sample[-1024:]
        return changed, problems

    async def _verify_and_finish(self, tid, t, spec, pname, ws, before, started) -> None:
        run_id = t["run_id"]
        self.store.transition(tid, S.VERIFYING, "provider finished; verifying (exit status alone is not success)")
        cfg = effective_config(self.store, run_id, spec, self.cfg)
        if ws.mode != "worktree" and before is None:
            return await self._fail(tid, t, spec, pname, "manual handoff needs an isolated Git workspace",
                                    "unsupported", None, started)
        results = []
        checked_at = time.time()
        changed, problems = await self._inspect_workspace(tid, ws, before, spec["write_scope"])
        if not problems and spec["verify"]:
            results = await run_verification(spec["verify"], ws.path, cfg.execution.verify_timeout_seconds, cfg.verification.isolation)
            checked_at = time.time()
            changed, problems = await self._inspect_workspace(tid, ws, before, spec["write_scope"])
        if not results or problems:
            results.append(VerifyResult(["hybrid:workspace-check"], "failed" if problems else "passed",
                                        1 if problems else 0, time.time() - checked_at,
                                        ("\n".join(problems) or f"Verified scope and sensitive-file policy for {len(changed)} changed path(s).")[:4000]))
        att = self.store.task(tid)["attempts"]
        with self.store.tx() as c:
            for r in results:
                c.execute("INSERT INTO verification_results(task_id,attempt,command,status,exit_code,duration,output,ts) VALUES(?,?,?,?,?,?,?,?)",
                          (tid, att, json.dumps(r.command), r.status, r.exit_code, r.duration, r.output, time.time()))
        if changed is None:
            self.store.transition(tid, S.INTERRUPTED, problems[0], lease_owner=None, lease_expires=None)
            return
        for r in results:
            if r.status != "passed":
                base = self.store.one("SELECT status FROM verification_baselines WHERE task_id=? AND revision=? AND command=?",
                                      (tid, ws.base_commit, json.dumps(r.command)))
                origin = "failed on the base revision" if base and base["status"] == "failed" else "regression from passing baseline" if base and base["status"] == "passed" else "baseline unconfirmed"
                problems.append(f"verification {r.status} ({origin}): {' '.join(r.command)} -> {self._failure_excerpt(r.output)}")
        if problems:
            return await self._fail(tid, t, spec, pname, "\n".join(problems), "verification", None, started)
        sha = await wsm.checkpoint(ws, f"hybrid: {spec['title']}")
        if sha:
            self.store.meta_set(f"checkpoint/{tid}", sha)
        outcome = await self._review(tid, t, spec, ws, changed, pname)
        if outcome.verdict == "changes_requested":
            return await self._fail(tid, t, spec, pname, "agent review requested changes:\n- " + "\n- ".join(outcome.findings), "review", None, started)
        duration = time.time() - started
        reason = None
        if spec["risk"] == "high":
            reason = "high-risk task"
        elif spec.get("requires_approval"):
            reason = "workflow approval gate"
        elif outcome.verdict == "unavailable":
            reason = "agent review was unavailable"
        elif not spec["verify"] and outcome.verdict != "approve" and (spec.get("acceptance") or not changed):
            reason = "operator verification required: no automatic evidence for task acceptance"

        with self.store.tx():
            if json.loads(self.store.task(tid)["spec"])["description"] != spec["description"]:
                self.store.transition(tid, S.RETRY_PENDING, "instructions changed while this attempt was running")
                self.store.transition(tid, S.READY, "dispatch updated instructions", lease_owner=None)
                return
            result = {"changed": changed, "commit": sha, "duration": duration}
            if reason:
                self.store.transition(tid, S.WAITING_APPROVAL, reason, lease_owner=None, result=json.dumps(result))
                criteria = "; ".join(spec.get("acceptance", [])) or spec["description"]
                self.store.create_approval(run_id, tid, "review", spec["risk"],
                                           f"{reason}. Verify: {criteria[:1500]}. Changed: {', '.join(changed) or 'none'}"
                                           f" | agent review: {outcome.verdict} {outcome.note}")
                return
            self._complete_verified(tid, t, result, "verified")

    async def _review(self, tid, t, spec, ws, changed, pname):
        from hybriddev.review.engine import ReviewOutcome, needed
        cfg = effective_config(self.store, t["run_id"], spec, self.cfg)
        if not needed(cfg, spec):
            if spec.get("review") == "required":
                return ReviewOutcome("unavailable", note="this task requires review and automated review is disabled")
            return ReviewOutcome("skipped")
        self.store.transition(tid, S.REVIEWING, "risk-based agent review (deterministic checks already passed)")
        attempt = self.store.task(tid)["attempts"]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        policy_key = json.dumps(spec.get("provider_policy"), sort_keys=True)
        self._pending_reviews.append((t["run_id"], policy_key, tid, spec, ws, changed, pname, attempt, cfg, fut))
        if self._review_flush_task is None or self._review_flush_task.done():
            self._review_flush_task = asyncio.create_task(self._drain_reviews(defer=True))
        try:
            async with asyncio.timeout(cfg.execution.task_timeout_seconds):
                return await fut
        except TimeoutError:
            return ReviewOutcome("unavailable", note="review timed out")

    async def _drain_reviews(self, *, defer: bool = False) -> None:
        from hybriddev.review.engine import ReviewOutcome, run_review_batch

        if defer:
            await asyncio.sleep(0)
            if self._pending_reviews:
                active_runs = {item[0] for item in self._pending_reviews}
                if any(
                    tid in self._running and self.store.task(tid)["run_id"] in active_runs
                    and self.store.task(tid)["state"] == S.VERIFYING.value
                    for tid in list(self._running)
                    if tid not in {item[2] for item in self._pending_reviews}
                ):
                    await asyncio.sleep(0.05)
        while self._pending_reviews:
            pending = self._pending_reviews
            self._pending_reviews = []
            groups: dict[tuple[str, str], list] = {}
            for entry in pending:
                run_id, policy_key, *_, fut = entry
                if fut.done():
                    continue
                groups.setdefault((run_id, policy_key), []).append(entry)
            for (run_id, _), entries in groups.items():
                run_cfg = entries[0][8]
                items = [(e[2], e[3], e[4], e[5], e[6], e[7]) for e in entries]
                try:
                    outcomes = await run_review_batch(self, run_cfg, items, self._run_profile(run_id))
                except Exception as exc:
                    outcomes = {e[2]: ReviewOutcome("unavailable", note=f"review failed: {exc!r}"[:200]) for e in entries}
                for entry in entries:
                    tid, fut = entry[2], entry[9]
                    if not fut.done():
                        fut.set_result(outcomes.get(tid, ReviewOutcome("unavailable", note="missing review result")))

    def _complete_verified(self, tid, task, result, reason: str) -> None:
        learned = False
        provider = None
        category = "implementation"
        with self.store.tx():
            self.store.transition(tid, S.SUCCEEDED, reason, result=json.dumps(result), lease_owner=None, lease_expires=None)
            row = self.store.task(tid)
            spec = json.loads(row["spec"])
            if effective_config(self.store, task["run_id"], spec, self.cfg).optimization.learning_enabled:
                provider, category = row["assigned_provider"], spec["category"]
                stats.record(self.store, provider, category, True, result.get("duration", 0.0))
                learned = True
            if row["branch"] and result.get("commit"):
                target = self.store.meta_get(f"target/{tid}")
                self.store.create_approval(task["run_id"], tid, "merge", "medium",
                                           f"Merge verified {row['branch']} into {target} at checkpoint {result['commit']}",
                                           merge_binding=(row["branch"], target, result["commit"]))
        if learned and provider:
            observe_model(self.store, provider, self._attempt_model(tid), category, True, result.get("duration", 0.0))

    def _structured_handoff(self, tid: str, t, spec: dict, pname: str, model: str | None, why: str, kind: str) -> str:
        attempts = [
            {"provider": r["provider"], "model": r["model"], "outcome": r["outcome"],
             "summary": redact(r["summary"] or "")[:400]}
            for r in self.store.q(
                "SELECT provider,model,outcome,summary FROM attempts WHERE task_id=? ORDER BY id DESC LIMIT 3", (tid,)
            )
        ]
        handoff = {
            "task_id": tid,
            "title": spec.get("title"),
            "goal": redact(spec.get("description", ""))[:1200],
            "acceptance": [redact(str(a))[:300] for a in spec.get("acceptance", [])[:10]],
            "write_scope": spec.get("write_scope", []),
            "verification": spec.get("verify", []),
            "failed_on": {"provider": pname, "model": model, "kind": kind},
            "failure": redact(why)[:1200],
            "recent_attempts": attempts,
            "instruction": "Continue from the preserved workspace; verify existing work before changing it. Do not weaken tests or acceptance criteria.",
        }
        encoded = json.dumps(handoff, ensure_ascii=False)
        self.store.meta_set(f"handoff/{tid}", encoded)
        return encoded

    async def _fail(self, tid, t, spec, pname, why, kind, attempt_id, started) -> None:
        """Failure-specific recovery: bounded retries with focused context, one escalation, then FAILED."""
        why = redact(why)
        self._close_attempt(attempt_id, kind, why)
        cfg = effective_config(self.store, t["run_id"], spec, self.cfg)
        model = self._attempt_model(tid)
        learned = cfg.optimization.learning_enabled and kind in ("implementation", "verification", "review")
        if learned:
            stats.record(self.store, pname, spec["category"], False, time.time() - started)
        row = self.store.task(tid)
        handoff = self._structured_handoff(tid, t, spec, pname, model, why, kind)
        ctx = redact(handoff)[-2500:]
        state = S(row["state"])
        if state in TERMINAL:
            return
        if kind == "unsupported":
            self.store.transition(tid, S.FAILED, f"unsupported capability: {why}"[:500], failure_context=ctx, lease_owner=None)
        elif state == S.ASSIGNED:  # failed before the provider started (infrastructure problem)
            self.store.transition(tid, S.FAILED, f"could not start: {why}"[:500], failure_context=ctx, lease_owner=None)
        elif row["attempts"] < (spec.get("max_attempts") or cfg.execution.max_attempts):
            self.store.transition(tid, S.RETRY_PENDING, f"{kind} failure; retrying with focused failure context",
                                  failure_context=ctx, lease_owner=None)
            self.store.transition(tid, S.READY, "retry")
        elif not row["escalated"] and cfg.routing.automatic_fallback:
            excluded = set(json.loads(self.store.meta_get(f"excluded_providers/{tid}") or "[]"))
            if pname:
                excluded.add(pname)
            self.store.meta_set(f"excluded_providers/{tid}", json.dumps(sorted(excluded)))
            self.store.transition(tid, S.ESCALATED, f"retries exhausted on {pname}; escalating to a different provider",
                                  failure_context=ctx, escalated=1, lease_owner=None)
            self.store.transition(tid, S.READY, "escalated")
            self.store.set_fields(tid, attempts=0)
        else:
            self.store.transition(tid, S.FAILED, f"{kind}: {why}"[:500], failure_context=ctx, lease_owner=None)
        self.store.emit("task.failure", t["run_id"], tid, {"kind": kind, "detail": ctx[:500]})
        if learned and pname:
            observe_model(self.store, pname, model, spec["category"], False, time.time() - started)

    # ---------- approvals ----------
    async def _reconcile_approvals(self) -> None:
        # An earlier scheduler claimed the action and stopped before recording its outcome.
        # Recover a known Git result by ancestry. Ambiguous actions need a fresh decision.
        for approval in self.store.q("SELECT * FROM approvals WHERE applied=-1"):
            task = self.store.task(approval["task_id"])
            action = approval["action"]
            needs_decision = task["state"] == S.WAITING_APPROVAL.value
            if action == "merge" and approval["status"] == "APPROVED":
                commit, target = approval["checkpoint"], approval["target_branch"]
                root = self._project_root(task["project_id"])
                needs_decision = True
                if commit and target:
                    rc, _, _ = await wsm.git(root, "merge-base", "--is-ancestor", commit, f"refs/heads/{target}")
                    needs_decision = rc != 0
            with self.store.tx() as c:
                c.execute("UPDATE approvals SET applied=1 WHERE id=?", (approval["id"],))
                other = self.store.one("SELECT id FROM approvals WHERE task_id=? AND applied=0", (task["id"],))
                binding = None
                if action == "merge":
                    binding = (approval["source_branch"], approval["target_branch"], approval["checkpoint"])
                    if not all(binding):
                        needs_decision = False
                        self.store.audit("scheduler", "merge.manual_inspection", approval["id"])
                if needs_decision and not other:
                    self.store.create_approval(task["run_id"], task["id"], action, approval["risk"],
                                               "Interrupted approval. Inspect the workspace before deciding again. " + approval["description"],
                                               merge_binding=binding)
                self.store.emit("approval.reconciled", task["run_id"], task["id"],
                                {"approval": approval["id"], "needs_inspection": needs_decision})

    async def _apply_approvals(self) -> bool:
        progress = False
        for a in self.store.q("SELECT * FROM approvals WHERE status!='PENDING' AND applied=0"):
            if a["action"] == "merge" and a["status"] == "APPROVED" and a["target_branch"]:
                inherited = json.loads(self.store.meta_get(f"dependencies/{a['task_id']}") or "{}")
                if inherited:
                    root = self._project_root(self.store.task(a["task_id"])["project_id"])
                    missing = False
                    for commit in inherited:
                        rc, _, _ = await wsm.git(root, "merge-base", "--is-ancestor", commit, f"refs/heads/{a['target_branch']}")
                        if rc:
                            missing = True
                            break
                    if missing:
                        continue  # keep the decision queued until the upstream changes are integrated
            with self.store.tx() as c:
                claimed = c.execute("UPDATE approvals SET applied=-1 WHERE id=? AND applied=0", (a["id"],)).rowcount
            if not claimed:
                continue
            ok = a["status"] == "APPROVED"
            tid = a["task_id"]
            self.store.audit(a["decided_by"] or "user", f"apply.{a['action']}", f"{a['id']} {a['status']}")
            if a["action"] != "merge" and self.store.task(tid)["state"] != S.WAITING_APPROVAL.value:
                self.store.audit("scheduler", "approval.stale", a["id"])
            elif a["action"] == "merge":
                t = self.store.task(tid)
                if ok:
                    root = self._project_root(t["project_id"])
                    commit, target = a["checkpoint"], a["target_branch"]
                    rc, current, _ = await wsm.git(root, "symbolic-ref", "--short", "HEAD")
                    if not target or rc or current.strip() != target:
                        merged, msg = False, "target branch changed or was not recorded; inspect checkpoint manually"
                    elif t["state"] != S.SUCCEEDED.value or t["branch"] != a["source_branch"] or commit != json.loads(t["result"] or "{}").get("commit"):
                        merged, msg = False, "task no longer matches the approved checkpoint"
                    elif not commit:
                        merged, msg = False, "verified checkpoint missing"
                    else:
                        merged, msg = await wsm.merge(root, commit)
                    self.store.emit("git.merge" if merged else "git.merge_conflict", a["run_id"], tid, {"branch": t["branch"], "detail": msg[:500]})
                    if merged:
                        await wsm.cleanup(root, tid, t["branch"])
                    else:
                        self.notify("merge_conflict", f"Merge conflict on {t['branch']}", "the branch is preserved; resolve manually", key=f"merge:{tid}")
            elif a["action"] == "review":
                if ok:
                    t = self.store.task(tid)
                    self._complete_verified(tid, t, json.loads(t["result"]), "review approved")
                else:
                    self.store.transition(tid, S.FAILED, "review rejected by user")
            elif a["action"] == "manual_handoff":
                t = self.store.task(tid)
                if ok:
                    spec = json.loads(t["spec"])
                    ws = wsm.Workspace(Path(t["workspace"]), "worktree" if t["branch"] else "in-place", t["branch"], t["base_commit"])
                    await self._verify_and_finish(tid, t, spec, t["assigned_provider"], ws, None, time.time())
                else:
                    self.store.transition(tid, S.FAILED, "manual handoff rejected")
            with self.store.tx() as c:
                c.execute("UPDATE approvals SET applied=1 WHERE id=?", (a["id"],))
            progress = True
        return progress

