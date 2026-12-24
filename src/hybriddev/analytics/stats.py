"""Lightweight, local, recency-weighted performance learning. Only VERIFIED outcomes count."""
from __future__ import annotations

import csv
import io
import time

from hybriddev.storage.db import Store

DECAY = 0.9


def record(store: Store, provider: str, category: str, verified_success: bool, duration: float) -> None:
    with store.tx() as c:
        r = c.execute("SELECT * FROM provider_stats WHERE provider=? AND category=?", (provider, category)).fetchone()
        if r is None:
            c.execute("INSERT INTO provider_stats VALUES(?,?,?,?,?,?)",
                      (provider, category, 1.0 if verified_success else 0.0, 1.0, duration, 1))
        else:
            avg = (r["avg_duration"] or duration) * 0.7 + duration * 0.3
            c.execute("UPDATE provider_stats SET success=?, total=?, avg_duration=?, n=n+1 WHERE provider=? AND category=?",
                      (r["success"] * DECAY + (1.0 if verified_success else 0.0), r["total"] * DECAY + 1.0, avg, provider, category))


def success_rate(store: Store, provider: str, category: str) -> tuple[float, int]:
    """Beta(1,1)-smoothed recency-weighted verified success rate, and sample count."""
    r = store.one("SELECT * FROM provider_stats WHERE provider=? AND category=?", (provider, category))
    if r is None:
        return 0.5, 0
    return (r["success"] + 1.0) / (r["total"] + 2.0), int(r["n"])


def avg_duration(store: Store, provider: str, category: str) -> float | None:
    r = store.one("SELECT avg_duration FROM provider_stats WHERE provider=? AND category=?", (provider, category))
    return r["avg_duration"] if r else None


def reset(store: Store) -> None:
    with store.tx() as c:
        c.execute("DELETE FROM provider_stats")
        c.execute("DELETE FROM model_stats")
        c.execute("UPDATE model_registry SET reliability=NULL, task_performance='{}', avg_duration=NULL, "
                  "last_success=NULL, last_failure=NULL")


def report(store: Store, project_id: str | None = None, *, now: float | None = None) -> dict:
    """Return observed local metrics (never fabricates subscription credits or provider balances)."""
    ts = time.time() if now is None else now
    where = "WHERE t.project_id=?" if project_id else ""
    args: tuple = (project_id,) if project_id else ()
    attempts = [
        dict(r)
        for r in store.q(
            f"SELECT a.provider, a.outcome, COUNT(*) n, AVG(CASE WHEN a.finished IS NOT NULL THEN a.finished - a.started END) avg_duration "
            f"FROM attempts a JOIN tasks t ON t.id=a.task_id {where} GROUP BY a.provider, a.outcome",
            args,
        )
    ]
    verification = [
        dict(r)
        for r in store.q(
            f"SELECT v.status, COUNT(*) n, AVG(v.duration) avg_duration "
            f"FROM verification_results v JOIN tasks t ON t.id=v.task_id {where} GROUP BY v.status",
            args,
        )
    ]
    per_project = [
        dict(r)
        for r in store.q(
            f"SELECT p.id project_id, p.name, "
            f"COUNT(t.id) tasks, "
            f"SUM(CASE WHEN t.state='SUCCEEDED' THEN 1 ELSE 0 END) succeeded, "
            f"SUM(CASE WHEN t.state='FAILED' THEN 1 ELSE 0 END) failed, "
            f"SUM(CASE WHEN t.attempts > 1 THEN t.attempts - 1 ELSE 0 END) retries, "
            f"SUM(CASE WHEN t.escalated != 0 THEN 1 ELSE 0 END) escalations, "
            f"AVG(CASE WHEN t.state IN ('SUCCEEDED','FAILED') THEN t.updated_at - t.created_at END) avg_task_duration "
            f"FROM projects p LEFT JOIN tasks t ON t.project_id=p.id "
            f"{'WHERE p.id=?' if project_id else ''} "
            f"GROUP BY p.id, p.name ORDER BY p.name, p.id",
            args,
        )
    ]
    calls_24h = {
        r["provider"]: r["n"]
        for r in store.q(
            "SELECT provider, COUNT(*) n FROM provider_calls WHERE started>? GROUP BY provider",
            (ts - 86400,),
        )
    }
    return {
        "project_id": project_id,
        "provider_stats": [dict(r) for r in store.q("SELECT * FROM provider_stats ORDER BY provider, category")],
        "model_stats": [dict(r) for r in store.q("SELECT * FROM model_stats ORDER BY provider, model, category")],
        "attempts": attempts,
        "verification": verification,
        "per_project": per_project,
        "calls_last_24h": calls_24h,
        "confirmed_provider_credits": None,
        "note": "estimates derived from locally observed, verified outcomes only; local call counts do not measure subscription credits",
    }


def to_csv(data: dict) -> str:
    """Serialize analytics summary rows (per-project and provider stats) as CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["section", "scope", "key", "count", "succeeded", "failed", "retries", "escalations", "weighted_success", "avg_duration_s"])
    for p in data.get("per_project", []):
        writer.writerow([
            "project",
            p["project_id"],
            p["name"],
            p["tasks"] or 0,
            p["succeeded"] or 0,
            p["failed"] or 0,
            p["retries"] or 0,
            p["escalations"] or 0,
            "",
            "" if p["avg_task_duration"] is None else round(p["avg_task_duration"], 3),
        ])
    for s in data.get("provider_stats", []):
        rate = (s["success"] / s["total"]) if s.get("total") else ""
        writer.writerow([
            "provider",
            s["provider"],
            s["category"],
            s["n"],
            "",
            "",
            "",
            "",
            "" if rate == "" else round(rate, 4),
            "" if s["avg_duration"] is None else round(s["avg_duration"], 3),
        ])
    for s in data.get("model_stats", []):
        rate = (s["success"] / s["total"]) if s.get("total") else ""
        writer.writerow([
            "model",
            f"{s['provider']}/{s['model']}" if s.get("model") else s["provider"],
            s["category"],
            s["n"],
            "",
            "",
            "",
            "",
            "" if rate == "" else round(rate, 4),
            "" if s["avg_duration"] is None else round(s["avg_duration"], 3),
        ])
    for v in data.get("verification", []):
        writer.writerow([
            "verification",
            v["status"],
            "",
            v["n"],
            "",
            "",
            "",
            "",
            "",
            "" if v["avg_duration"] is None else round(v["avg_duration"], 3),
        ])
    return buf.getvalue()
