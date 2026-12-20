from hybriddev.config.settings import load_config
from hybriddev.orchestration.router import Router
from hybriddev.providers.base import Capabilities
from hybriddev.quota.manager import QuotaManager


def _caps():
    auto = Capabilities(installed=True, execution="automated", authenticated=True)
    return {"codex": auto, "antigravity": auto}


def test_testing_tasks_route_to_antigravity_even_when_high_complexity(store):
    cfg = load_config(overrides={"providers": {"codex": {"enabled": True}, "antigravity": {"enabled": True}}})
    router = Router(cfg, store, QuotaManager(store))
    caps = _caps()

    for cat in ("testing", "test", "tests", "qa"):
        d = router.route({"category": cat, "complexity": "high", "risk": "high"}, caps, {}, "balanced")
        assert d.provider == "antigravity", d.explanation

    dev_high = router.route({"category": "implementation", "complexity": "high", "risk": "medium"}, caps, {}, "balanced")
    assert dev_high.provider == "codex", dev_high.explanation

    # When antigravity is busy, testing waits instead of spilling onto codex
    waiting = router.route({"category": "testing", "complexity": "low", "risk": "low"}, caps, {"antigravity": 2}, "balanced")
    assert waiting.provider is None and waiting.wait == "capacity"

    # Explicit per-task override still wins
    override = router.route(
        {"category": "testing", "complexity": "low", "risk": "low", "preferred_provider": "codex"},
        caps, {}, "balanced",
    )
    assert override.provider == "codex"

    # Escalation (antigravity excluded) falls back cleanly
    escalated = router.route(
        {"category": "testing", "complexity": "low", "risk": "low"},
        caps, {}, "balanced", exclude={"antigravity"},
    )
    assert escalated.provider == "codex"

    # Run snapshot policy without antigravity does not deadlock
    pol_d = router.route(
        {"category": "testing", "complexity": "low", "risk": "low", "provider_policy": {"codex": {"executable": "codex", "preferred_model": None, "reasoning_effort": None, "max_concurrency": 1}}},
        caps, {}, "balanced",
    )
    assert pol_d.provider == "codex"


def test_testing_falls_back_when_antigravity_disabled(store):
    cfg = load_config(overrides={"providers": {"codex": {"enabled": False}, "antigravity": {"enabled": False}, "mock": {"enabled": True}}})
    router = Router(cfg, store, QuotaManager(store))
    caps = {"mock": Capabilities(installed=True, execution="automated", authenticated=True)}
    d = router.route({"category": "testing", "complexity": "low", "risk": "low"}, caps, {}, "balanced")
    assert d.provider == "mock"
