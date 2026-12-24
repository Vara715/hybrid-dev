from hybriddev.config.settings import load_config
from hybriddev.orchestration.router import Router
from hybriddev.providers.base import Capabilities
from hybriddev.quota.manager import QuotaManager


def _premium_caps():
    auto = Capabilities(installed=True, execution="automated", authenticated=True)
    return {"codex": auto, "antigravity": auto}


def _free_caps():
    auto = Capabilities(installed=True, execution="automated", authenticated=True)
    free = Capabilities(
        installed=True, execution="automated", authenticated=None,
        models=["opencode/free-alpha"],
        model_details={"opencode/free-alpha": {
            "pricing_status": "verified_free", "free": True, "tool_calling": "yes",
            "reasoning": "yes", "input_types": ["text", "image"], "context_limit": 128000,
        }},
    )
    return {"codex": auto, "antigravity": auto, "opencode": free}


def _qualified_free(store, cfg):
    from hybriddev.model_registry.catalog import record_qualification, sync_discovery
    sync_discovery(store, cfg, {"opencode": _free_caps()["opencode"]})
    record_qualification(store, "opencode", "opencode/free-alpha", "standard", "v1", True, 1.0, {}, 0, 0)


def test_testing_and_ordinary_work_prefer_qualified_opencode(store):
    cfg = load_config(overrides={"providers": {"codex": {"enabled": True}, "antigravity": {"enabled": True},
                                                "opencode": {"enabled": True}}})
    _qualified_free(store, cfg)
    router = Router(cfg, store, QuotaManager(store))
    caps = _free_caps()

    testing = router.route({"category": "testing", "complexity": "high", "risk": "low"}, caps, {}, "balanced")
    assert testing.provider == "opencode" and testing.model == "opencode/free-alpha", testing.explanation
    ordinary = router.route({"category": "implementation", "complexity": "medium", "risk": "low"}, caps, {}, "balanced")
    assert ordinary.provider == "opencode", ordinary.explanation

    high_risk_testing = router.route({"category": "testing", "complexity": "high", "risk": "high"}, caps, {}, "balanced")
    # Free models stay out of high-risk work; the category falls back to the senior tier, not the brain.
    assert high_risk_testing.provider == "antigravity", high_risk_testing.explanation
    dev_high = router.route({"category": "implementation", "complexity": "high", "risk": "medium"}, caps, {}, "balanced")
    assert dev_high.provider == "codex", dev_high.explanation

    explicit = router.route(
        {"category": "implementation", "complexity": "high", "risk": "medium", "preferred_provider": "opencode"},
        caps, {}, "balanced",
    )
    assert explicit.provider is None  # free tier is not silently used for complex work by default

    allowed_cfg = load_config(overrides={"providers": {"opencode": {"enabled": True}},
                                         "routing": {"allow_free_for_complex": True}})
    _qualified_free(store, allowed_cfg)
    allowed = Router(allowed_cfg, store, QuotaManager(store)).route(
        {"category": "implementation", "complexity": "high", "risk": "medium", "preferred_provider": "opencode"},
        caps, {}, "balanced",
    )
    assert allowed.provider == "opencode", allowed.explanation


def test_premium_fallbacks_and_explicit_override(store):
    cfg = load_config(overrides={"providers": {"codex": {"enabled": True}, "antigravity": {"enabled": True},
                                                "opencode": {"enabled": False}}})
    router = Router(cfg, store, QuotaManager(store))
    caps = _premium_caps()

    for cat in ("testing", "test", "tests", "qa"):
        d = router.route({"category": cat, "complexity": "high", "risk": "high"}, caps, {}, "balanced")
        assert d.provider == "antigravity", d.explanation
    waiting = router.route({"category": "testing", "complexity": "low", "risk": "low"}, caps, {"antigravity": 2}, "balanced")
    assert waiting.provider is None and waiting.wait == "capacity"
    testing = router.route({"category": "testing", "complexity": "low", "risk": "low"}, caps, {}, "balanced")
    assert testing.provider == "antigravity", testing.explanation
    dev_high = router.route({"category": "implementation", "complexity": "high", "risk": "medium"}, caps, {}, "balanced")
    assert dev_high.provider == "codex", dev_high.explanation
    override = router.route(
        {"category": "testing", "complexity": "low", "risk": "low", "preferred_provider": "codex"},
        caps, {}, "balanced",
    )
    assert override.provider == "codex"
    escalated = router.route(
        {"category": "testing", "complexity": "low", "risk": "low"},
        caps, {}, "balanced", exclude={"antigravity"},
    )
    assert escalated.provider == "codex"
    pol_d = router.route(
        {"category": "testing", "complexity": "low", "risk": "low", "provider_policy": {"codex": {"executable": "codex", "preferred_model": None, "reasoning_effort": None, "max_concurrency": 1}}},
        caps, {}, "balanced",
    )
    assert pol_d.provider == "codex"


def test_testing_falls_back_when_antigravity_disabled(store):
    cfg = load_config(overrides={"providers": {"codex": {"enabled": False}, "antigravity": {"enabled": False}, "opencode": {"enabled": False}, "mock": {"enabled": True}}})
    router = Router(cfg, store, QuotaManager(store))
    caps = {"mock": Capabilities(installed=True, execution="automated", authenticated=True)}
    d = router.route({"category": "testing", "complexity": "low", "risk": "low"}, caps, {}, "balanced")
    assert d.provider == "mock"


async def test_escalation_excludes_previous_provider_and_passes_write_scope(store, project):
    from hybriddev.core.models import Plan
    from hybriddev.core.service import submit_plan
    from hybriddev.orchestration.orchestrator import Orchestrator
    from hybriddev.providers.base import EventKind, ProviderEvent
    from hybriddev.providers.mock import MockProvider
    from hybriddev.providers.registry import Registry, register_provider

    register_provider("mock_b", MockProvider)
    cfg = load_config(overrides={
        "providers": {
            "codex": {"enabled": False},
            "antigravity": {"enabled": False},
            "opencode": {"enabled": False},
            "mock": {"enabled": True, "executable": "mock", "roles": ["worker"]},
            "mock_b": {"enabled": True, "executable": "mock_b", "roles": ["lead", "worker"]},
        },
        "routing": {"preferred_worker": "mock", "preferred_lead": "mock_b", "automatic_fallback": True},
        "execution": {"max_attempts": 2},
    })
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    plan = Plan.model_validate({
        "mode": "planned",
        "tasks": [{"id": "scoped", "title": "Scoped", "description": "do work", "write_scope": ["src/**"]}],
    })
    rid = submit_plan(store, cfg, project, "esc", plan)
    seen = []
    orig = MockProvider.execute

    async def spy(self, req):
        seen.append((self.name, req.instructions))
        yield ProviderEvent(kind=EventKind.STARTED)
        yield ProviderEvent(kind=EventKind.FAILED, text="synthetic failure")

    MockProvider.execute = spy
    try:
        await orch.run_until_idle()
    finally:
        MockProvider.execute = orig

    assert [name for name, _ in seen] == ["mock", "mock", "mock_b", "mock_b"]
    assert all("src/**" in instr and "DEVELOPMENT_PROMPT.md" in instr for _, instr in seen)
    assert store.one("SELECT state FROM tasks WHERE run_id=?", (rid,))["state"] == "FAILED"
