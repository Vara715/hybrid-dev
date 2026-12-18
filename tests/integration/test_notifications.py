import json

from fastapi.testclient import TestClient

from hybriddev.api.app import create_app, load_token
from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.notifications.engine import deliver_pending, record
from hybriddev.plugins import loader
from tests.conftest import make


def plan(desc="noop", **extra):
    return Plan.model_validate({"mode": "planned", "tasks": [{"id": "a", "title": "a", "description": desc, **extra}]})


def kinds(store):
    return [r["kind"] for r in store.q("SELECT kind FROM notifications ORDER BY id")]


def test_dedupe_within_window_then_new_after(store):
    assert record(store, "quota", "codex quota exhausted", key="q", window=600, now=1000) is not None
    assert record(store, "quota", "codex quota exhausted", key="q", window=600, now=1100) is None
    assert record(store, "quota", "codex quota exhausted", key="q", window=600, now=1200) is None
    assert store.one("SELECT count FROM notifications")["count"] == 3 and len(store.q("SELECT * FROM notifications")) == 1
    assert record(store, "quota", "codex quota exhausted", key="q", window=600, now=5000) is not None   # window elapsed: fresh alert
    assert len(store.q("SELECT * FROM notifications")) == 2


async def test_run_completion_failure_and_approval_notifications(store, project):
    cfg, orch = make(store, {"execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})
    await orch.start()
    submit_plan(store, cfg, project, "x", Plan.model_validate({"mode": "planned", "tasks": [
        {"id": "ok", "title": "ok", "description": "[mock:write:o.txt=1]", "write_scope": ["o.txt"]},
        {"id": "bad", "title": "bad", "description": "[mock:fail]"}]}))
    await orch.run_until_idle()
    await orch.tick()
    ks = kinds(store)
    assert "task_failed" in ks and "run_completed" in ks and "approval_required" in ks    # merge approval for the good task
    assert store.one("SELECT state FROM runs")["state"] == "FINISHED_WITH_FAILURES"
    assert "failed" in [r["title"] for r in store.q("SELECT title FROM notifications WHERE kind='run_completed'")][0]
    n_before = len(kinds(store))
    await orch.tick()
    await orch.tick()
    assert len(kinds(store)) == n_before                 # idempotent: no repeated run-completion spam


async def test_quota_notifications_are_deduplicated_and_recovery_announced(store, project):
    cfg, orch = make(store)
    await orch.start()
    for _ in range(3):  # three tasks hit the same exhausted provider -> ONE notification
        submit_plan(store, cfg, project, "x", plan("[mock:quota]"))
    await orch.run_until_idle()
    assert kinds(store).count("quota") == 1
    assert store.one("SELECT count FROM notifications WHERE kind='quota'")["count"] >= 1
    orch.quota.clock = lambda: 10 ** 12                  # cooldown over
    await orch.tick()
    assert "provider_recovered" in kinds(store)
    await orch.tick()
    assert kinds(store).count("provider_recovered") == 1


async def test_auth_required_and_cross_process_reset(store, project):
    cfg, orch = make(store)
    await orch.start()
    submit_plan(store, cfg, project, "x", plan("[mock:auth]"))
    await orch.run_until_idle()
    assert "auth_required" in kinds(store) and not orch.quota.available("mock")
    # persisted: a brand-new orchestrator (daemon restart) still knows the provider needs auth
    cfg2, orch2 = make(store)
    await orch2.start()
    await orch2.tick()
    assert not orch2.quota.available("mock")
    # a reset written by another process (CLI/API) is adopted on the next tick
    from hybriddev.quota.manager import QuotaManager
    QuotaManager(store).request_reset("mock")
    await orch2.tick()
    assert orch2.quota.available("mock")


async def test_merge_conflict_and_interruption_notifications(store, project):
    import subprocess
    cfg, orch = make(store)
    await orch.start()
    submit_plan(store, cfg, project, "x", plan("[mock:write:app.py=THEIRS]", write_scope=["app.py"]))
    await orch.run_until_idle()
    (project / "app.py").write_text("OURS\n")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "ours"], cwd=project, check=True)
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='merge'")["id"], True)
    await orch.tick()
    assert "merge_conflict" in kinds(store)
    from hybriddev.core.models import TaskState
    tid = store.one("SELECT id FROM tasks")["id"]
    store.transition(tid, TaskState.ROLLED_BACK, "x") if False else None
    cfg2, o2 = make(store)
    submit_plan(store, cfg2, project, "y", plan("noop"))
    t2 = store.q("SELECT id FROM tasks ORDER BY created_at DESC")[0]["id"]
    store.transition(t2, TaskState.ASSIGNED, "s")
    store.transition(t2, TaskState.RUNNING, "s")
    await o2.start()            # simulated restart
    assert "recovery" in kinds(store)


def test_external_notifiers_get_generic_text_by_default(store):
    got = []
    loader.NOTIFIERS.clear()
    loader.NOTIFIERS["spy"] = lambda kind, title, body: got.append((kind, title, body))
    cfg, _ = make(store)
    record(store, "task_failed", "Task failed: secret-project-login-bug", "details with internals", key="k")
    deliver_pending(store, cfg)
    assert got == [("task_failed", "HybridDev: a task failed", None)]       # no project names or details leave the machine
    got.clear()
    cfg.notifications.external_include_details = True
    record(store, "task_failed", "Task failed: t2", "d2", key="k2")
    deliver_pending(store, cfg)
    assert got == [("task_failed", "Task failed: t2", "d2")]
    loader.NOTIFIERS.clear()
    assert store.one("SELECT COUNT(*) n FROM notifications WHERE delivered=0")["n"] == 0   # delivered exactly once


def test_broken_notifier_never_breaks_the_scheduler(store):
    loader.NOTIFIERS.clear()
    loader.NOTIFIERS["bad"] = lambda *a: (_ for _ in ()).throw(RuntimeError("down"))
    cfg, _ = make(store)
    record(store, "quota", "x", key="z")
    assert deliver_pending(store, cfg) == 1
    assert any("notifier failed" in json.dumps(e["payload"]) for e in store.events_after(0))
    loader.NOTIFIERS.clear()


def test_api_notifications_and_quota_reset(store, project):
    cfg, orch = make(store)
    c = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    h = {"Authorization": f"Bearer {load_token()}"}
    record(store, "quota", "mock exhausted", key="a")
    assert c.get("/api/v1/notifications?unread=true", headers=h).json()[0]["title"] == "mock exhausted"
    assert c.get("/api/v1/overview", headers=h).json()["unread_notifications"] == 1
    c.post("/api/v1/notifications/read", headers=h)
    assert c.get("/api/v1/notifications?unread=true", headers=h).json() == []
    assert c.post("/api/v1/quota/nope/reset", headers=h).status_code == 404
    assert c.post("/api/v1/quota/mock/reset", headers=h).status_code == 200
    assert c.get("/api/v1/notifications").status_code == 401
