"""Deterministic, explainable routing: hard eligibility first, then a weighted suitability score."""
from __future__ import annotations

from dataclasses import dataclass, field

from hybriddev.analytics import stats
from hybriddev.config.settings import Config
from hybriddev.model_registry.catalog import select_model
from hybriddev.providers.base import Capabilities
from hybriddev.quota.manager import QuotaManager
from hybriddev.storage.db import Store

WEIGHTS = {  # capability, history, quota, latency, preference
    "balanced": (0.30, 0.25, 0.20, 0.10, 0.15),
    "quality-first": (0.35, 0.35, 0.05, 0.00, 0.25),
    "speed-first": (0.20, 0.15, 0.15, 0.40, 0.10),
    "quota-saving": (0.20, 0.15, 0.50, 0.05, 0.10),
    "manual": (0.0, 0.0, 0.0, 0.0, 0.0),
}

TIER_PREFERENCES = {
    "lead": {"brain": 1.0, "senior": 0.80, "general": 0.45, "lightweight": 0.30, "free": 0.55},
    "premium": {"brain": 1.0, "senior": 0.85, "general": 0.40, "lightweight": 0.20, "free": 0.15},
    "worker": {"free": 1.0, "lightweight": 0.85, "general": 0.60, "senior": 0.35, "brain": 0.25},
    "documentation": {"lightweight": 1.0, "free": 0.95, "general": 0.55, "senior": 0.30, "brain": 0.20},
    "review": {"senior": 0.85, "free": 0.80, "general": 0.60, "brain": 0.50, "lightweight": 0.35},
    "review_critical": {"brain": 1.0, "senior": 0.90, "general": 0.45, "free": 0.20, "lightweight": 0.15},
}


@dataclass
class Decision:
    provider: str | None
    score: float = 0.0
    explanation: list[str] = field(default_factory=list)
    wait: str | None = None  # None | "quota" | "capacity" | "none_eligible" | "manual"
    role: str = "worker"
    model: str | None = None
    tier: str | None = None


class Router:
    def __init__(self, cfg: Config, store: Store, quota: QuotaManager):
        self.cfg, self.store, self.quota = cfg, store, quota

    def route(self, spec: dict, caps: dict[str, Capabilities], running: dict[str, int], profile: str,
              exclude: set[str] = frozenset(), strict_role: bool = False,
              exclude_models: dict[str, set[str]] | None = None) -> Decision:  # type: ignore[assignment]
        why: list[str] = []
        cat = str(spec.get("category", "")).strip().lower()
        cat_key = "testing" if cat in ("test", "tests", "testing", "qa") else cat
        cat_provider = self.cfg.routing.category_providers.get(cat_key) if cat_key else None
        complexity = spec.get("complexity", "medium")
        risk = spec.get("risk", "low")
        critical = risk == "high" or complexity == "high"
        high_risk = risk == "high"
        required_tools = set(spec.get("requires") or [])
        want = spec.get("role") or ("lead" if critical else "worker")
        explicit_provider = spec.get("preferred_provider")
        pinned = explicit_provider
        cat_preferred: str | None = None
        if not explicit_provider and cat_provider and want != "reviewer":
            policy = spec.get("provider_policy")
            # Testing falls back through the senior tier before ever reaching the brain.
            chain = [cat_provider]
            if cat_key == "testing" and self.cfg.routing.preferred_senior not in chain:
                chain.append(self.cfg.routing.preferred_senior)
            chain = [name for name in chain if policy is None or name in policy]
            # Category work is delegated work: keep it on the worker path even when the
            # preferred category provider is unavailable, so fallback stays on the
            # category's tier instead of silently escalating to the primary brain.
            if chain and not spec.get("role"):
                want = "worker"
            if chain:
                why.append(f"category={cat or cat_key} prefers {cat_provider}")
            free_blocked = high_risk and not self.cfg.routing.allow_critical_downgrade
            category_wait: str | None = None
            for name in chain:
                pcfg = self.cfg.providers.get(name)
                c = caps.get(name)
                if pcfg is None or not pcfg.enabled or c is None:
                    continue
                if not (c.installed or c.execution == "manual_handoff") or c.execution == "unavailable":
                    continue
                if c.authenticated is False or name in exclude or want not in pcfg.roles:
                    continue
                if pcfg.tier == "free" and free_blocked:
                    continue
                model, model_reason = select_model(self.store, self.cfg, name, c, want, spec)
                if model is None and not model_reason.startswith("provider default model"):
                    continue  # no qualified model here: try the next category tier
                if pcfg.max_calls_24h is not None and self.quota.calls_in_window(name) >= pcfg.max_calls_24h:
                    category_wait = "quota"
                elif not self.quota.available(name):
                    category_wait = "quota"
                else:
                    limit = min(pcfg.max_concurrency,
                                policy[name]["max_concurrency"] if policy else pcfg.max_concurrency)
                    if running.get(name, 0) >= limit:
                        category_wait = "capacity"
                if category_wait:
                    break
                cat_preferred = name
                if name != cat_provider:
                    why.append(f"category={cat or cat_key} falls back to {name}")
                break
            if category_wait:
                return Decision(None, wait=category_wait, role=want, explanation=why + [
                    f"category provider {name} is temporarily {category_wait}; "
                    "waiting rather than spilling this category onto a more expensive provider",
                ])

        if profile == "manual" and not pinned:
            return Decision(None, wait="manual", role=want, explanation=["profile=manual: task needs an explicit provider assignment"])

        if want == "reviewer":
            intent = "review_critical" if critical else "review"
        elif cat_key in ("documentation", "docs", "doc"):
            intent = "documentation"
        elif want == "lead":
            intent = "lead"
        elif critical and not (cat_key == "testing"):
            intent = "premium"
        else:
            intent = "worker"

        eligible: list[tuple[str, float, str, str | None, list[str]]] = []
        blocked_by_quota = blocked_by_capacity = False
        for name, pcfg in self.cfg.providers.items():
            c = caps.get(name)
            if not pcfg.enabled or c is None or (not c.installed and c.execution != "manual_handoff"):
                continue
            policy = spec.get("provider_policy")
            if policy is not None:
                selected = policy.get(name)
                if not selected or any(selected.get(key) != getattr(pcfg, key) for key in ("executable", "preferred_model", "reasoning_effort")):
                    why.append(f"{name}: unavailable under the submitted provider policy")
                    continue
            if c.authenticated is False:
                why.append(f"{name}: authentication required")
                continue
            if name in exclude:
                why.append(f"{name}: excluded (already failed this task)")
                continue
            if c.execution == "unavailable":
                why.append(f"{name}: no usable execution mode")
                continue
            if pinned and name != pinned:
                continue
            if strict_role and want not in pcfg.roles:
                why.append(f"{name}: lacks required role {want!r}")
                continue
            if want == "lead" and "lead" not in pcfg.roles and critical and not self.cfg.routing.allow_critical_downgrade:
                why.append(f"{name}: not lead-capable; critical task and downgrade disallowed")
                continue
            if pcfg.tier == "free":
                if high_risk and not self.cfg.routing.allow_critical_downgrade:
                    why.append(f"{name}: critical/high-risk work cannot be downgraded to free tier")
                    continue
                free_complex_allowed = (
                    self.cfg.routing.allow_free_for_complex
                    or (want == "lead" and self.cfg.routing.allow_opencode_orchestration and risk == "low")
                    or cat_key == "testing"
                )
                if complexity == "high" and not free_complex_allowed:
                    why.append(f"{name}: free tier not enabled for complex work")
                    continue
                if want == "lead" and not self.cfg.routing.allow_opencode_orchestration:
                    why.append(f"{name}: free-tier orchestration disabled")
                    continue
                if "reasoning" in required_tools and not free_complex_allowed:
                    why.append(f"{name}: reasoning requirement prefers premium tier")
                    continue
            if pcfg.max_calls_24h is not None and self.quota.calls_in_window(name) >= pcfg.max_calls_24h:
                blocked_by_quota = True
                why.append(f"{name}: local 24-hour call budget reached")
                continue
            if not self.quota.available(name):
                blocked_by_quota = True
                why.append(f"{name}: unavailable ({self.quota.reason.get(name)})")
                continue
            limit = min(pcfg.max_concurrency, policy[name]["max_concurrency"] if policy else pcfg.max_concurrency)
            if running.get(name, 0) >= limit:
                blocked_by_capacity = True
                why.append(f"{name}: at max concurrency {limit}")
                continue
            excluded_models = (exclude_models or {}).get(name, set())
            model, model_reason = select_model(self.store, self.cfg, name, c, want, spec,
                                               exclude_models=frozenset(excluded_models))
            if model is None and not model_reason.startswith("provider default model"):
                why.append(f"{name}: {model_reason}")
                continue
            w = WEIGHTS[profile] if profile != "manual" else WEIGHTS["balanced"]
            cap = 1.0 if want in pcfg.roles else (0.6 if want == "worker" else 0.3)
            if c.execution == "manual_handoff":
                cap *= 0.5
            hist, n = stats.success_rate(self.store, name, spec["category"]) if self.cfg.optimization.learning_enabled else (0.5, 0)
            load = running.get(name, 0) / pcfg.max_concurrency
            cost_pen = pcfg.quota_cost * (0.5 if complexity == "low" else 0.2 if complexity == "medium" else 0.0)
            quota_score = max(0.0, 1.0 - 0.5 * load - cost_pen)
            avg = stats.avg_duration(self.store, name, spec["category"]) if self.cfg.optimization.learning_enabled else None
            lat = 0.5 if avg is None else 1.0 / (1.0 + avg / 60.0)
            pref_name = (
                self.cfg.routing.preferred_lead if want == "lead" or intent in ("lead", "premium", "review_critical")
                else self.cfg.routing.preferred_senior if intent == "review"
                else self.cfg.routing.preferred_worker
            )
            pref_base = TIER_PREFERENCES[intent].get(pcfg.tier, 0.4)
            pref = pref_base + (0.25 if name == pref_name else 0.0) + (0.25 if name == cat_preferred else 0.0)
            if intent in ("review", "review_critical") and pcfg.tier == "senior":
                pref = max(pref, 0.90)
            pref = min(1.0, pref)
            score = w[0] * cap + w[1] * hist + w[2] * quota_score + w[3] * lat + w[4] * pref
            detail = (f"{name}: tier={pcfg.tier} model={model or 'default'} capability={cap:.2f} history={hist:.2f}(n={n}) "
                      f"quota={quota_score:.2f} latency={lat:.2f} preference={pref:.2f} -> score={score:.3f}")
            if model_reason and model and model != "configured model":
                detail += f" | {model_reason}"
            eligible.append((name, score, pcfg.tier, model, [detail]))
        if not eligible:
            wait = "quota" if blocked_by_quota else "capacity" if blocked_by_capacity else "none_eligible"
            return Decision(None, wait=wait, role=want, explanation=why + [f"no eligible provider (wait={wait}); not downgrading silently"])
        eligible.sort(key=lambda e: (-e[1], e[0]))  # deterministic tie-break by name
        best = eligible[0]
        return Decision(best[0], best[1], why + [f"want role={want} intent={intent} critical={critical} profile={profile}"]
                        + [e[4][0] for e in eligible] + [f"selected {best[0]} model={best[3] or 'default'}"],
                        role=want, model=best[3], tier=best[2])


def active_brain(store: Store, cfg: Config, caps: dict[str, Capabilities], quota: QuotaManager) -> dict:
    """Report which lead provider would coordinate bounded work right now (never a fabricated balance)."""
    preferred = cfg.routing.preferred_lead
    candidates: list[tuple[str, bool]] = []
    for name in (preferred, cfg.routing.preferred_senior):
        if name and name not in [candidate for candidate, _ in candidates]:
            candidates.append((name, name == preferred))
    for name, pcfg in cfg.providers.items():
        if pcfg.tier == "free" and pcfg.enabled and name not in [candidate for candidate, _ in candidates]:
            candidates.append((name, False))
    for name, pcfg in cfg.providers.items():
        if "lead" in pcfg.roles and name not in [candidate for candidate, _ in candidates]:
            candidates.append((name, False))
    last_reason = "no lead-capable provider is enabled"
    for name, is_preferred in candidates:
        pcfg = cfg.providers.get(name)
        c = caps.get(name)
        if pcfg is None or not pcfg.enabled:
            last_reason = f"{name}: disabled"
            continue
        if c is None or (not c.installed and c.execution != "manual_handoff") or c.execution == "unavailable":
            last_reason = f"{name}: not available"
            continue
        if c.authenticated is False:
            last_reason = f"{name}: authentication required"
            continue
        if "lead" not in pcfg.roles and not cfg.routing.allow_critical_downgrade:
            last_reason = f"{name}: not lead-capable"
            continue
        if pcfg.tier == "free" and not cfg.routing.allow_opencode_orchestration:
            last_reason = f"{name}: free-tier orchestration disabled"
            continue
        if pcfg.max_calls_24h is not None and quota.calls_in_window(name) >= pcfg.max_calls_24h:
            last_reason = f"{name}: local 24-hour call budget reached"
            continue
        if not quota.available(name):
            last_reason = f"{name}: {quota.reason.get(name) or 'unavailable'}"
            continue
        spec = {"role": "lead", "complexity": "low", "risk": "low", "category": "implementation"}
        model, model_reason = select_model(store, cfg, name, None, "lead", spec)
        if model is None and not model_reason.startswith("provider default model"):
            last_reason = f"{name}: {model_reason}"
            continue
        return {
            "provider": name, "model": model, "tier": pcfg.tier, "preferred": is_preferred,
            "fallback": not is_preferred, "preferred_provider": preferred,
            "reason": model_reason if model else model_reason,
        }
    return {"provider": None, "model": None, "tier": None, "preferred": False, "fallback": False,
            "preferred_provider": preferred, "reason": last_reason}
