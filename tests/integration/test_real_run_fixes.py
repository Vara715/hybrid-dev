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
