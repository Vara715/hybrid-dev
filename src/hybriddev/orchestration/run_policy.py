"""Combine the submitted run settings with the scheduler's current host limits."""
from __future__ import annotations

import json

from hybriddev.config.settings import Config, ProviderCfg
from hybriddev.storage.db import Store


def save_settings(store: Store, run_id: str, cfg: Config) -> None:
    settings = cfg.model_dump(include={"execution", "review", "optimization", "routing"})
    profile = cfg.verification.default_profile
    settings["verification"] = {"baseline": cfg.verification.baseline, "isolation": cfg.verification.isolation, "default_profile": profile,
                                "profiles": {profile: cfg.verification.profiles[profile]} if profile else {}}
    store.meta_set(f"settings/{run_id}", json.dumps(settings))


def effective_config(store: Store, run_id: str, spec: dict, host: Config) -> Config:
    raw = store.meta_get(f"settings/{run_id}")
    cfg = Config.model_validate_json(raw) if raw else host
    return constrain_settings(cfg, host, spec.get("provider_policy"))


def constrain_settings(cfg: Config, host: Config, submitted: dict | None) -> Config:
    """Apply current host ceilings to an independent copy of submitted settings."""
    cfg = cfg.model_copy(deep=True)
    cfg.optimization.learning_enabled &= host.optimization.learning_enabled
    for name in ("max_parallel_tasks", "max_active_projects", "task_timeout_seconds", "verify_timeout_seconds"):
        setattr(cfg.execution, name, min(getattr(cfg.execution, name), getattr(host.execution, name)))
    if host.verification.isolation == "bubblewrap":
        cfg.verification.isolation = "bubblewrap"
    cfg.providers = {}
    for name, current in host.providers.items():
        if submitted is not None and name not in submitted:
            continue
        provider = current.model_copy(deep=True)
        if submitted is not None:
            original = ProviderCfg.model_validate(submitted[name])
            provider.max_concurrency = min(current.max_concurrency, original.max_concurrency)
            limits = [n for n in (current.max_calls_24h, original.max_calls_24h) if n is not None]
            provider.max_calls_24h = min(limits, default=None)
            provider.roles = [role for role in original.roles if role in current.roles]
            provider.enabled &= original.enabled and bool(provider.roles)
            provider.quota_cost = original.quota_cost
            provider.preferred_model = original.preferred_model
            provider.reasoning_effort = original.reasoning_effort
            provider.agent = original.agent
            provider.role_agents = dict(original.role_agents)
            provider.role_models = dict(original.role_models)
        cfg.providers[name] = provider
    return cfg
