"""Authenticated local API (REST + WebSocket with replayable event sequence ids) + background scheduler."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from hybriddev import __version__
from hybriddev.config.settings import ConfigError, data_dir, load_config
from hybriddev.core.models import Plan
from hybriddev.core.plan import PlanError, classify, parse_plan
from hybriddev.core.proc import run_capture
from hybriddev.core.service import (
    add_instruction,
    append_tasks,
    pause_task,
    plan_for_prompt,
    reassign_task,
    set_project_priority,
    set_run_paused,
    submit_plan,
    unpause_task,
)
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.providers.registry import Registry
from hybriddev.storage.db import Store


def load_token() -> str:
    path = data_dir() / "api_token"
    if not path.exists():
        # Publish a complete, owner-only token atomically across competing startups.
        fd, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as candidate:
                candidate.write(secrets.token_urlsafe(32))
            with contextlib.suppress(FileExistsError):
                os.link(temporary, path)
        finally:
            os.unlink(temporary)
    if path.is_symlink() or not path.is_file():
        raise ValueError("HybridDev API token must be a regular file")
    if os.name == "posix":
        path.chmod(0o600)
    token = path.read_text(encoding="ascii").strip()
    if not token or any(c.isspace() for c in token):
        raise ValueError("Invalid HybridDev API token file")
    return token


def _loopback_origin(origin: str) -> bool:
    match = re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?", origin, re.I | re.ASCII)
    return bool(match and (match[1] is None or 0 < int(match[1]) <= 65535))


class InstructionIn(BaseModel):
    text: str


class ReassignIn(BaseModel):
    provider: str | None = None


class WorkflowRunIn(BaseModel):
    project_root: str
    inputs: dict[str, str] = {}
    trust_commands: bool = False
    review_id: str | None = None


class WorkflowImportIn(BaseModel):
    yaml: str
    confirm_commands: bool = False


class ProjectPriority(BaseModel):
    priority: int = Field(strict=True, ge=0, le=10)


class ProjectIn(BaseModel):
    root: str
    name: str | None = None
    priority: int = Field(5, strict=True, ge=0, le=10)


class MemoryIn(BaseModel):
    key: str
    value: str
    scope: Literal["global", "project"] = "global"
    project_id: str | None = None
    include_in_context: bool = False


class ReplanIn(BaseModel):
    prompt: str
    plan: dict | None = None


class RunIn(BaseModel):
    project_root: str
    prompt: str
    plan: dict | None = None
    profile: Literal["balanced", "quality-first", "speed-first", "quota-saving", "manual"] | None = None
    attachments: list[str] = []          # paths INSIDE project_root only
    ai_plan: bool = True
    allow_sensitive: bool = False
    approved_sensitive_sha256: set[str] | None = None


class ModelToggleIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    enabled: bool


class ModelQualifyIn(BaseModel):
    provider: str
    model: str = Field(min_length=1, max_length=200)
    suite: str = Field("standard", min_length=1, max_length=64)


class ModelResetIn(BaseModel):
    provider: str
    model: str | None = None
    stats: bool = False


def create_app(store: Store | None = None, cfg=None, orchestrator: Orchestrator | None = None, run_scheduler: bool = True) -> FastAPI:
    store = store or Store(data_dir() / "hybriddev.db")
    cfg = cfg or load_config()
    orch = orchestrator or Orchestrator(store, cfg, Registry(cfg))
    token = load_token()
    qualification_jobs: dict[str, dict] = {}
    qualification_tasks: dict[str, asyncio.Task] = {}

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        if run_scheduler:
            await orch.start()
        else:
            orch.caps = await orch.registry.discover_all()
        async def loop():
            while True:
                store.meta_set("daemon_heartbeat", str(time.time()))
                try:
                    await orch.tick()
                except Exception as e:  # keep the daemon alive; record the problem
                    store.emit("daemon.error", None, None, {"error": repr(e)})
                await asyncio.sleep(0.5)
        t = asyncio.create_task(loop()) if run_scheduler else None
        try:
            yield
        finally:
            if t:
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
            await orch.shutdown()

    app = FastAPI(title="HybridDev", version=__version__, lifespan=lifespan)

    def auth(authorization: str | None = Header(default=None)) -> None:
        scheme, _, credential = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not credential.isascii() or not secrets.compare_digest(credential, token):
            raise HTTPException(401, {"error": "unauthorized"}, headers={"WWW-Authenticate": "Bearer"})

    def project_config(root):
        try:
            return load_config(root, base=cfg)
        except (ConfigError, OSError) as exc:
            raise HTTPException(422, {"error": str(exc)}) from exc

    def check_commands(plan):
        commands = [cmd for task in plan.tasks for cmd in task.verify]
        if not cfg.verification.allows_remote_commands(commands):
            raise HTTPException(403, {"error": "remote runs may execute only argv registered in global verification.profiles"})

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/api/v1/runs", dependencies=[Depends(auth)])
    def runs(limit: int = Query(50, le=200), offset: int = 0):
        return [dict(r) for r in store.q("SELECT * FROM runs ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset))]

    def prepare_run(body: RunIn):
        root = Path(body.project_root)
        if not root.is_dir():
            raise HTTPException(422, {"error": "project_root is not a directory"})
        try:
            plan = parse_plan(body.plan) if body.plan is not None else None
        except PlanError as e:
            raise HTTPException(422, {"error": str(e)})
        if plan is not None:
            check_commands(plan)
        elif not body.prompt.strip():
            raise HTTPException(422, {"error": "a nonempty prompt or explicit plan is required"})
        run_cfg = project_config(root)
        from hybriddev.ingest.documents import IngestError, ingest
        docs = []
        try:
            for a in body.attachments:  # API callers may only attach files within the project (path-traversal guard)
                docs.append(ingest(root / a, min(cfg.ingest.max_file_mb, run_cfg.ingest.max_file_mb), min(cfg.ingest.max_text_chars, run_cfg.ingest.max_text_chars), root=root))
        except IngestError as e:
            raise HTTPException(422, {"error": str(e)})
        flagged = [d for d in docs if d.sensitive]
        digests = frozenset(d.sha256 for d in flagged)
        stale = body.approved_sensitive_sha256 is not None and digests != body.approved_sensitive_sha256
        if stale or (flagged and not body.allow_sensitive):
            raise HTTPException(409, {
                "error": "Review these attachment snapshots before authorizing provider access",
                "files": [d.meta.get("name") for d in flagged],
                "sensitive_attachments": [{"name": d.meta.get("name"), "sha256": d.sha256} for d in flagged],
            })
        return root, run_cfg, plan, tuple(docs), digests

    @app.post("/api/v1/runs", dependencies=[Depends(auth)], status_code=201)
    async def create_run(body: RunIn):
        from hybriddev.orchestration.planner import PlanningUnavailable, plan_with_agent

        root, run_cfg, plan, docs, digests = await asyncio.to_thread(prepare_run, body)
        if plan is None:
            mode = classify(body.prompt)
            if mode == "direct" or not body.ai_plan:
                plan = plan_for_prompt(body.prompt, mode)
            else:
                if body.profile:
                    run_cfg.optimization.profile = body.profile
                try:
                    plan = await plan_with_agent(orch, root, body.prompt, mode, settings=run_cfg)
                except PlanningUnavailable as exc:
                    raise HTTPException(409, {"error": "planning_unavailable", "detail": str(exc),
                                              "options": ["submit a reviewed plan", "set ai_plan=false for one task"]}) from exc
                if any(task.verify for task in plan.tasks):
                    raise HTTPException(409, {"error": "verification_review_required", "plan": plan.model_dump(),
                                              "detail": "Review the proposed argv, then submit the reviewed plan in the plan field."})
        rid = await asyncio.to_thread(submit_plan, store, run_cfg, root, body.prompt, plan, body.profile, docs,
                                      approved_sensitive=digests, reviewed_plan_actor="api-user" if body.plan is not None else None)
        return {"run_id": rid}

    @app.post("/api/v1/runs/{run_id}/tasks", dependencies=[Depends(auth)], status_code=201)
    def extend_run(run_id: str, plan: Plan):
        check_commands(plan)
        try:
            return {"tasks": append_tasks(store, run_id, plan.tasks, cfg)}
        except KeyError:
            raise HTTPException(404, {"error": "unknown run"})
        except PlanError as exc:
            raise HTTPException(422, {"error": str(exc)})

    @app.post("/api/v1/runs/{run_id}/replan", dependencies=[Depends(auth)], status_code=201)
    async def replan_run(run_id: str, body: ReplanIn):
        from hybriddev.orchestration.planner import PlanningUnavailable, plan_with_agent

        run = store.one("SELECT r.*, p.root FROM runs r JOIN projects p ON p.id=r.project_id WHERE r.id=?", (run_id,))
        if not run:
            raise HTTPException(404, {"error": "unknown run"})
        if not body.prompt.strip() and body.plan is None:
            raise HTTPException(422, {"error": "a nonempty prompt or explicit plan is required"})
        root = Path(run["root"])
        existing = [
            {"key": r["key"], "state": r["state"], "title": json.loads(r["spec"]).get("title", "")}
            for r in store.q("SELECT key, state, spec FROM tasks WHERE run_id=? ORDER BY seq", (run_id,))
        ]
        existing_keys = {item["key"] for item in existing}
        if body.plan is not None:
            try:
                plan = parse_plan(body.plan, extra_deps=existing_keys)
            except PlanError as exc:
                raise HTTPException(422, {"error": str(exc)}) from exc
            check_commands(plan)
        else:
            run_cfg = project_config(root)
            try:
                plan = await plan_with_agent(orch, root, body.prompt, run["mode"], settings=run_cfg, existing_tasks=existing)
            except PlanningUnavailable as exc:
                raise HTTPException(409, {"error": "planning_unavailable", "detail": str(exc)}) from exc
            if any(task.verify for task in plan.tasks):
                raise HTTPException(409, {"error": "verification_review_required", "plan": plan.model_dump(),
                                          "detail": "Review the proposed argv, then resubmit the reviewed plan in the plan field."})
        try:
            added = append_tasks(store, run_id, plan.tasks, cfg)
        except PlanError as exc:
            raise HTTPException(422, {"error": str(exc)}) from exc
        store.audit("api-user", "run.replan", json.dumps({"run": run_id, "added": list(added)}))
        return {"run_id": run_id, "tasks": added}

    @app.post("/api/v1/runs/{run_id}/{operation}", dependencies=[Depends(auth)])
    def run_dispatch(run_id: str, operation: Literal["pause", "unpause"]):
        try:
            return {"state": set_run_paused(store, run_id, operation == "pause")}
        except KeyError:
            raise HTTPException(404, {"error": "unknown run"})
        except ValueError as exc:
            raise HTTPException(409, {"error": str(exc)}) from exc

    @app.get("/api/v1/documents", dependencies=[Depends(auth)])
    def documents(run_id: str | None = None):
        return [{k: r[k] for k in ("id", "run_id", "kind", "size", "sensitive", "source", "created_at")}
                for r in store.q("SELECT * FROM documents" + (" WHERE run_id=?" if run_id else "") + " ORDER BY created_at DESC", (run_id,) if run_id else ())]

    @app.get("/api/v1/tasks", dependencies=[Depends(auth)])
    def tasks(run_id: str | None = None, state: str | None = None, limit: int = Query(100, le=500), offset: int = 0):
        sql, args = "SELECT id,key,run_id,state,assigned_provider,assigned_model,attempts,branch,result FROM tasks WHERE 1=1", []
        if run_id:
            sql += " AND run_id=?"
            args.append(run_id)
        if state:
            sql += " AND state=?"
            args.append(state)
        return [dict(r) for r in store.q(sql + " ORDER BY run_id, seq LIMIT ? OFFSET ?", (*args, limit, offset))]

    @app.get("/api/v1/tasks/{task_id}/routing", dependencies=[Depends(auth)])
    def routing(task_id: str):
        return [{"provider": r["provider"], "model": r["model"], "score": r["score"], "explanation": json.loads(r["explanation"])}
                for r in store.q("SELECT * FROM routing_decisions WHERE task_id=? ORDER BY id", (task_id,))]

    @app.get("/api/v1/providers", dependencies=[Depends(auth)])
    def providers():
        return {k: v.model_dump() for k, v in orch.caps.items()}

    def model_catalog(provider: str | None = None, qualified: bool | None = None,
                      experimental: bool | None = None, free: bool | None = None):
        from hybriddev.model_registry.catalog import list_models, sync_discovery

        if orch.caps:
            sync_discovery(store, cfg, orch.caps)
        records = list_models(store, provider, qualified=qualified, experimental=experimental, free=free)
        names = [provider] if provider else list(cfg.providers)
        out = {}
        for name in names:
            pcfg = cfg.providers.get(name)
            if pcfg is None:
                continue
            caps = orch.caps.get(name)
            provider_records = [r for r in records if r["provider"] == name]
            out[name] = {
                "enabled": pcfg.enabled,
                "tier": pcfg.tier,
                "installed": bool(caps.installed) if caps else False,
                "execution": caps.execution if caps else "unavailable",
                "authenticated": caps.authenticated if caps else None,
                "status": caps.status if caps else "planned",
                "discovered": caps.models if caps else [r["model"] for r in provider_records],
                "configured": pcfg.preferred_model,
                "preferred_models": pcfg.preferred_models,
                "disabled_models": pcfg.disabled_models,
                "max_concurrency": pcfg.max_concurrency,
                "models": provider_records,
                "brain": "Provider is configured as the preferred lead brain" if name == cfg.routing.preferred_lead else None,
            }
        return out

    @app.get("/api/v1/models", dependencies=[Depends(auth)])
    def models(provider: str | None = None, qualified: bool | None = None,
               experimental: bool | None = None, free: bool | None = None):
        return model_catalog(provider, qualified, experimental, free)

    @app.post("/api/v1/models/discover", dependencies=[Depends(auth)])
    async def models_discover():
        from hybriddev.model_registry.catalog import sync_discovery

        caps = await orch.registry.discover_all()
        orch.caps = caps
        changed = sync_discovery(store, cfg, caps)
        store.audit("api-user", "model.discover", json.dumps({"changed": changed, "providers": sorted(caps)}))
        store.emit("models.discovered", None, None, {"providers": sorted(caps)})
        return {"changed": changed, "providers": model_catalog()}

    @app.patch("/api/v1/models/{provider}", dependencies=[Depends(auth)])
    def model_toggle(provider: str, body: ModelToggleIn):
        from hybriddev.model_registry.catalog import set_model_enabled

        if provider not in cfg.providers:
            raise HTTPException(404, {"error": "unknown provider"})
        try:
            record = set_model_enabled(store, provider, body.model, body.enabled, actor="api-user")
        except KeyError as exc:
            raise HTTPException(404, {"error": str(exc)}) from exc
        store.emit("model.updated", None, None, {"provider": provider, "model": body.model, "enabled": body.enabled})
        return record

    @app.post("/api/v1/models/reset", dependencies=[Depends(auth)])
    def model_reset(body: ModelResetIn):
        from hybriddev.model_registry.catalog import reset_model_state

        if body.provider not in cfg.providers:
            raise HTTPException(404, {"error": "unknown provider"})
        try:
            count = reset_model_state(store, body.provider, body.model, stats=body.stats, actor="api-user")
        except KeyError as exc:
            raise HTTPException(404, {"error": str(exc)}) from exc
        store.emit("model.reset", None, None, {"provider": body.provider, "model": body.model, "stats": body.stats})
        return {"updated": count, "provider": body.provider, "model": body.model, "stats": body.stats}

    async def run_qualification_job(key: str, provider: str, model: str, suite: str) -> None:
        from hybriddev.model_registry.qualification import run_qualification

        started = qualification_jobs[key]["started"]
        try:
            result = await run_qualification(store, cfg, provider, model, suite=suite)
            status = "passed" if result["passed"] else "failed"
            qualification_jobs[key] = {
                "provider": provider, "model": model, "suite": suite, "status": status,
                "started": started, "finished": time.time(), "passed": result["passed"],
                "score": result["score"], "result": result,
            }
            store.emit("model.qualification", None, None,
                       {"provider": provider, "model": model, "passed": result["passed"], "score": result["score"]})
        except Exception as exc:
            qualification_jobs[key] = {
                "provider": provider, "model": model, "suite": suite, "status": "error",
                "started": started, "finished": time.time(), "passed": False, "error": repr(exc)[:500],
            }
            store.emit("model.qualification", None, None, {"provider": provider, "model": model, "passed": False, "error": repr(exc)[:200]})

    @app.post("/api/v1/models/qualify", dependencies=[Depends(auth)], status_code=202)
    async def model_qualify(body: ModelQualifyIn, wait: bool = Query(False)):
        from hybriddev.model_registry.catalog import get_model, sync_discovery

        if body.provider not in cfg.providers:
            raise HTTPException(404, {"error": "unknown provider"})
        if orch.caps:
            sync_discovery(store, cfg, orch.caps)
        record = get_model(store, body.provider, body.model)
        if record is None:
            raise HTTPException(404, {"error": "unknown model; run model discovery first"})
        pcfg = cfg.providers[body.provider]
        strict_model = pcfg.requires_free_model or pcfg.tier == "free"
        if strict_model and not cfg.budget.additional_paid_usage:
            if not (record["free"] and record["pricing_status"] == "verified_free"):
                raise HTTPException(409, {"error": "zero-paid policy: qualification requires a verified free model"})
        key = f"{body.provider}/{body.model}"
        task = qualification_tasks.get(key)
        if task is None or task.done():
            qualification_jobs[key] = {
                "provider": body.provider, "model": body.model, "suite": body.suite,
                "status": "running", "started": time.time(),
            }
            task = asyncio.create_task(run_qualification_job(key, body.provider, body.model, body.suite))
            qualification_tasks[key] = task
        if wait:
            try:
                await asyncio.shield(task)
            except Exception as exc:
                qualification_jobs[key] = {**qualification_jobs[key], "status": "error", "error": repr(exc)[:500]}
        return qualification_jobs[key]

    @app.get("/api/v1/models/qualifications", dependencies=[Depends(auth)])
    def model_qualifications(provider: str, model: str):
        from hybriddev.model_registry.catalog import latest_qualification

        key = f"{provider}/{model}"
        return {"job": qualification_jobs.get(key), "latest": latest_qualification(store, provider, model)}

    @app.get("/api/v1/brain", dependencies=[Depends(auth)])
    def brain():
        from hybriddev.orchestration.router import active_brain

        return {"active_brain": active_brain(store, cfg, orch.caps, orch.quota),
                "routing": cfg.routing.model_dump()}

    @app.get("/api/v1/quota", dependencies=[Depends(auth)])
    def quota():
        return {"confirmed_by_provider": None, "local": orch.quota.snapshot(), "budgets": orch.quota.budgets(cfg)}

    @app.get("/api/v1/notifications", dependencies=[Depends(auth)])
    def notifications(unread: bool = False, limit: int = Query(50, le=200)):
        return [dict(r) for r in store.q("SELECT * FROM notifications" + (" WHERE read=0" if unread else "") + " ORDER BY id DESC LIMIT ?", (limit,))]

    @app.post("/api/v1/notifications/read", dependencies=[Depends(auth)])
    def notifications_read():
        with store.tx() as c:
            c.execute("UPDATE notifications SET read=1")
        return {"ok": True}

    @app.post("/api/v1/quota/{provider}/reset", dependencies=[Depends(auth)])
    def quota_reset(provider: str):
        if provider not in cfg.providers:
            raise HTTPException(404, {"error": "unknown provider"})
        orch.quota.request_reset(provider)
        return {"ok": True}

    @app.get("/api/v1/approvals", dependencies=[Depends(auth)])
    def approvals(status: str | None = None):
        return [dict(r) for r in store.q("SELECT * FROM approvals" + (" WHERE status=?" if status else "") + " ORDER BY created_at DESC", (status,) if status else ())]

    @app.post("/api/v1/approvals/{approval_id}/{decision}", dependencies=[Depends(auth)])
    def decide(approval_id: str, decision: str):
        if decision not in ("approve", "reject"):
            raise HTTPException(404)
        try:
            store.decide_approval(approval_id, decision == "approve", "api-user")
        except KeyError:
            raise HTTPException(404, {"error": "no such approval"})
        except ValueError as e:
            raise HTTPException(409, {"error": str(e)})
        return {"ok": True}

    @app.post("/api/v1/tasks/{task_id}/rollback", dependencies=[Depends(auth)], status_code=201)
    async def rollback(task_id: str):
        from hybriddev.recovery.checkpoint import restore_checkpoint
        if not store.one("SELECT id FROM tasks WHERE id=?", (task_id,)):
            raise HTTPException(404, {"error": "unknown task"})
        try:
            return await restore_checkpoint(store, task_id)
        except ValueError as exc:
            raise HTTPException(409, {"error": str(exc)}) from exc

    @app.post("/api/v1/tasks/{task_id}/cancel", dependencies=[Depends(auth)])
    async def cancel(task_id: str):
        await orch.cancel_task(task_id)
        return {"ok": True}

    @app.get("/api/v1/events", dependencies=[Depends(auth)])
    def events(after: int = 0, run_id: str | None = None, limit: int = Query(200, le=1000)):
        return store.events_after(after, run_id, limit)

    @app.get("/api/v1/projects", dependencies=[Depends(auth)])
    def projects():
        return [dict(r) for r in store.q("SELECT * FROM projects ORDER BY name")]

    @app.post("/api/v1/projects", dependencies=[Depends(auth)], status_code=201)
    def register_project(body: ProjectIn):
        root = Path(body.root).expanduser()
        if not root.is_dir():
            raise HTTPException(422, {"error": "root is not an existing directory"})
        resolved = root.resolve()
        pid = store.add_project(resolved, body.name)
        set_project_priority(store, pid, body.priority)
        store.audit("api-user", "project.register", json.dumps({"id": pid, "root": str(resolved)}))
        return dict(store.one("SELECT * FROM projects WHERE id=?", (pid,)))

    @app.patch("/api/v1/projects/{project_id}/priority", dependencies=[Depends(auth)])
    def project_priority(project_id: str, body: ProjectPriority):
        try:
            set_project_priority(store, project_id, body.priority)
        except KeyError:
            raise HTTPException(404, {"error": "unknown project"})
        return {"id": project_id, "priority": body.priority}

    @app.get("/api/v1/overview", dependencies=[Depends(auth)])
    def overview():
        from hybriddev.orchestration.router import active_brain

        states = {r["state"]: r["n"] for r in store.q("SELECT state, COUNT(*) n FROM tasks GROUP BY state")}
        pending = store.one("SELECT COUNT(*) n FROM approvals WHERE status='PENDING'")["n"]
        hb = store.meta_get("daemon_heartbeat")
        return {"task_states": states, "pending_approvals": pending, "unread_notifications": store.one("SELECT COUNT(*) n FROM notifications WHERE read=0")["n"], "projects": store.one("SELECT COUNT(*) n FROM projects")["n"],
                "runs": store.one("SELECT COUNT(*) n FROM runs")["n"], "scheduler_alive": bool(hb and time.time() - float(hb) < 15),
                "active_brain": active_brain(store, cfg, orch.caps, orch.quota),
                "version": __version__}

    @app.get("/api/v1/tasks/{task_id}", dependencies=[Depends(auth)])
    def task_detail(task_id: str):
        try:
            t = store.task(task_id)
        except KeyError:
            raise HTTPException(404, {"error": "no such task"})
        return {"task": {**dict(t), "spec": json.loads(t["spec"])},
                "deps": [store.task(d)["key"] for d in store.deps(task_id)],
                "transitions": [dict(r) for r in store.q("SELECT from_state,to_state,reason,ts FROM transitions WHERE task_id=? ORDER BY id", (task_id,))],
                "verification": [{**dict(r), "command": json.loads(r["command"])} for r in store.q("SELECT * FROM verification_results WHERE task_id=? ORDER BY id", (task_id,))],
                "baseline": [dict(r) for r in store.q("SELECT * FROM verification_baselines WHERE task_id=?", (task_id,))],
                "attempts": [dict(r) for r in store.q("SELECT * FROM attempts WHERE task_id=? ORDER BY id", (task_id,))],
                "reviews": [{"attempt": r["attempt"], "provider": r["provider"], "verdict": r["verdict"], **json.loads(r["findings"] or "{}"), "ts": r["ts"]}
                            for r in store.q("SELECT * FROM reviews WHERE task_id=? ORDER BY id", (task_id,))],
                "instructions": [{"seq": r["seq"], "ts": r["ts"], **json.loads(r["payload"])}
                                 for r in store.q("SELECT seq, payload, ts FROM events WHERE task_id=? AND kind='instruction.queued' ORDER BY seq", (task_id,))],
                "routing": routing(task_id)}

    @app.post("/api/v1/tasks/{task_id}/pause", dependencies=[Depends(auth)])
    def pause(task_id: str):
        return {"message": pause_task(store, task_id)}

    @app.post("/api/v1/tasks/{task_id}/unpause", dependencies=[Depends(auth)])
    def unpause(task_id: str):
        return {"message": unpause_task(store, task_id)}

    @app.post("/api/v1/tasks/{task_id}/retry", dependencies=[Depends(auth)])
    def retry(task_id: str):
        from hybriddev.core.service import retry_task

        try:
            return retry_task(store, task_id, actor="api-user")
        except KeyError:
            raise HTTPException(404, {"error": "unknown task"})
        except ValueError as exc:
            raise HTTPException(409, {"error": str(exc)}) from exc

    @app.post("/api/v1/tasks/{task_id}/reassign", dependencies=[Depends(auth)])
    def reassign(task_id: str, body: ReassignIn):
        if body.provider is not None and body.provider not in cfg.providers:
            raise HTTPException(422, {"error": "unknown provider"})
        return {"message": reassign_task(store, task_id, body.provider)}

    @app.post("/api/v1/tasks/{task_id}/instruction", dependencies=[Depends(auth)])
    def instruction(task_id: str, body: InstructionIn):
        return {"message": add_instruction(store, task_id, body.text[:4000])}

    @app.get("/api/v1/tasks/{task_id}/diff", dependencies=[Depends(auth)])
    async def diff(task_id: str):
        t = store.task(task_id)
        if not t["branch"]:
            return {"diff": "", "note": "task has no git branch (in-place or not started)"}
        root = store.one("SELECT root FROM projects WHERE id=?", (t["project_id"],))["root"]
        rc, out, err = await run_capture(["git", "diff", f"{t['base_commit']}..{t['branch']}"], cwd=Path(root))
        return {"diff": out[:200_000], "note": err if rc else ""}

    @app.get("/api/v1/analytics", dependencies=[Depends(auth)])
    def analytics(project_id: str | None = None, format: Literal["json", "csv"] = "json"):
        from hybriddev.analytics import stats as pstats

        data = pstats.report(store, project_id)
        if format == "csv":
            return Response(
                content=pstats.to_csv(data),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="hybriddev-analytics.csv"'},
            )
        return data

    @app.get("/api/v1/memory", dependencies=[Depends(auth)])
    def memory(scope: Literal["global", "project"] | None = None, project_id: str | None = None):
        sql = (
            "SELECT m.*, COALESCE(c.include_in_context, 0) AS include_in_context, c.revision, c.updated_at "
            "FROM memory_entries m LEFT JOIN memory_context c ON c.entry_id=m.id WHERE 1=1"
        )
        args: list = []
        if scope:
            sql += " AND m.scope=?"
            args.append(scope)
        if project_id:
            sql += " AND m.project_id=?"
            args.append(project_id)
        return [dict(r) for r in store.q(sql + " ORDER BY m.created_at DESC", args)]

    @app.post("/api/v1/memory", dependencies=[Depends(auth)], status_code=201)
    async def memory_create(body: MemoryIn):
        from hybriddev.memory.entries import save

        try:
            entry_id = await save(store, body.key, body.value, body.scope, body.project_id, "api-user", body.include_in_context)
        except ValueError as exc:
            raise HTTPException(422, {"error": str(exc)}) from exc
        row = store.one(
            "SELECT m.*, COALESCE(c.include_in_context, 0) AS include_in_context, c.revision, c.updated_at "
            "FROM memory_entries m LEFT JOIN memory_context c ON c.entry_id=m.id WHERE m.id=?",
            (entry_id,),
        )
        return dict(row)

    @app.put("/api/v1/memory/{entry_id}", dependencies=[Depends(auth)])
    async def memory_update(entry_id: str, body: MemoryIn):
        from hybriddev.memory.entries import save

        try:
            await save(store, body.key, body.value, body.scope, body.project_id, "api-user", body.include_in_context, entry_id)
        except KeyError:
            raise HTTPException(404, {"error": "unknown memory entry"})
        except ValueError as exc:
            raise HTTPException(422, {"error": str(exc)}) from exc
        row = store.one(
            "SELECT m.*, COALESCE(c.include_in_context, 0) AS include_in_context, c.revision, c.updated_at "
            "FROM memory_entries m LEFT JOIN memory_context c ON c.entry_id=m.id WHERE m.id=?",
            (entry_id,),
        )
        return dict(row)

    @app.delete("/api/v1/memory/{entry_id}", dependencies=[Depends(auth)])
    def memory_delete(entry_id: str):
        with store.tx() as c:
            c.execute("DELETE FROM memory_entries WHERE id=?", (entry_id,))
        store.audit("api-user", "memory.delete", entry_id)
        return {"ok": True}

    @app.get("/api/v1/workflows", dependencies=[Depends(auth)])
    def workflows(project_root: str | None = None):
        from hybriddev.workflows.engine import list_workflows
        return list_workflows(Path(project_root) if project_root else None)

    @app.post("/api/v1/workflows/import", dependencies=[Depends(auth)])
    def workflow_import(body: WorkflowImportIn):
        from hybriddev.workflows.engine import WorkflowError, commands_in, import_workflow, parse_workflow
        try:
            cmds = commands_in(parse_workflow(body.yaml))
        except WorkflowError as e:
            raise HTTPException(422, {"error": str(e)})
        if cmds and not body.confirm_commands:
            return {"imported": False, "needs_confirmation": True, "commands": cmds}
        wf = import_workflow(body.yaml, store=store, actor="api-user")
        return {"imported": True, "name": wf.name, "commands": cmds}

    @app.post("/api/v1/workflows/{name}/run", dependencies=[Depends(auth)], status_code=201)
    def workflow_run(name: str, body: WorkflowRunIn):
        from hybriddev.workflows.engine import (
            REVIEW_COMMANDS_FROM,
            WorkflowError,
            instantiate,
            load_workflow,
            workflow_review_id,
        )
        root = Path(body.project_root)
        if not root.is_dir():
            raise HTTPException(422, {"error": "project_root is not a directory"})
        try:
            wf, origin = load_workflow(name, root, store=store)
            plan = instantiate(wf, body.inputs)
            cmds = [cmd for task in plan.tasks for cmd in task.verify]
            review_id = workflow_review_id(root, wf.name, plan)
            requires_review = bool(cmds and origin in REVIEW_COMMANDS_FROM)
            stale = body.review_id is not None and body.review_id != review_id
            if stale or (requires_review and not (body.trust_commands and body.review_id == review_id)):
                raise HTTPException(409, {"error": "workflow_review_required", "commands": cmds, "review_id": review_id})
        except WorkflowError as e:
            raise HTTPException(422, {"error": str(e)})
        check_commands(plan)
        return {"run_id": submit_plan(store, project_config(root), root, f"workflow:{name}", plan,
                                      approved_workflow=wf.name if requires_review else None,
                                      workflow_review_id=review_id if requires_review else None,
                                      reviewed_plan_actor="api-user" if requires_review else None)}

    @app.get("/api/v1/plugins", dependencies=[Depends(auth)])
    def plugins():
        from hybriddev.plugins import loader
        return {"plugins": loader.listing(), "errors": loader.ERRORS[-20:],
                "note": "plugins are trusted in-process code; manage them with `hybrid plugin install/remove`"}

    @app.get("/api/v1/settings", dependencies=[Depends(auth)])
    def settings():
        return cfg.model_dump()

    @app.patch("/api/v1/settings", dependencies=[Depends(auth)])
    def update_settings(body: dict):
        from hybriddev.config.settings import SAFE_PREFERENCE_FIELDS, save_safe_preferences

        try:
            updated = save_safe_preferences(body)
        except (ConfigError, ValueError) as exc:
            raise HTTPException(422, {"error": str(exc)}) from exc
        for section, keys in SAFE_PREFERENCE_FIELDS.items():
            if section in body:
                target = getattr(cfg, section)
                source = getattr(updated, section)
                for key in keys:
                    if key in body[section]:
                        setattr(target, key, getattr(source, key))
        store.audit("api-user", "settings.update", json.dumps(body, sort_keys=True))
        store.emit("settings.updated", None, None, {"sections": sorted(body)})
        return cfg.model_dump()

    @app.websocket("/api/v1/ws")
    async def ws(sock: WebSocket, after: int = 0, run_id: str | None = None):
        origin = sock.headers.get("origin")
        if origin is not None and not _loopback_origin(origin):
            await sock.close(code=4403)
            return
        if "token" in sock.query_params:
            await sock.close(code=4401)
            return
        await sock.accept()
        cursor = after  # reconnecting clients pass their last seen seq and get missed events replayed
        try:
            # A browser cannot set Authorization on a WebSocket upgrade. Authenticate
            # the first frame before reading any events. URLs and access logs stay token-free.
            hello = await asyncio.wait_for(sock.receive(), timeout=5)
            if hello["type"] == "websocket.disconnect":
                return
            credential = hello.get("text") or ""
            if len(credential) != len(token) or not credential.isascii() or not secrets.compare_digest(credential, token):
                await sock.close(code=4401)
                return
            await sock.send_json({"authenticated": True})
            while True:
                for e in store.events_after(cursor, run_id):
                    await sock.send_json(e)
                    cursor = e["seq"]
                try:
                    message = await asyncio.wait_for(sock.receive(), timeout=0.3)
                except TimeoutError:
                    continue
                if message["type"] != "websocket.disconnect":
                    await sock.close(code=1008)
                return
        except TimeoutError:
            await sock.close(code=4401)
        except WebSocketDisconnect:
            return

    app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
                       allow_methods=["*"], allow_headers=["Authorization", "Content-Type"])
    web = Path(__file__).resolve().parent.parent / "web"
    if (web / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=web / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(web / "index.html")
    return app
