import time

from hybriddev.config.settings import load_config
from hybriddev.model_registry.catalog import (
    get_model,
    latest_qualification,
    list_models,
    mark_rate_limited,
    model_success_rate,
    observe,
    record_qualification,
    reset_model_state,
    select_model,
    set_model_enabled,
    sync_discovery,
)
from hybriddev.providers.base import Capabilities


def _cfg(**overrides):
    base = {
        "providers": {
            "codex": {"enabled": False},
            "antigravity": {"enabled": False},
            "opencode": {"enabled": True, "requires_free_model": True, "tier": "free", "allow_experimental": False},
            "mock": {"enabled": False},
        }
    }
    from hybriddev.config.settings import _merge
    return load_config(overrides=_merge(base, overrides))


def _caps(models=None, details=None):
    models = models or ["opencode/free-a", "opencode/free-b", "opencode/paid", "opencode/unknown"]
    details = details if details is not None else {
        "opencode/free-a": {
            "pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "yes",
            "input_types": ["text", "image"], "context_limit": 128000,
        },
        "opencode/free-b": {
            "pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "no",
            "input_types": ["text"], "context_limit": 32000,
        },
        "opencode/paid": {
            "pricing_status": "verified_paid", "free": False, "tool_calling": "yes", "reasoning": "yes",
            "input_types": ["text"], "context_limit": 200000,
        },
        "opencode/unknown": {
            "pricing_status": "unknown", "free": False, "tool_calling": "unknown", "reasoning": "unknown",
            "input_types": ["text"], "context_limit": None,
        },
    }
    return Capabilities(installed=True, execution="automated", authenticated=True, models=models, model_details=details)


def _spec(**extra):
    return {"category": "implementation", "complexity": "low", "risk": "low", **extra}


def test_sync_discovery_qualification_and_zero_paid_eligibility(store):
    cfg = _cfg(providers={"opencode": {"preferred_models": ["opencode/free-a"]}})
    caps = _caps()
    assert sync_discovery(store, cfg, {"opencode": caps}, now=10) == 4
    rows = {r["model"]: r for r in list_models(store, "opencode")}
    assert rows["opencode/free-a"]["pricing_status"] == "verified_free" and rows["opencode/free-a"]["free"]
    assert rows["opencode/paid"]["pricing_status"] == "verified_paid" and not rows["opencode/paid"]["free"]
    assert any("pricing unverified" in note for note in rows["opencode/unknown"]["notes"])
    assert all(r["qualified"] is False and r["experimental"] is True for r in rows.values())

    # Unqualified experimental models are not eligible for automatic routing.
    model, reason = select_model(store, cfg, "opencode", caps, "worker", _spec())
    assert model is None and "experimental" in reason

    record_qualification(store, "opencode", "opencode/free-a", "standard", "v1", True, 1.0, {"ok": True}, 1, 2)
    record_qualification(store, "opencode", "opencode/free-b", "standard", "v1", False, 0.25, {"ok": False}, 1, 2)
    assert get_model(store, "opencode", "opencode/free-a")["qualified"] is True
    assert get_model(store, "opencode", "opencode/free-b")["experimental"] is True
    assert latest_qualification(store, "opencode", "opencode/free-a")["passed"] is True
    assert latest_qualification(store, "opencode", "opencode/free-b")["passed"] is False
    assert [r["model"] for r in list_models(store, "opencode", qualified=True)] == ["opencode/free-a"]

    model, reason = select_model(store, cfg, "opencode", caps, "worker", _spec())
    assert model == "opencode/free-a" and "configured" not in reason

    # Paid models need both an explicit paid budget override and qualification.
    record_qualification(store, "opencode", "opencode/paid", "standard", "v1", True, 1.0, {}, 1, 2)
    paid_cfg = _cfg(providers={"opencode": {"preferred_models": ["opencode/paid"]}})
    assert select_model(store, paid_cfg, "opencode", caps, "worker", _spec())[0] == "opencode/free-a"
    model, reason = select_model(store, paid_cfg, "opencode", caps, "worker", _spec(), exclude_models=frozenset({"opencode/free-a"}))
    assert model is None and "pricing verified_paid" in reason
    paid_allowed = _cfg(budget={"additional_paid_usage": True}, providers={"opencode": {"preferred_models": ["opencode/paid"]}})
    assert select_model(store, paid_allowed, "opencode", caps, "worker", _spec())[0] == "opencode/paid"

    # Unknown pricing stays excluded from automatic routing even with a paid override.
    record_qualification(store, "opencode", "opencode/unknown", "standard", "v1", True, 1.0, {}, 1, 2)
    model, reason = select_model(store, paid_allowed, "opencode", caps, "worker", _spec(),
                                 exclude_models=frozenset({"opencode/free-a", "opencode/paid"}))
    assert model is None and "pricing unknown" in reason

    # Syncing metadata refreshes availability without losing operator and qualification state.
    set_model_enabled(store, "opencode", "opencode/free-a", False)
    updated = _caps(models=["opencode/free-a", "opencode/free-b", "opencode/unknown"], details={
        "opencode/free-a": {"pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "yes", "input_types": ["text", "image"], "context_limit": 128000},
        "opencode/free-b": {"pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "no", "input_types": ["text"], "context_limit": 32000},
        "opencode/unknown": {"pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "yes", "input_types": ["text"], "context_limit": 64000},
    })
    sync_discovery(store, cfg, {"opencode": updated}, now=20)
    free_a = get_model(store, "opencode", "opencode/free-a")
    assert free_a["enabled"] is False and free_a["qualified"] is True
    assert get_model(store, "opencode", "opencode/paid")["catalogued"] is False
    assert not any("pricing unverified" in note for note in get_model(store, "opencode", "opencode/unknown")["notes"])
    set_model_enabled(store, "opencode", "opencode/free-a", True)
    assert select_model(store, cfg, "opencode", updated, "worker", _spec())[0] == "opencode/free-a"


def test_model_capability_exclusions_rate_limits_and_cooldown_fallback(store):
    cfg = _cfg(providers={"opencode": {"preferred_models": ["opencode/free-a", "opencode/free-b"], "allow_experimental": True}})
    caps = _caps()
    sync_discovery(store, cfg, {"opencode": caps})
    record_qualification(store, "opencode", "opencode/free-a", "standard", "v1", True, 1.0, {}, 1, 2)
    record_qualification(store, "opencode", "opencode/free-b", "standard", "v1", True, 1.0, {}, 1, 2)

    assert select_model(store, cfg, "opencode", caps, "worker", _spec(requires=["vision"]))[0] == "opencode/free-a"
    assert select_model(store, cfg, "opencode", caps, "worker", _spec(requires=["tools"]))[0] == "opencode/free-a"
    assert select_model(store, cfg, "opencode", caps, "worker", _spec(requires=["long_context"], estimated_context_tokens=100000))[0] == "opencode/free-a"
    model, reason = select_model(store, cfg, "opencode", caps, "worker", _spec(estimated_context_tokens=999999))
    assert model is None and "context requirement" in reason

    # Only free-b remains: vision, reasoning and large context requirements are rejected.
    set_model_enabled(store, "opencode", "opencode/free-a", False)
    assert select_model(store, cfg, "opencode", caps, "worker", _spec())[0] == "opencode/free-b"
    assert "lacks verified image input" in select_model(store, cfg, "opencode", caps, "worker", _spec(requires=["vision"]))[1]
    assert "lacks verified reasoning" in select_model(store, cfg, "opencode", caps, "worker", _spec(requires=["reasoning"]))[1]
    assert "context requirement exceeds" in select_model(store, cfg, "opencode", caps, "worker", _spec(estimated_context_tokens=50000))[1]
    set_model_enabled(store, "opencode", "opencode/free-a", True)

    model, reason = select_model(store, cfg, "opencode", caps, "worker", _spec(), exclude_models=frozenset({"opencode/free-a"}))
    assert model == "opencode/free-b" and "excluded" in reason
    future = time.time() + 600
    mark_rate_limited(store, "opencode", "opencode/free-b", future)
    assert "temporarily rate limited" in select_model(store, cfg, "opencode", caps, "worker", _spec(), exclude_models=frozenset({"opencode/free-a"}))[1]
    assert select_model(store, cfg, "opencode", caps, "worker", _spec())[0] == "opencode/free-a"

    # An explicitly configured default also falls back to another qualified model when rate limited.
    explicit_cfg = _cfg(providers={"opencode": {"preferred_model": "opencode/free-b", "allow_experimental": True}})
    mark_rate_limited(store, "opencode", "opencode/free-b", future)
    assert select_model(store, explicit_cfg, "opencode", caps, "worker", _spec())[0] == "opencode/free-a"


def test_observed_performance_and_reset(store):
    cfg = _cfg(providers={"opencode": {"preferred_models": ["opencode/free-a"]}})
    caps = _caps()
    sync_discovery(store, cfg, {"opencode": caps})
    record_qualification(store, "opencode", "opencode/free-a", "standard", "v1", True, 1.0, {}, 1, 2)
    observe(store, "opencode", "opencode/free-a", "implementation", True, 10.0, now=100)
    rec = get_model(store, "opencode", "opencode/free-a")
    assert rec["reliability"] is not None and rec["task_performance"]["implementation"] > 0.5
    assert rec["avg_duration"] == 10.0 and rec["last_success"] == 100 and rec["last_failure"] is None
    rate, n = model_success_rate(store, "opencode", "opencode/free-a", "implementation")
    assert n == 1 and rate > 0.5
    observe(store, "opencode", "opencode/free-a", "implementation", False, 20.0, now=110)
    rec = get_model(store, "opencode", "opencode/free-a")
    assert rec["last_failure"] == 110 and rec["last_success"] == 100
    mark_rate_limited(store, "opencode", "opencode/free-a", time.time() + 300)

    reset_model_state(store, "opencode", "opencode/free-a")
    rec = get_model(store, "opencode", "opencode/free-a")
    assert rec["rate_limited_until"] is None and rec["reliability"] is not None
    assert model_success_rate(store, "opencode", "opencode/free-a", "implementation")[1] == 2

    mark_rate_limited(store, "opencode", "opencode/free-a", time.time() + 300)
    reset_model_state(store, "opencode", "opencode/free-a", stats=True)
    rec = get_model(store, "opencode", "opencode/free-a")
    assert rec["rate_limited_until"] is None and rec["reliability"] is None
    assert rec["task_performance"] == {} and rec["last_success"] is None and rec["last_failure"] is None
    assert store.q("SELECT * FROM model_stats") == []
    assert rec["qualified"] is True
