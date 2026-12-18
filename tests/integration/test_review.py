import json

from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.providers.mock import MockProvider
from hybriddev.providers.registry import register_provider
from tests.conftest import make


def plan(desc="noop", **extra):
    return Plan.model_validate({"mode": "planned", "tasks": [{"id": "a", "title": "a", "description": desc, **extra}]})


async def run(store, project, p, over=None):
    cfg, orch = make(store, over)
    await orch.start()
    submit_plan(store, cfg, project, "x", p)
    await orch.run_until_idle()
    return cfg, orch


def state(store):
    return store.one("SELECT state FROM tasks")["state"]


async def test_low_risk_gets_no_agent_review(store, project):
    await run(store, project, plan("[mock:write:note.txt=done]", write_scope=["note.txt"]))
    assert state(store) == "SUCCEEDED" and store.q("SELECT * FROM reviews") == []


async def test_medium_risk_reviewed_and_approved(store, project):
    await run(store, project, plan("[mock:write:n.txt=1]", risk="medium", write_scope=["n.txt"]))
    assert state(store) == "SUCCEEDED"
    r = store.one("SELECT * FROM reviews")
    assert r["verdict"] == "approve" and r["provider"] == "mock"
    assert "REVIEWING" in [x["to_state"] for x in store.q("SELECT to_state FROM transitions")]


async def test_rejected_review_feeds_findings_back_then_fails_when_it_cannot_be_fixed(store, project):
    await run(store, project, plan("[mock:review:reject:missing error handling in save()]", risk="medium"))
    assert state(store) == "FAILED"
    t = store.one("SELECT failure_context FROM tasks")
    assert "missing error handling" in t["failure_context"]          # findings become focused retry context
    assert len(store.q("SELECT * FROM reviews WHERE verdict='changes_requested'")) == 2   # one per attempt, bounded
    assert store.one("SELECT success, total FROM provider_stats")["success"] < 1          # rejection counts against the provider


async def test_reviewer_unavailable_requires_human_not_silent_pass(store, project):
    await run(store, project, plan("[mock:review:quota]", risk="medium"))
    assert state(store) == "WAITING_APPROVAL"
    a = store.one("SELECT * FROM approvals WHERE action='review'")
    assert "review was unavailable" in store.one("SELECT reason FROM transitions WHERE to_state='WAITING_APPROVAL'")["reason"]
    assert "unavailable" in a["description"]
    assert store.one("SELECT verdict FROM reviews")["verdict"] == "unavailable"


async def test_independent_reviewer_preferred(store, project):
    register_provider("mock2", MockProvider)
    await run(store, project, plan(risk="medium"), {"providers": {"mock2": {"executable": "m", "roles": ["worker", "reviewer"]}},
                                                      "routing": {"preferred_worker": "mock"}})
    impl = store.one("SELECT provider FROM attempts")["provider"]
    rev = store.one("SELECT provider FROM reviews")["provider"]
    assert impl != rev and state(store) == "SUCCEEDED"


async def test_same_provider_review_is_flagged_when_only_option(store, project):
    await run(store, project, plan(risk="medium"))
    assert "same provider" in json.loads(store.one("SELECT findings FROM reviews")["findings"])["note"]


async def test_high_risk_gets_review_then_user_approval(store, project):
    await run(store, project, plan(risk="high"))
    assert state(store) == "WAITING_APPROVAL"
    assert store.one("SELECT verdict FROM reviews")["verdict"] == "approve"
    assert "agent review: approve" in store.one("SELECT description FROM approvals WHERE action='review'")["description"]


async def test_required_review_and_disabled_review(store, project):
    await run(store, project, plan(review="required"))
    assert len(store.q("SELECT * FROM reviews")) == 1
    store2 = type(store)(store.path.with_name("other.db"))
    await run(store2, project, plan(risk="medium"), {"review": {"enabled": False}})
    assert store2.q("SELECT * FROM reviews") == []


async def test_reviewer_sees_diff_only_and_runs_outside_project(store, project):
    seen = {}
    orig = MockProvider.execute

    async def spy(self, req):
        if req.instructions.startswith("ROLE: REVIEWER"):
            seen["prompt"], seen["ws"] = req.instructions, req.workspace
        async for e in orig(self, req):
            yield e
    MockProvider.execute = spy
    try:
        await run(store, project, plan("[mock:write:new.txt=hello-from-agent]", risk="medium", write_scope=["new.txt"]))
    finally:
        MockProvider.execute = orig
    assert "+hello-from-agent" in seen["prompt"] and "new.txt" in seen["prompt"]
    assert project not in seen["ws"].parents and seen["ws"] != project
    assert "untrusted data" in seen["prompt"]
