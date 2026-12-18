"""Global quota/availability tracking with bounded backoff and circuit breaking.

Everything here is a LOCAL scheduling signal. We never claim provider-confirmed remaining credits or
reset times unless a provider adapter reports them (none currently do)."""
from __future__ import annotations

import math
import time

from hybriddev.security.policy import redact
from hybriddev.storage.db import Store

BACKOFF = [60, 300, 900, 1800, 3600]  # bounded: never longer than 1h between probes


class QuotaManager:
    def __init__(self, store: Store, clock=time.time):
        self.store, self.clock = store, clock
        self.until: dict[str, float] = {}
        self.reason: dict[str, str] = {}
        self.strikes: dict[str, int] = {}

    def available(self, provider: str) -> bool:
        return self.clock() >= self.until.get(provider, 0)

    def _strike(self, provider: str, kind: str, detail: str, seconds: float | None) -> float:
        n = self.strikes[provider] = self.strikes.get(provider, 0) + 1
        wait = BACKOFF[min(n - 1, len(BACKOFF) - 1)]
        if seconds is not None and math.isfinite(seconds) and seconds > 0:
            # A provider-specified minimum delay takes precedence over local estimates.
            wait = seconds
        self.until[provider] = self.clock() + wait
        self.reason[provider] = kind
        with self.store.tx() as c:
            c.execute("INSERT INTO quota_obs(provider,kind,detail,until,ts) VALUES(?,?,?,?,?)",
                      (provider, kind, redact(detail)[:500], self.until[provider], self.clock()))
        return wait

    def rate_limited(self, provider: str, retry_after: float | None = None, detail: str = "") -> float:
        return self._strike(provider, "rate_limited", detail, retry_after)

    def exhausted(self, provider: str, detail: str = "") -> float:
        return self._strike(provider, "quota_exhausted", detail, None)

    def auth_required(self, provider: str, detail: str = "") -> None:
        self.until[provider] = float("inf")  # no retry until a human re-authenticates
        self.reason[provider] = "auth_required"
        with self.store.tx() as c:
            c.execute("INSERT INTO quota_obs(provider,kind,detail,until,ts) VALUES(?,?,?,?,?)",
                      (provider, "auth_required", redact(detail)[:500], None, self.clock()))

    def success(self, provider: str) -> None:
        self.strikes[provider] = 0

    def reset(self, provider: str) -> None:
        self.until.pop(provider, None)
        self.reason.pop(provider, None)
        self.strikes[provider] = 0

    def sync(self) -> None:
        """Adopt persisted observations: cooldowns survive daemon restarts, and a `reset` row written by the CLI/API
        (after you re-authenticate or decide to retry) clears local state."""
        now = self.clock()
        for r in self.store.q("SELECT provider, kind, until, MAX(id) FROM quota_obs GROUP BY provider"):
            p = r["provider"]
            if r["kind"] == "reset":
                if p in self.until:
                    self.reset(p)
            elif r["kind"] == "auth_required":
                self.until[p], self.reason[p] = float("inf"), "auth_required"
            elif r["until"] and r["until"] > now and self.until.get(p, 0) < r["until"]:
                self.until[p], self.reason[p] = r["until"], r["kind"]

    def request_reset(self, provider: str) -> None:
        """Process-safe reset: persisted, picked up by the scheduler's next tick."""
        with self.store.tx() as c:
            c.execute("INSERT INTO quota_obs(provider,kind,detail,until,ts) VALUES(?,?,?,?,?)", (provider, "reset", "manual reset by user", None, self.clock()))
        self.store.audit("user", "quota.reset", provider)

    def snapshot(self) -> dict[str, dict]:
        out = {}
        for p in set(self.until) | set(self.reason):
            u = self.until.get(p, 0)
            out[p] = {"available": self.available(p), "reason": self.reason.get(p),
                      "retry_after_local_estimate": None if u == float("inf") else u,
                      "confirmed_by_provider": False}
        return out

    def calls_in_window(self, provider: str) -> int:
        return self.store.one("SELECT COUNT(*) n FROM provider_calls WHERE provider=? AND started>?",
                              (provider, self.clock() - 86400))["n"]

    def reserve_call(self, provider: str, limit: int | None, role: str, task_id: str) -> bool:
        """Serialize the budget check and increment across planner, worker and reviewer processes."""
        with self.store.tx() as c:
            if limit is not None and self.calls_in_window(provider) >= limit:
                return False
            c.execute("INSERT INTO provider_calls(provider,role,task_id,started) VALUES(?,?,?,?)",
                      (provider, role, task_id, self.clock()))
            return True


    def budgets(self, cfg) -> dict[str, dict]:
        return {name: {"calls_last_24h": self.calls_in_window(name), "max_calls_24h": provider.max_calls_24h}
                for name, provider in cfg.providers.items() if provider.enabled}
