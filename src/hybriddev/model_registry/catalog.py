"""Persistent model catalogue, zero-paid eligibility and observed model performance."""
from __future__ import annotations

import json
import time
from typing import Any

from hybriddev.config.settings import Config, ProviderCfg
from hybriddev.providers.base import Capabilities
from hybriddev.storage.db import Store

PRICING_UNKNOWN = "unknown"
PRICING_FREE = "verified_free"
PRICING_PAID = "verified_paid"
VALID_PRICING = {PRICING_UNKNOWN, PRICING_FREE, PRICING_PAID}


def _json(value: str | None, default: Any) -> Any:
    try:
        parsed = json.loads(value) if value else default
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _record(row: Any) -> dict[str, Any]:
    data = dict(row)
    for key in ("catalogued", "available", "free", "qualified", "experimental", "enabled"):
        data[key] = bool(data.get(key))
    if data.get("auth_required") is not None:
        data["auth_required"] = bool(data["auth_required"])
    data["input_types"] = _json(data.get("input_types"), ["text"])
    data["task_performance"] = _json(data.get("task_performance"), {})
    data["notes"] = _json(data.get("notes"), [])
    return data


def _normalise_meta(meta: Any) -> dict[str, Any]:
    if not isinstance(meta, dict):
        return {}
    pricing = meta.get("pricing_status", PRICING_UNKNOWN)
    if pricing not in VALID_PRICING:
        pricing = PRICING_UNKNOWN
    inputs = [str(x) for x in meta.get("input_types", ["text"]) if isinstance(x, str)] or ["text"]
    return {
        "pricing_status": pricing,
        "free": bool(meta.get("free")) if pricing == PRICING_FREE else False,
        "tool_calling": meta.get("tool_calling") if meta.get("tool_calling") in ("yes", "no", "unknown") else "unknown",
        "reasoning": meta.get("reasoning") if meta.get("reasoning") in ("yes", "no", "unknown") else "unknown",
        "input_types": sorted(set(inputs)),
        "context_limit": meta.get("context_limit") if type(meta.get("context_limit")) is int and meta["context_limit"] > 0 else None,
        "provider_status": meta.get("provider_status") if isinstance(meta.get("provider_status"), str) else None,
        "name": meta.get("name") if isinstance(meta.get("name"), str) else None,
    }


def _model_meta(caps: Capabilities, model: str) -> dict[str, Any]:
    return _normalise_meta(caps.model_details.get(model))


def sync_discovery(store: Store, cfg: Config, caps_by_provider: dict[str, Capabilities], *, now: float | None = None) -> int:
    """Merge live discovery into the registry without discarding operator toggles or qualification state."""
    timestamp = time.time() if now is None else now
    changed = 0
    for provider, caps in caps_by_provider.items():
        pcfg = cfg.providers.get(provider)
        if pcfg is None:
            continue
        discovered = list(dict.fromkeys([*caps.models, *caps.model_details.keys()]))
        with store.tx() as c:
            existing = {r["model"]: r for r in c.execute("SELECT * FROM model_registry WHERE provider=?", (provider,)).fetchall()}
            seen: set[str] = set()
            for model in discovered:
                seen.add(model)
                meta = _model_meta(caps, model)
                prior = existing.get(model)
                provider_ready = bool(caps.installed and caps.execution != "unavailable" and caps.authenticated is not False)
                disabled_status = meta.get("provider_status") in ("disabled", "deprecated", "inactive")
                available = int(provider_ready and not disabled_status)
                auth_required = 1 if caps.authenticated is False else 0 if caps.authenticated is True else None
                if prior is None:
                    pricing = meta.get("pricing_status", PRICING_UNKNOWN)
                    free = int(meta.get("free") is True and pricing == PRICING_FREE)
                    notes = []
                    if pcfg.requires_free_model and pricing == PRICING_UNKNOWN:
                        notes.append("pricing unverified; excluded from zero-paid automatic routing")
                    c.execute(
                        "INSERT INTO model_registry(provider,model,catalogued,available,auth_required,pricing_status,free,"
                        "tool_calling,reasoning,input_types,context_limit,qualified,experimental,enabled,reliability,"
                        "task_performance,avg_duration,rate_limited_until,last_success,last_failure,privacy,notes,source,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            provider, model, 1, available, auth_required, pricing, free,
                            meta.get("tool_calling", "unknown"), meta.get("reasoning", "unknown"),
                            json.dumps(meta.get("input_types", ["text"])), meta.get("context_limit"),
                            0, 1, 1, None, "{}", None, None, None, None, "unknown", json.dumps(notes), "discovered", timestamp,
                        ),
                    )
                else:
                    pricing = meta.get("pricing_status", prior["pricing_status"])
                    if meta:
                        free = int(meta.get("free") is True and pricing == PRICING_FREE)
                    else:
                        free = int(prior["free"] and pricing == PRICING_FREE)
                    tool = meta.get("tool_calling", prior["tool_calling"]) if meta else prior["tool_calling"]
                    reasoning = meta.get("reasoning", prior["reasoning"]) if meta else prior["reasoning"]
                    input_types = json.dumps(meta.get("input_types", _json(prior["input_types"], ["text"]))) if meta else prior["input_types"]
                    context = meta.get("context_limit", prior["context_limit"]) if meta else prior["context_limit"]
                    notes = _json(prior["notes"], [])
                    warning = "pricing unverified; excluded from zero-paid automatic routing"
                    if pcfg.requires_free_model and pricing == PRICING_UNKNOWN:
                        if warning not in notes:
                            notes.append(warning)
                    elif warning in notes:
                        notes = [note for note in notes if note != warning]
                    c.execute(
                        "UPDATE model_registry SET catalogued=1,available=?,auth_required=?,pricing_status=?,free=?,"
                        "tool_calling=?,reasoning=?,input_types=?,context_limit=?,notes=?,updated_at=? "
                        "WHERE provider=? AND model=?",
                        (available, auth_required, pricing, free, tool, reasoning, input_types, context,
                         json.dumps(notes), timestamp, provider, model),
                    )
                changed += 1
            for model, prior in existing.items():
                if model not in seen and prior["catalogued"]:
                    c.execute("UPDATE model_registry SET catalogued=0,available=0,updated_at=? WHERE provider=? AND model=?",
                              (timestamp, provider, model))
                    changed += 1
            for model in pcfg.disabled_models:
                if model in seen:
                    c.execute("UPDATE model_registry SET enabled=0,updated_at=? WHERE provider=? AND model=?",
                              (timestamp, provider, model))
    return changed


def list_models(store: Store, provider: str | None = None, *, qualified: bool | None = None,
                experimental: bool | None = None, free: bool | None = None) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM model_registry WHERE 1=1", []
    if provider:
        sql += " AND provider=?"
        args.append(provider)
    rows = [_record(r) for r in store.q(sql + " ORDER BY provider, model", args)]
    if qualified is not None:
        rows = [r for r in rows if r["qualified"] is qualified]
    if experimental is not None:
        rows = [r for r in rows if r["experimental"] is experimental]
    if free is not None:
        rows = [r for r in rows if r["free"] is free]
    return rows


def get_model(store: Store, provider: str, model: str) -> dict[str, Any] | None:
    row = store.one("SELECT * FROM model_registry WHERE provider=? AND model=?", (provider, model))
    return _record(row) if row else None


def latest_qualification(store: Store, provider: str, model: str) -> dict[str, Any] | None:
    row = store.one("SELECT * FROM model_qualifications WHERE provider=? AND model=? ORDER BY id DESC LIMIT 1", (provider, model))
    if not row:
        return None
    data = dict(row)
    data["passed"] = bool(data["passed"])
    data["results"] = _json(data["results"], {})
    return data


def set_model_enabled(store: Store, provider: str, model: str, enabled: bool, *, actor: str = "user") -> dict[str, Any]:
    row = store.one("SELECT model FROM model_registry WHERE provider=? AND model=?", (provider, model))
    if not row:
        raise KeyError(f"unknown model {provider}/{model}")
    with store.tx() as c:
        c.execute("UPDATE model_registry SET enabled=?,updated_at=? WHERE provider=? AND model=?",
                  (int(enabled), time.time(), provider, model))
    store.audit(actor, "model.enable" if enabled else "model.disable", f"{provider}/{model}")
    record = get_model(store, provider, model)
    assert record is not None
    return record


def model_success_rate(store: Store, provider: str, model: str, category: str) -> tuple[float, int]:
    row = store.one("SELECT * FROM model_stats WHERE provider=? AND model=? AND category=?", (provider, model, category))
    if row is None:
        return 0.5, 0
    return (row["success"] + 1.0) / (row["total"] + 2.0), int(row["n"])


def observe(store: Store, provider: str, model: str | None, category: str, success: bool, duration: float, *,
            now: float | None = None) -> None:
    """Record a verified model outcome and refresh reliability/task-specific performance."""
    if not model:
        return
    timestamp = time.time() if now is None else now
    with store.tx() as c:
        row = c.execute("SELECT * FROM model_registry WHERE provider=? AND model=?", (provider, model)).fetchone()
        if row is None:
            return
        s = c.execute("SELECT * FROM model_stats WHERE provider=? AND model=? AND category=?", (provider, model, category)).fetchone()
        if s is None:
            total, succ, n, avg = 1.0, 1.0 if success else 0.0, 1, float(duration)
            c.execute("INSERT INTO model_stats VALUES(?,?,?,?,?,?,?)", (provider, model, category, succ, total, avg, n))
        else:
            total = s["total"] * 0.9 + 1.0
            succ = s["success"] * 0.9 + (1.0 if success else 0.0)
            n = int(s["n"]) + 1
            avg = (s["avg_duration"] or duration) * 0.7 + duration * 0.3
            c.execute("UPDATE model_stats SET success=?,total=?,avg_duration=?,n=? WHERE provider=? AND model=? AND category=?",
                      (succ, total, avg, n, provider, model, category))
        rate = (succ + 1.0) / (total + 2.0)
        performance = _json(row["task_performance"], {})
        performance[category] = round(rate, 4)
        reliability = row["reliability"] if row["reliability"] is not None else rate
        reliability = reliability * 0.7 + rate * 0.3 if n > 1 else rate
        avg_duration = (row["avg_duration"] * 0.7 + duration * 0.3) if row["avg_duration"] is not None else duration
        last_success = timestamp if success else row["last_success"]
        last_failure = timestamp if not success else row["last_failure"]
        cooldown = None if success else row["rate_limited_until"]
        c.execute(
            "UPDATE model_registry SET reliability=?,task_performance=?,avg_duration=?,last_success=?,last_failure=?,"
            "rate_limited_until=?,available=1,updated_at=? WHERE provider=? AND model=?",
            (reliability, json.dumps(performance), avg_duration, last_success, last_failure, cooldown, timestamp, provider, model),
        )


def mark_rate_limited(store: Store, provider: str, model: str | None, until: float, *, now: float | None = None) -> None:
    timestamp = time.time() if now is None else now
    with store.tx() as c:
        if model:
            c.execute("UPDATE model_registry SET rate_limited_until=?,updated_at=? WHERE provider=? AND model=?",
                      (until, timestamp, provider, model))
        else:
            c.execute("UPDATE model_registry SET rate_limited_until=?,updated_at=? WHERE provider=?", (until, timestamp, provider))


def record_qualification(store: Store, provider: str, model: str, suite: str, suite_version: str, passed: bool,
                         score: float, results: dict[str, Any], started: float, finished: float) -> None:
    with store.tx() as c:
        c.execute(
            "INSERT INTO model_qualifications(provider,model,suite,suite_version,passed,score,results,started,finished) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (provider, model, suite, suite_version, int(passed), score, json.dumps(results), started, finished),
        )
        c.execute("UPDATE model_registry SET qualified=?,experimental=?,updated_at=? WHERE provider=? AND model=?",
                  (int(passed), int(not passed), finished, provider, model))


def _eligible_record(rec: dict[str, Any], cfg: Config, pcfg: ProviderCfg, spec: dict, now: float,
                     allow_experimental: bool, *, explicit: bool = False) -> tuple[bool, str]:
    if not rec["enabled"]:
        return False, "disabled by operator"
    if rec["model"] in pcfg.disabled_models:
        return False, "disabled in provider configuration"
    if not rec["catalogued"] or not rec["available"]:
        return False, "not catalogued or available"
    strict_model = pcfg.requires_free_model or pcfg.tier == "free"
    if strict_model:
        if not cfg.budget.additional_paid_usage:
            if not (rec["free"] and rec["pricing_status"] == PRICING_FREE):
                return False, f"pricing {rec['pricing_status']} (zero-paid policy requires verified free)"
        elif rec["pricing_status"] == PRICING_UNKNOWN and not explicit and rec["model"] not in pcfg.preferred_models:
            return False, "pricing unknown (excluded from automatic routing)"
    if rec["rate_limited_until"] and rec["rate_limited_until"] > now:
        return False, "temporarily rate limited"
    if strict_model and not rec["qualified"] and not allow_experimental and not pcfg.allow_experimental:
        return False, "experimental (not qualified)"
    requires = set(spec.get("requires") or [])
    if "vision" in requires and "image" not in rec["input_types"]:
        return False, "lacks verified image input"
    if "reasoning" in requires and rec["reasoning"] != "yes":
        return False, "lacks verified reasoning"
    if "tools" in requires and rec["tool_calling"] != "yes":
        return False, "lacks verified tool calling"
    estimated = spec.get("estimated_context_tokens")
    if "long_context" in requires and rec["context_limit"] is None:
        return False, "context limit unknown"
    if isinstance(estimated, int) and rec["context_limit"] is not None and estimated > rec["context_limit"]:
        return False, "context requirement exceeds model limit"
    return True, ""


def select_model(store: Store, cfg: Config, provider: str, caps: Capabilities | None, role: str, spec: dict,
                 *, allow_experimental: bool = False, now: float | None = None,
                 exclude_models: frozenset[str] = frozenset()) -> tuple[str | None, str]:
    """Choose an eligible model for a provider. Returns (model-or-None, rationale)."""
    pcfg = cfg.providers.get(provider)
    if pcfg is None:
        return None, "unknown provider"
    if caps is not None:
        sync_discovery(store, cfg, {provider: caps}, now=now)
    timestamp = time.time() if now is None else now
    records = {r["model"]: r for r in list_models(store, provider)}
    explicit = pcfg.role_models.get(role) or pcfg.preferred_model
    if explicit in exclude_models:
        explicit = None
    strict_model = pcfg.requires_free_model or pcfg.tier == "free"
    if explicit:
        rec = records.get(explicit)
        if rec is None:
            if strict_model:
                return None, f"configured model {explicit} is not in the discovered catalogue"
            return explicit, f"configured model {explicit} (no catalogue metadata)"
        ok, reason = _eligible_record(rec, cfg, pcfg, spec, timestamp, allow_experimental, explicit=True)
        if not ok:
            if reason != "temporarily rate limited":
                return None, f"configured model {explicit}: {reason}"
            # A configured default may cool down while other qualified models on the
            # same provider remain healthy; choose from the remaining pool below.
        else:
            return explicit, f"configured model {explicit}"

    if not records:
        if strict_model:
            return None, "no discovered models"
        return None, "provider default model (no catalogue metadata)"

    category = str(spec.get("category", "")).strip() or "general"
    preferences = list(pcfg.preferred_models)
    candidates: list[tuple[float, str, list[str]]] = []
    reasons: list[str] = []
    for model, rec in sorted(records.items()):
        if model in exclude_models:
            reasons.append(f"{model}: excluded for independent review")
            continue
        ok, reason = _eligible_record(rec, cfg, pcfg, spec, timestamp, allow_experimental)
        if not ok:
            if reason not in reasons:
                reasons.append(f"{model}: {reason}")
            continue
        hist, n = model_success_rate(store, provider, model, category)
        perf = rec["task_performance"].get(category)
        perf_value = float(perf) if isinstance(perf, (int, float)) else 0.5
        reliability = rec["reliability"] if rec["reliability"] is not None else 0.5
        avg = rec["avg_duration"]
        latency = 0.5 if avg is None else 1.0 / (1.0 + float(avg) / 60.0)
        pref = (1.0 - preferences.index(model) / (len(preferences) + 1)) if model in preferences else 0.0
        score = 0.35 * pref + 0.20 * reliability + 0.15 * hist + 0.15 * perf_value + 0.10 * latency
        candidates.append((score, model, [f"{model}: score={score:.3f} preferred={pref:.2f} reliability={reliability:.2f} "
                                          f"history={hist:.2f}(n={n}) category={perf_value:.2f} latency={latency:.2f}"]))
    if not candidates:
        return None, "; ".join(reasons[:8]) or "no eligible model"
    candidates.sort(key=lambda item: (-item[0], item[1]))
    best = candidates[0]
    explanation = best[2] + [r for r in reasons if "excluded for independent review" in r]
    return best[1], "model " + "; ".join(explanation)


def reset_model_state(store: Store, provider: str, model: str | None = None, *, stats: bool = False,
                      actor: str = "user") -> int:
    """Clear temporary model cooldown and optionally learned model performance."""
    if provider not in {r["provider"] for r in store.q("SELECT DISTINCT provider FROM model_registry")}:
        raise KeyError(f"unknown provider {provider}")
    where = "provider=?" + (" AND model=?" if model else "")
    args: tuple[Any, ...] = (provider, model) if model else (provider,)
    with store.tx() as c:
        if model and c.execute("SELECT 1 FROM model_registry WHERE provider=? AND model=?", (provider, model)).fetchone() is None:
            raise KeyError(f"unknown model {provider}/{model}")
        fields = ["rate_limited_until=NULL"]
        if stats:
            fields += ["reliability=NULL", "task_performance='{}'", "avg_duration=NULL", "last_success=NULL", "last_failure=NULL"]
            c.execute(f"DELETE FROM model_stats WHERE {where}", args)
        count = c.execute(f"UPDATE model_registry SET {', '.join(fields)} WHERE {where}", args).rowcount
    store.audit(actor, "model.reset", f"{provider}/{model or '*'}" + (" stats" if stats else " cooldown"))
    return int(count)
