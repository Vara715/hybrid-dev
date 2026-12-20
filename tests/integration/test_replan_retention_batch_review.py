import json
import time

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app as cli
from hybriddev.core.models import Plan
from hybriddev.core.service import open_store, plan_for_prompt, submit_plan
from hybriddev.providers.base import EventKind, ProviderEvent
from hybriddev.providers.mock import MockProvider
from hybriddev.review.engine import run_review_batch
from hybriddev.storage.migrations import prune
from hybriddev.workspace.manager import Workspace
from tests.conftest import make


def _client(store, cfg=None, orch=None):
    if cfg is None or orch is None:
        cfg, orch = make(store)
    return TestClient(create_app(store, cfg, orch, run_scheduler=False)), {"Authorization": f"Bearer {load_token()}"}


def test_db_prune_dry_run_and_apply_preserves_audit_and_auth():
    store = open_store()
    now = time.time()
    old = now - 40 * 86400
    with store.tx() as c:
        c.execute("INSERT INTO events(run_id,task_id,kind,payload,ts) VALUES(NULL,NULL,'old.ev','{}',?)", (old,))
        c.execute("INSERT INTO events(run_id,task_id,kind,payload,ts) VALUES(NULL,NULL,'new.ev','{}',?)", (now,))
        c.execute(
            "INSERT INTO notifications(ts,last_ts,kind,title,body,dedupe_key,count,read,delivered) VALUES(?,?, 'info','old-read','','k1',1,1,1)",
            (old, old),
        )
        c.execute(
            "INSERT INTO notifications(ts,last_ts,kind,title,body,dedupe_key,count,read,delivered) VALUES(?,?, 'info','old-unread','','k2',1,0,0)",
            (old, old),
        )
        c.execute("INSERT INTO quota_obs(provider,kind,detail,until,ts) VALUES('codex','rate_limited','',?,?)", (old + 60, old))
        c.execute("INSERT INTO quota_obs(provider,kind,detail,until,ts) VALUES('codex','auth_required','',NULL,?)", (old,))
        c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,'user','keep','important')", (old,))

    preview = prune(store, older_than_days=30, dry_run=True, now=now)
    assert preview["events"] == 1 and preview["notifications"] == 1 and preview["quota_obs"] == 1
    assert store.one("SELECT COUNT(*) n FROM events")["n"] == 2

    applied = prune(store, older_than_days=30, dry_run=False, now=now)
    assert applied["events"] == 1 and applied["notifications"] == 1 and applied["quota_obs"] == 1
    assert store.one("SELECT COUNT(*) n FROM events")["n"] == 1
    assert store.one("SELECT title FROM notifications")["title"] == "old-unread"
    assert store.one("SELECT kind FROM quota_obs")["kind"] == "auth_required"
    assert store.one("SELECT action FROM audit WHERE action='keep'")

    runner = CliRunner()
    res = runner.invoke(cli, ["db", "prune", "--days", "30", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["dry_run"] is True


def test_api_replan_and_instruction_history(project, monkeypatch):
    store = open_store()
    cfg, orch = make(store)
    client, headers = _client(store, cfg, orch)
    rid = submit_plan(store, cfg, project, "initial", plan_for_prompt("initial"))
    tid = store.one("SELECT id FROM tasks WHERE run_id=?", (rid,))["id"]

    # Instruction history shows up in task detail
    sent = client.post(f"/api/v1/tasks/{tid}/instruction", headers=headers, json={"text": "preserve docstrings"})
    assert sent.status_code == 200
    detail = client.get(f"/api/v1/tasks/{tid}", headers=headers).json()
    assert len(detail["instructions"]) == 1
    assert detail["instructions"][0]["text"] == "preserve docstrings"

    # Replan via explicit plan appends a dependent task
    ext = client.post(
        f"/api/v1/runs/{rid}/replan",
        headers=headers,
        json={
            "prompt": "add tests",
            "plan": {
                "mode": "planned",
                "tasks": [{"id": "tests", "title": "Add tests", "description": "unit tests", "dependencies": ["main"]}],
            },
        },
    )
    assert ext.status_code == 201 and "tests" in ext.json()["tasks"]
    assert store.one("SELECT action FROM audit WHERE action='run.replan'")

    # AI replan passes existing_tasks and requires review for generated verify argv
    seen = {}

    async def fake_plan(o, root, req, mode, *, settings=None, existing_tasks=None):
        seen["existing"] = existing_tasks
        return Plan.model_validate({
            "mode": mode,
            "tasks": [{"id": "lint", "title": "Lint", "description": "run ruff", "verify": [["ruff", "check", "."]]}],
        })

    monkeypatch.setattr("hybriddev.orchestration.planner.plan_with_agent", fake_plan)
    review_req = client.post(f"/api/v1/runs/{rid}/replan", headers=headers, json={"prompt": "add lint step"})
    assert review_req.status_code == 409
    assert review_req.json()["detail"]["error"] == "verification_review_required"
    assert [t["key"] for t in seen["existing"]] == ["main", "tests"]

    # CLI replan with --plan-file
    plan_file = project / "extra.json"
    plan_file.write_text(json.dumps({
        "mode": "planned",
        "tasks": [{"id": "docs", "title": "Docs", "description": "update readme", "dependencies": ["tests"]}],
    }))
    runner = CliRunner()
    cli_res = runner.invoke(cli, ["replan", rid, "--prompt", "docs", "--plan-file", str(plan_file), "--mock", "--json"])
    assert cli_res.exit_code == 0, cli_res.output
    assert "docs" in json.loads(cli_res.output)["tasks"]


async def test_batch_review_single_call_and_missing_entry_fails_safe(store, project):
    cfg, orch = make(store)
    await orch.start()
    p = Plan.model_validate({
        "mode": "planned",
        "tasks": [
            {"id": "a", "title": "A", "description": "change A", "risk": "medium"},
            {"id": "b", "title": "B", "description": "change B", "risk": "medium"},
            {"id": "c", "title": "C", "description": "change C", "risk": "medium"},
        ],
    })
    rid = submit_plan(store, cfg, project, "batch", p)
    rows = store.q("SELECT * FROM tasks WHERE run_id=? ORDER BY seq", (rid,))
    ws = Workspace(project, "in-place")
    items = [(r["id"], json.loads(r["spec"]), ws, ["README.md"], "mock", 1) for r in rows]

    calls = []
    orig = MockProvider.execute

    async def spy(self, req):
        calls.append(req.instructions)
        if req.instructions.startswith("ROLE: REVIEWER (BATCH)"):
            yield ProviderEvent(kind=EventKind.STARTED)
            payload = {
                "reviews": {
                    rows[0]["id"]: {"verdict": "approve", "findings": []},
                    rows[1]["id"]: {"verdict": "changes_requested", "findings": ["missing check"]},
                    # rows[2] intentionally omitted -> must become 'unavailable', never 'approve'
                }
            }
            yield ProviderEvent(kind=EventKind.OUTPUT, text=json.dumps(payload))
            yield ProviderEvent(kind=EventKind.COMPLETED)
            return
        async for e in orig(self, req):
            yield e

    MockProvider.execute = spy
    try:
        outcomes = await run_review_batch(orch, cfg, items, "balanced")
    finally:
        MockProvider.execute = orig

    assert len(calls) == 1
    assert outcomes[rows[0]["id"]].verdict == "approve"
    assert outcomes[rows[1]["id"]].verdict == "changes_requested"
    assert outcomes[rows[2]["id"]].verdict == "unavailable"
    assert store.one("SELECT COUNT(*) n FROM reviews")["n"] == 3
    assert store.one("SELECT COUNT(*) n FROM provider_calls WHERE role='review'")["n"] == 1
