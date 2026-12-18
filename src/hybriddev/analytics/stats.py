"""Lightweight, local, recency-weighted performance learning. Only VERIFIED outcomes count."""
from __future__ import annotations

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
