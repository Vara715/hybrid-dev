"""Shared application service used by CLI, API and tests (single place that creates runs)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hybriddev.ingest.documents import Document

from hybriddev.config.settings import Config, data_dir
from hybriddev.core.models import Plan, PlanTask
from hybriddev.core.plan import classify, direct_plan, validate_tasks
from hybriddev.storage.db import Store


def open_store() -> Store:
    return Store(data_dir() / "hybriddev.db")


def submit_plan(store: Store, cfg: Config, root: Path, prompt: str, plan: Plan, profile: str | None = None,
                documents: tuple[Document, ...] = (), *, approved_workflow: str | None = None,
                workflow_review_id: str | None = None,
                approved_sensitive: frozenset[str] = frozenset(), reviewed_plan_actor: str | None = None) -> str:
    from hybriddev.ingest.documents import attach
    from hybriddev.orchestration.router import WEIGHTS
    from hybriddev.orchestration.run_policy import save_settings

    validate_tasks(plan.tasks)
    sensitive = {document.sha256 for document in documents if document.sensitive}
    if not sensitive.issubset(approved_sensitive):
        raise ValueError("approval is required for each sensitive attachment")
    selected = profile or cfg.optimization.profile
    if selected not in WEIGHTS:
        raise ValueError(f"unknown routing profile {selected!r}")
    # The scheduler can see a run only after its DAG and input documents are complete.
    providers = {name: value.model_dump() for name, value in cfg.providers.items() if value.enabled}
    with store.tx():
        pid = store.add_project(root)
        rid = store.create_run(pid, prompt, plan.mode, selected)
        save_settings(store, rid, cfg)
        specs = [dict(t.model_dump(), provider_policy=providers) for t in plan.tasks]
        if cfg.verification.default_profile:
            required = cfg.verification.profiles[cfg.verification.default_profile]
            for spec in specs:
                spec["verify"].extend(argv for argv in required if argv not in spec["verify"])
        store.add_tasks(rid, pid, specs)
        for document in documents:
            document_id = attach(store, pid, rid, document)
            if document.sensitive:
                store.audit("user", "document.sharing.approved", json.dumps({
                    "run": rid, "document": document_id, "sha256": document.sha256,
                    "eligible_providers": sorted(providers),
                }))
        commands = [argv for task in plan.tasks for argv in task.verify]
        if approved_workflow or (commands and reviewed_plan_actor):
            import hashlib

            from hybriddev.security.policy import redact

            encoded = json.dumps(commands, ensure_ascii=False)
            detail = {"run": rid, "commands": redact(encoded), "sha256": hashlib.sha256(encoded.encode()).hexdigest()}
            if approved_workflow:
                detail["workflow"] = approved_workflow
                if workflow_review_id is not None:
                    detail["review_id"] = workflow_review_id
                store.audit(reviewed_plan_actor or "user", "workflow.verification.approved", json.dumps(detail))
            else:
                store.audit(reviewed_plan_actor, "plan.verification.approved", json.dumps(detail))
        store.audit("user", "run.submit", rid)
    # Persist a reusable copy of the submitted plan outside the write transaction.
    plans_dir = data_dir() / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / f"{rid}.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    return rid


def append_tasks(store: Store, run_id: str, additions: list[PlanTask], cfg: Config) -> dict[str, str]:
    """Append to the DAG without changing an already-dispatched task or its prerequisites."""
    import json

    from hybriddev.core.plan import PlanError

    if not additions:
        raise PlanError("provide at least one new task")
    with store.tx() as c:
        run = store.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not run:
            raise KeyError(run_id)
        specs = [json.loads(row["spec"]) for row in store.q("SELECT spec FROM tasks WHERE run_id=? ORDER BY seq", (run_id,))]
        existing = [PlanTask.model_validate({k: v for k, v in spec.items() if k in PlanTask.model_fields})
                    for spec in specs]
        validate_tasks(existing + additions)
        policy = specs[0].get("provider_policy") if specs else None
        saved = store.meta_get(f"settings/{run_id}")
        verification = Config.model_validate_json(saved).verification if saved else cfg.verification
        required = verification.profiles.get(verification.default_profile, [])
        if not cfg.verification.allows_remote_commands(required):
            raise PlanError("the run's verification profile contains commands no longer authorized on this host")
        new_specs = [task.model_dump() for task in additions]
        for spec in new_specs:
            if policy is not None:
                spec["provider_policy"] = policy
            spec["verify"].extend(cmd for cmd in required if cmd not in spec["verify"])
        keys = store.add_tasks(run_id, run["project_id"], new_specs)
        c.execute("UPDATE runs SET state='ACTIVE' WHERE id=? AND state!='PAUSED'", (run_id,))
        store.audit("user", "run.extend", f"{run_id} {list(keys)}")
        store.emit("run.extended", run_id, None, {"tasks": keys})
        return keys


def plan_for_prompt(prompt: str, mode: str | None = None) -> Plan:
    """Lightweight path: direct requests become one task with no model-based planning call."""
    m = mode or classify(prompt)
    if m == "direct":
        return direct_plan(prompt)
    # planned/project modes need a lead-agent plan (see `hybrid run --plan-file`); fall back to a single task
    # clearly labelled as such so nothing is silently pretended.
    plan = direct_plan(prompt, complexity="high" if m == "project" else "medium")
    return plan.model_copy(update={"mode": m})


# ---- operator controls shared by CLI, TUI and API (all act on the one authoritative store) ----
def set_project_priority(store: Store, project_id: str, priority: int) -> None:
    if type(priority) is not int or not 0 <= priority <= 10:
        raise ValueError("project priority must be an integer from 0 through 10")
    with store.tx() as c:
        row = store.one("SELECT priority FROM projects WHERE id=?", (project_id,))
        if not row:
            raise KeyError(project_id)
        if row["priority"] != priority:
            c.execute("UPDATE projects SET priority=? WHERE id=?", (priority, project_id))
            store.audit("user", "project.priority", f"{project_id} {row['priority']} -> {priority}")
            store.emit("project.priority", None, None, {"project_id": project_id, "priority": priority})


def set_run_paused(store: Store, run_id: str, paused: bool) -> str:
    state = "PAUSED" if paused else "ACTIVE"
    with store.tx() as c:
        run = store.one("SELECT state FROM runs WHERE id=?", (run_id,))
        if not run:
            raise KeyError(run_id)
        if run["state"] not in ("ACTIVE", "PAUSED"):
            raise ValueError(f"run is {run['state']}")
        if run["state"] != state:
            c.execute("UPDATE runs SET state=? WHERE id=?", (state, run_id))
            store.audit("user", "run.pause" if paused else "run.unpause", run_id)
            store.emit("run.state", run_id, None, {"state": state})
    return state


def pause_task(store: Store, task_id: str) -> str:
    """Pause a task that has not started. Running tasks can only be cancelled (no provider supports live pause)."""
    from hybriddev.core.models import TaskState as S
    st = S(store.task(task_id)["state"])
    if st in (S.READY, S.QUEUED, S.WAITING_QUOTA):
        store.transition(task_id, S.PAUSED, "paused by user")
        store.audit("user", "task.pause", task_id)
        return "paused"
    return f"cannot pause a task in state {st.value}; only not-yet-started tasks can be paused"


def unpause_task(store: Store, task_id: str) -> str:
    from hybriddev.core.models import TaskState as S
    if S(store.task(task_id)["state"]) != S.PAUSED:
        return "task is not paused"
    store.transition(task_id, S.READY, "resumed by user")
    store.audit("user", "task.unpause", task_id)
    return "ready"


def retry_task(store: Store, task_id: str, actor: str = "user") -> dict[str, object]:
    """Reset a FAILED task to READY and un-cascade dependents that failed solely due to it."""
    from hybriddev.core.models import TaskState as S

    with store.tx() as c:
        row = store.task(task_id)
        if S(row["state"]) != S.FAILED:
            raise ValueError(f"task is {row['state']}, not FAILED")
        store.transition(
            task_id,
            S.READY,
            "manual retry requested",
            attempts=0,
            escalated=0,
            failure_context=None,
            lease_owner=None,
            lease_expires=None,
        )
        c.execute("DELETE FROM meta WHERE key=?", (f"excluded_providers/{task_id}",))
        # BFS over downstream tasks in the same run that failed only because of a failed dependency.
        queue = [task_id]
        seen = {task_id}
        requeued: list[str] = []
        while queue:
            cur = queue.pop(0)
            children = c.execute("SELECT task_id FROM task_deps WHERE depends_on=?", (cur,)).fetchall()
            for child in children:
                cid = child["task_id"]
                if cid in seen:
                    continue
                seen.add(cid)
                crow = store.task(cid)
                if crow["state"] != S.FAILED.value:
                    continue
                last = c.execute(
                    "SELECT reason FROM transitions WHERE task_id=? ORDER BY id DESC LIMIT 1",
                    (cid,),
                ).fetchone()
                if last and last["reason"] == "dependency failed or was cancelled":
                    store.transition(cid, S.BLOCKED, "parent task retried")
                    requeued.append(cid)
                    queue.append(cid)
        c.execute("UPDATE runs SET state='ACTIVE' WHERE id=? AND state='FINISHED_WITH_FAILURES'", (row["run_id"],))
        store.audit(actor, "task.retry", json.dumps({"task": task_id, "requeued_dependents": requeued}))
        store.emit("task.retried", row["run_id"], task_id, {"requeued_dependents": requeued})
    return {"task_id": task_id, "run_id": row["run_id"], "state": "READY", "requeued_dependents": requeued}


def reassign_task(store: Store, task_id: str, provider: str | None) -> str:
    """Pin (or unpin with None) the provider of a task that has not started. Takes effect at next routing."""
    import json

    from hybriddev.core.models import TaskState as S
    row = store.task(task_id)
    if S(row["state"]) not in (S.READY, S.WAITING_QUOTA, S.PAUSED, S.BLOCKED):
        return f"cannot reassign a task in state {row['state']}"
    spec = json.loads(row["spec"])
    spec["preferred_provider"] = provider
    store.set_fields(task_id, spec=json.dumps(spec))
    store.audit("user", "task.reassign", f"{task_id} -> {provider}")
    store.emit("task.reassigned", row["run_id"], task_id, {"provider": provider})
    return f"pinned to {provider}" if provider else "unpinned"


def add_instruction(store: Store, task_id: str, text: str) -> str:
    """Attach a user instruction to a task. Honest semantics: running providers cannot receive messages,
    so for started tasks it is queued for the next attempt; for not-started tasks it applies at dispatch."""
    import json

    from hybriddev.core.models import ACTIVE
    from hybriddev.core.models import TaskState as S
    with store.tx() as c:
        row = store.task(task_id)
        st = S(row["state"])
        if st in {S.SUCCEEDED, S.FAILED, S.CANCELLED, S.ROLLED_BACK}:
            return f"task is {st.value}; instruction not applied"
        spec = json.loads(row["spec"])
        spec["description"] += f"\n\nAdditional user instruction: {text}"
        store.set_fields(task_id, spec=json.dumps(spec))
        store.audit("user", "task.instruction", task_id)
        store.emit("instruction.queued", row["run_id"], task_id, {"text": text[:500], "state": st.value})
        if st == S.WAITING_APPROVAL:
            c.execute("UPDATE approvals SET status='SUPERSEDED',applied=1 WHERE task_id=? AND applied=0", (task_id,))
            store.transition(task_id, S.READY, "updated instructions require fresh verification", result=None)
    if st in ACTIVE:
        return "queued: the running provider cannot receive messages; it applies to the next attempt/retry"
    return "applied: will be included when the task is dispatched"
