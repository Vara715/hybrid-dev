import json
import time

import pytest

from hybriddev.config.settings import load_config
from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.model_registry.catalog import (
    get_model,
    mark_rate_limited,
    record_qualification,
    sync_discovery,
)
from hybriddev.orchestration.router import Router, active_brain
from hybriddev.providers.base import Capabilities
from hybriddev.providers.mock import MockProvider
from hybriddev.providers.registry import register_provider
from hybriddev.quota.manager import QuotaManager
from tests.conftest import make

DETAILS = {
    "fake/alpha": {
        "pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "yes",
        "input_types": ["text", "image"], "context_limit": 128000,
    },
    "fake/beta": {
        "pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "yes",
        "input_types": ["text"], "context_limit": 64000,
    },
}


class ModelProvider(MockProvider):
    seen: list[tuple[str | None, str, str | None]] = []

    async def discover(self):
        return Capabilities(
            installed=True, version="fake-1", authenticated=True, execution="automated",
            structured_output="yes", streaming="yes", attachments="no",
            models=["fake/alpha", "fake/beta"], model_details=DETAILS,
            status="implemented", notes=["deterministic model-aware test provider"],
        )

    async def execute(self, req):
        ModelProvider.seen.append((req.model, req.instructions, req.role))
        async for event in super().execute(req):
            yield event


@pytest.fixture(autouse=True)
def clear_seen():
    ModelProvider.seen.clear()


def model_cfg(store, over=None):
    register_provider("modelfake", ModelProvider)
    base = {
        "providers": {
            "mock": {"enabled": False},
            "modelfake": {
                "enabled": True, "executable": "fake", "tier": "free", "requires_free_model": True,
                "roles": ["lead", "worker", "reviewer"], "max_concurrency": 2,
                "preferred_models": ["fake/alpha", "fake/beta"],
            },
        }
    }
    if over:
        from hybriddev.config.settings import _merge
        base = _merge(base, over)
    return make(store, base)


def plan(*tasks, mode="planned"):
    return Plan.model_validate({"mode": mode, "tasks": [
        {"id": t[0], "title": t[0], "description": t[1], **(t[2] if len(t) > 2 else {})} for t in tasks
    ]})


def qualify_both(store):
    record_qualification(store, "modelfake", "fake/alpha", "standard", "v1", True, 1.0, {}, 1, 2)
    record_qualification(store, "modelfake", "fake/beta", "standard", "v1", True, 1.0, {}, 1, 2)


async def test_router_prefers_qualified_free_model_and_falls_back_safely(store):
    cfg, orch = model_cfg(store, {"routing": {"preferred_worker": "modelfake"}})
    await orch.start()
    qualify_both(store)
    router = Router(cfg, store, orch.quota)
    spec = {"title": "x", "description": "x", "category": "implementation", "complexity": "medium", "risk": "medium"}

    d = router.route(spec, orch.caps, {}, "balanced")
    assert d.provider == "modelfake" and d.model == "fake/alpha"
    assert any("fake/alpha" in line for line in d.explanation)

    later = router.route(spec, orch.caps, {}, "balanced", exclude_models={"modelfake": {"fake/alpha"}})
    assert later.provider == "modelfake" and later.model == "fake/beta"
    assert any("excluded for independent review" in line for line in later.explanation)

    mark_rate_limited(store, "modelfake", "fake/beta", time.time() + 600)
    cooled = router.route(spec, orch.caps, {}, "balanced")
    assert cooled.provider == "modelfake" and cooled.model == "fake/alpha"


async def test_router_category_preference_is_soft_when_free_models_unqualified(store):
    from hybriddev.config.settings import _merge
    base = {
        "providers": {
            "mock": {"enabled": False},
            "codex": {"enabled": True},
            "antigravity": {"enabled": True},
            "opencode": {"enabled": True, "executable": "opencode", "tier": "free",
                         "requires_free_model": True},
        },
        "routing": {"preferred_worker": "opencode"},
    }
    cfg = load_config(overrides=_merge(base, {}))
    quota = QuotaManager(store)
    free_caps = Capabilities(installed=True, authenticated=True, execution="automated",
                             models=["opencode/unqualified"], model_details={
                                 "opencode/unqualified": {"pricing_status": "verified_free", "free": True,
                                                          "tool_calling": "yes", "reasoning": "yes",
                                                          "input_types": ["text"], "context_limit": 128000}
                             })
    caps = {
        "codex": Capabilities(installed=True, authenticated=True, execution="automated"),
        "antigravity": Capabilities(installed=True, authenticated=True, execution="automated"),
        "opencode": free_caps,
    }
    router = Router(cfg, store, quota)
    spec = {"title": "test", "description": "test", "category": "testing", "complexity": "low", "risk": "low"}
    d = router.route(spec, caps, {}, "balanced")
    assert d.provider in {"codex", "antigravity"} and d.model is None
    assert any("category=testing prefers opencode" in line for line in d.explanation)
    assert any("opencode" in line and "experimental" in line for line in d.explanation)


async def test_active_brain_reports_preferred_and_fallback_chain(store):
    cfg, orch = model_cfg(store, {
        "providers": {"modelfake": {"enabled": False}},
        "routing": {"preferred_lead": "codex", "preferred_senior": "antigravity",
                    "allow_opencode_orchestration": True},
    })
    # Replace the disabled provider list with one lead provider plus a qualified free provider.
    from hybriddev.config.settings import _merge
    base = {
        "providers": {
            "codex": {"enabled": True},
            "antigravity": {"enabled": True},
            "opencode": {"enabled": True, "executable": "opencode", "tier": "free",
                         "requires_free_model": True, "roles": ["lead", "worker", "reviewer"]},
            "mock": {"enabled": False}, "modelfake": {"enabled": True, "executable": "fake"},
        }
    }
    cfg = load_config(overrides=_merge(base, {}))
    quota = QuotaManager(store)
    caps = {
        "codex": Capabilities(installed=True, authenticated=True, execution="automated"),
        "antigravity": Capabilities(installed=True, authenticated=True, execution="automated"),
        "opencode": Capabilities(installed=True, authenticated=True, execution="automated", models=["opencode/free"],
                                 model_details={"opencode/free": DETAILS["fake/alpha"]}),
    }
    sync_discovery(store, cfg, {"opencode": caps["opencode"]})
    record_qualification(store, "opencode", "opencode/free", "standard", "v1", True, 1.0, {}, 1, 2)

    brain = active_brain(store, cfg, caps, quota)
    assert brain["provider"] == "codex" and brain["preferred"] is True and brain["fallback"] is False
    quota.rate_limited("codex", retry_after=60)
    brain = active_brain(store, cfg, caps, quota)
    assert brain["provider"] == "antigravity" and brain["fallback"] is True
    quota.rate_limited("antigravity", retry_after=60)
    brain = active_brain(store, cfg, caps, quota)
    assert brain["provider"] == "opencode" and brain["model"] == "opencode/free"
    assert brain["fallback"] is True and "codex" in brain["reason"] + brain["preferred_provider"]


async def test_routing_assigns_models_records_attempts_and_observes_success(store, project):
    cfg, orch = model_cfg(store)
    await orch.start()
    qualify_both(store)
    rid = submit_plan(store, cfg, project, "prompt",
                      plan(("a", "[mock:write:note.txt=ok]", {"write_scope": ["note.txt"]})))
    await orch.run_until_idle()
    task = store.one("SELECT * FROM tasks WHERE key='a'")
    assert task["state"] == "SUCCEEDED" and task["assigned_provider"] == "modelfake"
    assert task["assigned_model"] == "fake/alpha"
    assert store.one("SELECT model,outcome FROM attempts WHERE task_id=?", (task["id"],))["model"] == "fake/alpha"
    decision = store.one("SELECT provider,model,explanation FROM routing_decisions WHERE task_id=? ORDER BY id DESC", (task["id"],))
    assert decision["provider"] == "modelfake" and decision["model"] == "fake/alpha"
    assert "selected modelfake model=fake/alpha" in " ".join(json.loads(decision["explanation"]))
    rec = get_model(store, "modelfake", "fake/alpha")
    assert rec["last_success"] is not None and rec["reliability"] is not None
    assert rec["task_performance"]["implementation"] > 0.5
    assert store.one("SELECT n,success FROM model_stats WHERE provider='modelfake' AND model='fake/alpha'")["n"] == 1
    assert ModelProvider.seen and ModelProvider.seen[0][0] == "fake/alpha"
    assert store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"] in ("ACTIVE", "COMPLETED")


async def test_structured_handoff_is_persisted_and_supplied_on_retry(store, project):
    cfg, orch = model_cfg(store)
    await orch.start()
    qualify_both(store)
    submit_plan(store, cfg, project, "prompt",
                plan(("a", "[mock:failonce][mock:write:done.txt=ok]", {"write_scope": ["done.txt"]})))
    await orch.run_until_idle()
    task = store.one("SELECT * FROM tasks WHERE key='a'")
    assert task["state"] == "SUCCEEDED" and task["attempts"] == 2
    raw = store.meta_get(f"handoff/{task['id']}")
    handoff = json.loads(raw)
    assert handoff["task_id"] == task["id"] and handoff["failed_on"]["provider"] == "modelfake"
    assert handoff["failed_on"]["model"] == "fake/alpha"
    assert "simulated implementation failure" in handoff["failure"]
    assert handoff["recent_attempts"] and handoff["recent_attempts"][0]["outcome"] == "implementation"
    first, second = [text for _, text, _ in ModelProvider.seen]
    assert "Structured handoff" not in first
    assert "Structured handoff / previous attempt context" in second
    assert "simulated implementation failure" in second
    assert "verify existing work" in second


async def test_rate_limit_cools_model_and_next_tick_uses_other_qualified_model(store, project):
    cfg, orch = model_cfg(store, {"execution": {"max_attempts": 2}})
    await orch.start()
    qualify_both(store)
    submit_plan(store, cfg, project, "prompt", plan(("a", "[mock:rate:5]", {"write_scope": ["x.txt"]})))
    await orch.run_until_idle()
    task = store.one("SELECT * FROM tasks WHERE key='a'")
    assert task["state"] == "WAITING_QUOTA" and task["attempts"] == 0
    rows = [dict(r) for r in store.q("SELECT model,outcome FROM attempts WHERE task_id=? ORDER BY id", (task["id"],))]
    assert rows == [{"model": "fake/alpha", "outcome": "rate_limited"}]
    assert get_model(store, "modelfake", "fake/alpha")["rate_limited_until"] > time.time()
    assert not orch.quota.available("modelfake")

    orch.quota.request_reset("modelfake")
    await orch.run_until_idle()
    task = store.one("SELECT * FROM tasks WHERE key='a'")
    assert task["state"] == "WAITING_QUOTA" and task["attempts"] == 0
    rows = store.q("SELECT model,outcome FROM attempts WHERE task_id=? ORDER BY id", (task["id"],))
    assert [(r["model"], r["outcome"]) for r in rows] == [
        ("fake/alpha", "rate_limited"), ("fake/beta", "rate_limited"),
    ]
    assert get_model(store, "modelfake", "fake/beta")["rate_limited_until"] > time.time()
    decisions = [json.loads(r["explanation"]) for r in store.q(
        "SELECT explanation FROM routing_decisions WHERE task_id=? ORDER BY id", (task["id"],))]
    assert any("selected modelfake model=fake/alpha" in " ".join(x) for x in decisions)
    assert any("selected modelfake model=fake/beta" in " ".join(x) for x in decisions)


async def test_review_uses_different_model_when_only_same_provider_is_available(store, project):
    cfg, orch = model_cfg(store, {
        "review": {"min_risk": "medium"},
        "execution": {"max_attempts": 1},
    })
    await orch.start()
    qualify_both(store)
    spec = {"title": "review me", "description": "[mock:write:rev.txt=ok]", "write_scope": ["rev.txt"],
            "risk": "medium", "complexity": "medium", "category": "implementation"}
    submit_plan(store, cfg, project, "prompt", Plan.model_validate({"mode": "planned", "tasks": [{"id": "a", **spec}]}))
    await orch.run_until_idle()
    task = store.one("SELECT * FROM tasks WHERE key='a'")
    assert task["state"] == "SUCCEEDED" and task["assigned_model"] == "fake/alpha"
    review = store.one("SELECT * FROM reviews WHERE task_id=?", (task["id"],))
    assert review["provider"] == "modelfake" and review["verdict"] == "approve"
    assert not json.loads(review["findings"]).get("note")  # different model is sufficient independent review
    decisions = [r for r in store.q("SELECT model,explanation FROM routing_decisions WHERE task_id=? ORDER BY id", (task["id"],))]
    assert len(decisions) >= 2
    review_decision = next(r for r in decisions if "review:" in r["explanation"])
    assert review_decision["model"] == "fake/beta"
    assert "excluded for independent review" in review_decision["explanation"]
    assert [m for m, _, role in ModelProvider.seen if role == "reviewer"] == ["fake/beta"]


def test_adaptive_concurrency_limits(store, monkeypatch):
    cfg, orch = model_cfg(store, {
        "execution": {"max_parallel_tasks": 8, "adaptive_concurrency": True},
    })
    monkeypatch.setattr(orch, "_machine_headroom", lambda: (1000, 0.0, 8))
    assert orch._parallel_limit(cfg) == 1
    monkeypatch.setattr(orch, "_machine_headroom", lambda: (2500, 0.0, 8))
    assert orch._parallel_limit(cfg) == 2
    monkeypatch.setattr(orch, "_machine_headroom", lambda: (4000, 0.0, 8))
    assert orch._parallel_limit(cfg) == 3
    monkeypatch.setattr(orch, "_machine_headroom", lambda: (12000, 20.0, 8))
    assert orch._parallel_limit(cfg) == 4
    monkeypatch.setattr(orch, "_machine_headroom", lambda: (12000, 0.0, 8))
    assert orch._parallel_limit(cfg) == 6
    quiet, quiet_orch = model_cfg(store, {
        "execution": {"max_parallel_tasks": 8, "adaptive_concurrency": False},
    })
    assert quiet_orch._parallel_limit(quiet) == 8
