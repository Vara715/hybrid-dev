from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.providers.base import EventKind, ProviderEvent
from hybriddev.providers.mock import MockProvider
from hybriddev.workspace import manager as wsm
from tests.conftest import make


async def test_quota_and_rate_limit_do_not_consume_retry_attempts(store, project):
    cfg, orch = make(store, {"execution": {"max_attempts": 2}})
    await orch.start()
    plan = Plan.model_validate({
        "mode": "planned",
        "tasks": [{"id": "q", "title": "Q", "description": "work", "write_scope": ["**"]}],
    })
    rid = submit_plan(store, cfg, project, "quota refund", plan)
    tid = store.one("SELECT id FROM tasks WHERE run_id=?", (rid,))["id"]
    orig = MockProvider.execute
    mode = {"event": EventKind.QUOTA_EXHAUSTED}

    async def spy(self, req):
        yield ProviderEvent(kind=EventKind.STARTED)
        yield ProviderEvent(kind=mode["event"], text="usage limit hit")

    MockProvider.execute = spy
    try:
        for ev in (EventKind.QUOTA_EXHAUSTED, EventKind.RATE_LIMITED):
            mode["event"] = ev
            await orch.run_until_idle()
            row = store.task(tid)
            assert row["attempts"] == 0, f"{ev} should not burn retry attempts"
            orch.quota.request_reset("mock")
            orch.quota.sync()
    finally:
        MockProvider.execute = orig


async def test_benign_npmrc_allowed_but_credential_npmrc_rejected(store, project):
    cfg, orch = make(store)
    ws = wsm.Workspace(project, "in-place")
    before = wsm.snapshot(project)
    npmrc = project / ".npmrc"
    npmrc.write_text("# pnpm config\nengine-strict=true\nstrict-peer-dependencies=true\n", encoding="utf-8")
    _, problems = await orch._inspect_workspace("t1", ws, before, [".npmrc"])
    assert problems == []

    npmrc.write_text("engine-strict=true\n//registry.npmjs.org/:_authToken=npm_secret1234567890\n", encoding="utf-8")
    _, bad_problems = await orch._inspect_workspace("t1", ws, before, [".npmrc"])
    assert any("restricted checkpoint path: .npmrc" in p for p in bad_problems)


def test_saved_plan_snapshot_and_retry_uncascades_dependents(project):
    import json

    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from hybriddev.api.app import create_app, load_token
    from hybriddev.cli.main import app as cli
    from hybriddev.config.settings import data_dir
    from hybriddev.core.models import TaskState
    from hybriddev.core.service import open_store

    store = open_store()
    cfg, orch = make(store)
    plan = Plan.model_validate({
        "mode": "planned",
        "tasks": [
            {"id": "parent", "title": "Parent", "description": "p"},
            {"id": "child", "title": "Child", "description": "c", "dependencies": ["parent"]},
            {"id": "grandchild", "title": "Grandchild", "description": "g", "dependencies": ["child"]},
            {"id": "unrelated", "title": "Unrelated", "description": "u"},
        ],
    })
    rid = submit_plan(store, cfg, project, "retry test", plan)
    saved_plan = data_dir() / "plans" / f"{rid}.json"
    assert saved_plan.is_file()
    assert len(json.loads(saved_plan.read_text(encoding="utf-8"))["tasks"]) == 4

    ids = {r["key"]: r["id"] for r in store.q("SELECT id, key FROM tasks WHERE run_id=?", (rid,))}
    store.transition(ids["parent"], TaskState.FAILED, "real failure", attempts=2, escalated=1)
    store.meta_set(f"excluded_providers/{ids['parent']}", json.dumps(["mock"]))
    store.transition(ids["child"], TaskState.FAILED, "dependency failed or was cancelled")
    store.transition(ids["grandchild"], TaskState.FAILED, "dependency failed or was cancelled")
    store.transition(ids["unrelated"], TaskState.FAILED, "own independent failure")
    with store.tx() as c:
        c.execute("UPDATE runs SET state='FINISHED_WITH_FAILURES' WHERE id=?", (rid,))

    runner = CliRunner()
    res = runner.invoke(cli, ["retry", ids["parent"], "--json"])
    assert res.exit_code == 0, res.output
    out = json.loads(res.output)
    assert set(out["requeued_dependents"]) == {ids["child"], ids["grandchild"]}
    assert store.task(ids["parent"])["state"] == "READY"
    assert store.task(ids["parent"])["attempts"] == 0
    assert store.task(ids["parent"])["escalated"] == 0
    assert store.meta_get(f"excluded_providers/{ids['parent']}") is None
    assert store.task(ids["child"])["state"] == "BLOCKED"
    assert store.task(ids["grandchild"])["state"] == "BLOCKED"
    assert store.task(ids["unrelated"])["state"] == "FAILED"
    assert store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"] == "ACTIVE"

    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    headers = {"Authorization": f"Bearer {load_token()}"}
    assert client.post(f"/api/v1/tasks/{ids['unrelated']}/retry", headers=headers).status_code == 200
    assert store.task(ids["unrelated"])["state"] == "READY"


def test_failure_excerpt_prefers_real_error_over_deprecation_warnings():
    from hybriddev.orchestration.orchestrator import Orchestrator

    noisy = (
        "Running 2 tests\n"
        "  Error: browserType.launch: Executable doesn't exist at /cache/chromium\n"
        "  Please run: pnpm exec playwright install\n"
        + "(node:123) [DEP0205] DeprecationWarning: module.register() is deprecated\n"
        + "(Use `node --trace-deprecation ...` to show where the warning was created)\n"
    )
    excerpt = Orchestrator._failure_excerpt(noisy, limit=200)
    assert "Executable doesn't exist" in excerpt
    assert "DeprecationWarning" not in excerpt


async def test_instructions_warn_against_reading_dotfiles_in_headless_mode(store, project):
    cfg, orch = make(store)
    await orch.start()
    plan = Plan.model_validate({
        "mode": "planned",
        "tasks": [{"id": "safe-read", "title": "Safe read", "description": "implement change", "write_scope": ["src/**"]}],
    })
    submit_plan(store, cfg, project, "dotfile guard", plan)
    seen = []
    orig = MockProvider.execute

    async def spy(self, req):
        seen.append(req.instructions)
        async for ev in orig(self, req):
            yield ev

    MockProvider.execute = spy
    try:
        await orch.run_until_idle()
    finally:
        MockProvider.execute = orig
    assert len(seen) == 1
    assert ".git" in seen[0] and ".npmrc" in seen[0] and ".env" in seen[0]
    assert "non-interactive" in seen[0]
    assert "BypassSandbox: true" in seen[0] and "pnpm install" in seen[0]


def test_planner_prompt_requires_install_in_fresh_worktrees():
    from hybriddev.orchestration.planner import PROMPT

    assert "fresh isolated Git worktree" in PROMPT
    assert '["pnpm","install","--frozen-lockfile"]' in PROMPT
