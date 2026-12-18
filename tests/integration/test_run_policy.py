import sys

from fastapi.testclient import TestClient

from hybriddev.api.app import create_app, load_token
from hybriddev.core.models import Plan
from hybriddev.core.service import append_tasks, submit_plan
from tests.conftest import make


def _plan(text, **options):
    return Plan.model_validate({"mode": "direct", "tasks": [
        {"id": "work", "title": "work", "description": text, **options},
    ]})


async def test_restarted_scheduler_enforces_submitted_budget_and_retry_policy(store, project):
    restricted, _ = make(store, {"providers": {"mock": {"max_calls_24h": 0}}})
    bounded, _ = make(store, {"execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})
    queued = submit_plan(store, restricted, project, "blocked", _plan("noop"))
    failed = submit_plan(store, bounded, project, "fail once", _plan("[mock:failonce]"))
    _, daemon = make(store)
    await daemon.start()
    await daemon.run_until_idle()
    assert store.one("SELECT state FROM tasks WHERE run_id=?", (queued,))["state"] == "WAITING_QUOTA"
    task = store.one("SELECT * FROM tasks WHERE run_id=?", (failed,))
    assert task["state"] == "FAILED" and task["attempts"] == 1
    assert len(store.q("SELECT * FROM provider_calls")) == 1


async def test_api_run_and_extension_retain_project_checks_and_review(store, project):
    command = [sys.executable, "-V"]
    host, daemon = make(store, {"review": {"enabled": False},
                                "verification": {"profiles": {"runtime": [command]}}})
    folder = project / ".hybriddev"
    folder.mkdir()
    (folder / "config.yaml").write_text("review:\n  enabled: true\nverification:\n  default_profile: runtime\n  baseline: true\n")
    client = TestClient(create_app(store, host, daemon, run_scheduler=False))
    response = client.post("/api/v1/runs", headers={"Authorization": f"Bearer {load_token()}"},
                           json={"project_root": str(project), "prompt": "check",
                                 "plan": _plan("noop", risk="medium").model_dump()})
    assert response.status_code == 201, response.text
    rid = response.json()["run_id"]
    (folder / "config.yaml").unlink()
    extra = _plan("noop").tasks[0].model_copy(update={"id": "extra"})
    append_tasks(store, rid, [extra], host)
    await daemon.start()
    await daemon.run_until_idle()
    assert len(store.q("SELECT * FROM verification_baselines WHERE status='passed'")) == 2
    assert len(store.q("SELECT * FROM reviews WHERE verdict='approve'")) == 1


async def test_model_and_effort_follow_the_run_through_review(store, project, monkeypatch):
    from hybriddev.providers.mock import MockProvider

    submitted, _ = make(store, {"providers": {"mock": {"preferred_model": "mock-model", "reasoning_effort": "low"}}})
    _, daemon = make(store)
    seen = []
    execute = MockProvider.execute

    async def observe(self, req):
        seen.append((req.model, req.reasoning_effort, req.permission_policy))
        async for event in execute(self, req):
            yield event

    monkeypatch.setattr(MockProvider, "execute", observe)
    submit_plan(store, submitted, project, "medium", _plan("noop", risk="medium"))
    await daemon.start()
    await daemon.run_until_idle()
    assert seen == [("mock-model", "low", "workspace-write"), ("mock-model", "low", "read-only")]
    assert store.one("SELECT state FROM tasks")["state"] == "SUCCEEDED"
