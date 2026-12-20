import json
import sys

from fastapi.testclient import TestClient

from hybriddev.api.app import create_app, load_token
from tests.conftest import make


def request(project, tasks):
    proposed = json.dumps({"mode": "project", "tasks": tasks})
    return {"project_root": str(project), "prompt": f"build a platform [mock:plan:{proposed}]"}


async def test_api_planned_run_dispatches_verified_dag(store, project):
    cfg, orch = make(store)
    headers = {"Authorization": f"Bearer {load_token()}"}
    tasks = [{"id": "a", "title": "First", "description": "[mock:write:a.txt=ok]", "write_scope": ["a.txt"]},
             {"id": "b", "title": "Second", "description": "[mock:write:b.txt=ok]", "write_scope": ["b.txt"], "dependencies": ["a"]}]
    with TestClient(create_app(store, cfg, orch, run_scheduler=False)) as client:
        reply = client.post("/api/v1/runs", headers=headers, json=request(project, tasks))
        assert reply.status_code == 201, reply.text
    _, worker = make(store)
    await worker.start()
    await worker.run_until_idle()
    assert [r["role"] for r in store.q("SELECT role FROM provider_calls ORDER BY id")] == ["planning", "implementation", "implementation"]
    assert [r["state"] for r in store.q("SELECT state FROM tasks ORDER BY seq")] == ["SUCCEEDED", "SUCCEEDED"]
    assert not (project / "a.txt").exists()
    assert len(store.q("SELECT id FROM approvals WHERE action='merge' AND status='PENDING'")) == 2


def test_api_generated_checks_require_review_and_reuse_plan(store, project):
    cmd = [sys.executable, "-V"]
    cfg, orch = make(store, {"verification": {"profiles": {"runtime": [cmd]}}})
    headers = {"Authorization": f"Bearer {load_token()}"}
    body = request(project, [{"id": "check", "title": "Check", "description": "check runtime", "verify": [cmd]}])
    with TestClient(create_app(store, cfg, orch, run_scheduler=False)) as client:
        reply = client.post("/api/v1/runs", headers=headers, json=body)
        assert reply.status_code == 409
        proposal = reply.json()["detail"]
        assert proposal["error"] == "verification_review_required"
        assert not store.q("SELECT id FROM runs")
        body["plan"] = proposal["plan"]
        accepted = client.post("/api/v1/runs", headers=headers, json=body)
        assert accepted.status_code == 201, accepted.text
    audit = store.one("SELECT actor,detail FROM audit WHERE action='plan.verification.approved'")
    assert audit["actor"] == "api-user" and json.loads(audit["detail"])["run"] == accepted.json()["run_id"]
    assert len(store.q("SELECT id FROM provider_calls")) == 1


def test_api_planner_obeys_project_budget_and_explicit_single_task_fallback(store, project):
    folder = project / ".hybriddev"
    folder.mkdir()
    (folder / "config.yaml").write_text("providers:\n  mock:\n    max_calls_24h: 0\n")
    cfg, orch = make(store)
    body = {"project_root": str(project), "prompt": "build a platform"}
    headers = {"Authorization": f"Bearer {load_token()}"}
    with TestClient(create_app(store, cfg, orch, run_scheduler=False)) as client:
        reply = client.post("/api/v1/runs", headers=headers, json=body)
        assert reply.status_code == 409 and reply.json()["detail"]["error"] == "planning_unavailable"
        assert not store.q("SELECT id FROM runs")
        reply = client.post("/api/v1/runs", headers=headers, json={**body, "ai_plan": False})
        assert reply.status_code == 201
    assert not store.q("SELECT id FROM provider_calls")
    assert len(store.q("SELECT id FROM tasks")) == 1


def test_planning_limit_stops_before_repair_and_budget_is_shared(store, project, monkeypatch):
    from hybriddev.orchestration import planner

    monkeypatch.setattr(planner, "MAX_PLAN_CHARS", 10)
    cfg, orch = make(store, {"providers": {"mock": {"max_calls_24h": 2}}})
    body = request(project, [{"id": "test", "title": "test", "description": "test"}])
    with TestClient(create_app(store, cfg, orch, run_scheduler=False)) as client:
        headers = {"Authorization": f"Bearer {load_token()}"}
        for _ in range(2):
            reply = client.post("/api/v1/runs", headers=headers, json=body)
            assert reply.status_code == 409 and "exceeded" in reply.json()["detail"]["detail"]
        reply = client.post("/api/v1/runs", headers=headers, json=body)
        assert reply.status_code == 409 and "budget" in reply.json()["detail"]["detail"]
    calls = store.q("SELECT task_id FROM provider_calls")
    assert len({c["task_id"] for c in calls}) == len(calls) == 2
    assert not store.q("SELECT id FROM runs")
