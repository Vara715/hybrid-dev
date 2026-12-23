"""Deterministic, explainable routing: hard eligibility first, then a weighted suitability score."""
from __future__ import annotations

from dataclasses import dataclass, field

from hybriddev.analytics import stats
from hybriddev.config.settings import Config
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


@dataclass
class Decision:
    provider: str | None
    score: float = 0.0
    explanation: list[str] = field(default_factory=list)
    wait: str | None = None  # None | "quota" | "capacity" | "none_eligible" | "manual"
    role: str = "worker"


class Router:
    def __init__(self, cfg: Config, store: Store, quota: QuotaManager):
        self.cfg, self.store, self.quota = cfg, store, quota

    def route(self, spec: dict, caps: dict[str, Capabilities], running: dict[str, int], profile: str,
              exclude: set[str] = frozenset(), strict_role: bool = False) -> Decision:  # type: ignore[assignment]
        why: list[str] = []
        cat = str(spec.get("category", "")).strip().lower()
        cat_key = "testing" if cat in ("test", "tests", "testing", "qa") else cat
        cat_provider = self.cfg.routing.category_providers.get(cat_key) if cat_key else None
        critical = spec["complexity"] == "high" or spec["risk"] == "high"
        want = spec.get("role") or ("lead" if critical else "worker")
        pinned = spec.get("preferred_provider")
        if not pinned and cat_provider and want != "reviewer":
            cpcfg = self.cfg.providers.get(cat_provider)
            ccaps = caps.get(cat_provider)
            policy = spec.get("provider_policy")
            if (
                cpcfg is not None
                and cpcfg.enabled
                and ccaps is not None
                and (ccaps.installed or ccaps.execution == "manual_handoff")
                and ccaps.execution != "unavailable"
                and (policy is None or cat_provider in policy)
                and cat_provider not in exclude
            ):
                pinned = cat_provider
                if not spec.get("role"):
                    want = "worker"
                    critical = False
                why.append(f"category={cat or cat_key} pinned to {cat_provider}")
        if profile == "manual" and not pinned:
            return Decision(None, wait="manual", role=want, explanation=["profile=manual: task needs an explicit provider assignment"])

        eligible: list[tuple[str, float, list[str]]] = []
        blocked_by_quota = blocked_by_capacity = False
        for name, pcfg in self.cfg.providers.items():
            c = caps.get(name)
            if not pcfg.enabled or c is None or not c.installed and c.execution != "manual_handoff":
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
            if pcfg.max_calls_24h is not None and self.quota.calls_in_window(name) >= pcfg.max_calls_24h:
                blocked_by_quota = True
                why.append(f"{name}: local 24-hour call budget reached")
                continue
            if not self.quota.available(name):
                blocked_by_quota = True
                why.append(f"{name}: unavailable ({self.quota.reason.get(name)})")
                continue
            if running.get(name, 0) >= min(pcfg.max_concurrency, policy[name]["max_concurrency"] if policy else pcfg.max_concurrency):
                blocked_by_capacity = True
                why.append(f"{name}: at max concurrency {pcfg.max_concurrency}")
                continue
            w = WEIGHTS[profile] if profile != "manual" else WEIGHTS["balanced"]
            cap = 1.0 if want in pcfg.roles else (0.6 if want == "worker" else 0.3)
            if c.execution == "manual_handoff":
                cap *= 0.5
            hist, n = stats.success_rate(self.store, name, spec["category"]) if self.cfg.optimization.learning_enabled else (0.5, 0)
            load = running.get(name, 0) / pcfg.max_concurrency
            cost_pen = pcfg.quota_cost * (0.5 if spec["complexity"] == "low" else 0.2 if spec["complexity"] == "medium" else 0.0)
            quota_score = max(0.0, 1.0 - 0.5 * load - cost_pen)
            avg = stats.avg_duration(self.store, name, spec["category"]) if self.cfg.optimization.learning_enabled else None
            lat = 0.5 if avg is None else 1.0 / (1.0 + avg / 60.0)
            pref_name = self.cfg.routing.preferred_lead if want == "lead" else self.cfg.routing.preferred_worker
            pref = 1.0 if name == pref_name else 0.0
            score = w[0] * cap + w[1] * hist + w[2] * quota_score + w[3] * lat + w[4] * pref
            eligible.append((name, score, [f"{name}: capability={cap:.2f} history={hist:.2f}(n={n}) quota={quota_score:.2f} "
                                           f"latency={lat:.2f} preference={pref:.0f} -> score={score:.3f}"]))
        if not eligible:
            wait = "quota" if blocked_by_quota else "capacity" if blocked_by_capacity else "none_eligible"
            return Decision(None, wait=wait, role=want, explanation=why + [f"no eligible provider (wait={wait}); not downgrading silently"])
        eligible.sort(key=lambda e: (-e[1], e[0]))  # deterministic tie-break by name
        best = eligible[0]
        return Decision(best[0], best[1], why + [f"want role={want} critical={critical} profile={profile}"]
                        + [e[2][0] for e in eligible] + [f"selected {best[0]}"], role=want)
