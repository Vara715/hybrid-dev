import json

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app as cli
from hybriddev.config.settings import global_config_path, load_config
from hybriddev.core.models import Plan
from hybriddev.core.service import open_store, plan_for_prompt, submit_plan
from hybriddev.providers.base import EventKind, ProviderEvent
from hybriddev.providers.mock import MockProvider
from tests.conftest import make


async def test_scheduler_batches_concurrent_reviews(store, project):
    import asyncio

    cfg, orch = make(store, {"execution": {"max_parallel_tasks": 2}, "providers": {"mock": {"max_concurrency": 2}}})
    await orch.start()
    p = Plan.model_validate({
        "mode": "planned",
        "tasks": [
            {"id": "a", "title": "Task A", "description": "[mock:write:a.txt=1]", "write_scope": ["a.txt"], "risk": "medium"},
            {"id": "b", "title": "Task B", "description": "[mock:write:b.txt=2]", "write_scope": ["b.txt"], "risk": "medium"},
        ],
    })
    rid = submit_plan(store, cfg, project, "parallel review", p)
    rows = {r["key"]: r["id"] for r in store.q("SELECT id, key FROM tasks WHERE run_id=?", (rid,))}

    barrier = asyncio.Barrier(2)
    batch_calls = []
    orig = MockProvider.execute

    async def spy(self, req):
        if req.instructions.startswith("ROLE: REVIEWER (BATCH)"):
            batch_calls.append(req.instructions)
            yield ProviderEvent(kind=EventKind.STARTED)
            payload = {"reviews": {tid: {"verdict": "approve", "findings": []} for tid in rows.values()}}
            yield ProviderEvent(kind=EventKind.OUTPUT, text=json.dumps(payload))
            yield ProviderEvent(kind=EventKind.COMPLETED)
            return
        async for e in orig(self, req):
            if e.kind == EventKind.COMPLETED and not req.instructions.startswith("ROLE: REVIEWER"):
                await asyncio.wait_for(barrier.wait(), timeout=5)
            yield e

    MockProvider.execute = spy
    try:
        await orch.run_until_idle()
    finally:
        MockProvider.execute = orig

    states = {r["key"]: r["state"] for r in store.q("SELECT key, state FROM tasks WHERE run_id=?", (rid,))}
    assert states == {"a": "SUCCEEDED", "b": "SUCCEEDED"}
    assert len(batch_calls) == 1
    assert store.one("SELECT COUNT(*) n FROM provider_calls WHERE role='review'")["n"] == 1
    assert store.one("SELECT COUNT(*) n FROM reviews WHERE verdict='approve'")["n"] == 2


def test_settings_patch_allowlist_and_cli_runs_config(project):
    store = open_store()
    cfg, orch = make(store)
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    headers = {"Authorization": f"Bearer {load_token()}"}

    for bad in (
        {"security": {"approve_merge": False}},
        {"budget": {"additional_paid_usage": True}},
        {"server": {"host": "0.0.0.0"}},
        {"providers": {"codex": {"executable": "/bin/sh"}}},
        {"verification": {"isolation": "host"}},
        {"routing": {"allow_critical_downgrade": True}},
    ):
        assert client.patch("/api/v1/settings", headers=headers, json=bad).status_code == 422

    ok = client.patch(
        "/api/v1/settings",
        headers=headers,
        json={"optimization": {"profile": "quota-saving", "learning_enabled": False}, "routing": {"preferred_worker": "mock"}},
    )
    assert ok.status_code == 200
    assert ok.json()["optimization"] == {"profile": "quota-saving", "learning_enabled": False}
    assert global_config_path().is_file()
    assert load_config().optimization.profile == "quota-saving"
    assert store.one("SELECT action FROM audit WHERE action='settings.update'")

    submit_plan(store, cfg, project, "hello run", plan_for_prompt("hello run"))
    runner = CliRunner()
    assert runner.invoke(cli, ["config", "--validate", "--project", str(project)]).exit_code == 0
    paths = json.loads(runner.invoke(cli, ["config", "--path"]).output)
    assert paths["config_path"] == str(global_config_path())
    runs_out = json.loads(runner.invoke(cli, ["runs", "--json"]).output)
    assert len(runs_out) == 1 and runs_out[0]["state"] == "ACTIVE"
    status_out = json.loads(runner.invoke(cli, ["status", "--json"]).output)
    assert status_out[0]["state"] == "ACTIVE"
