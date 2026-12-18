"""Notification engine: persistent, deduplicated, low-noise. Delivery channels: terminal/TUI and web (both read the table),
optional desktop (title only) and optional plugin notifiers (generic titles unless you opt in to details)."""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hybriddev.config.settings import Config
    from hybriddev.storage.db import Store

GENERIC = {"approval_required": "approval required", "task_failed": "a task failed", "quota": "provider quota or rate limit",
           "auth_required": "provider authentication required", "provider_recovered": "provider available again",
           "run_completed": "run finished", "merge_conflict": "merge conflict", "recovery": "tasks interrupted and need attention"}


def record(store: Store, kind: str, title: str, body: str = "", key: str | None = None, window: float = 600, now: float | None = None) -> int | None:
    """Insert a notification unless an identical one (same dedupe key) was raised within `window` seconds,
    in which case the existing one's counter is bumped and None is returned."""
    now = time.time() if now is None else now
    key = key or f"{kind}:{title}"
    with store.tx() as c:
        r = c.execute("SELECT id FROM notifications WHERE dedupe_key=? AND last_ts>? ORDER BY id DESC LIMIT 1", (key, now - window)).fetchone()
        if r:
            c.execute("UPDATE notifications SET count=count+1, last_ts=? WHERE id=?", (now, r["id"]))
            return None
        cur = c.execute("INSERT INTO notifications(ts,last_ts,kind,title,body,dedupe_key) VALUES(?,?,?,?,?,?)", (now, now, kind, title[:200], body[:1000], key))
        nid = int(cur.lastrowid or 0)
    store.emit("notification", None, None, {"id": nid, "kind": kind, "title": title[:200]})
    return nid


def _desktop(title: str) -> bool:
    """Best-effort OS notification with the TITLE ONLY (no project content in the body). Windows: not supported yet."""
    try:
        if sys.platform.startswith("linux") and (exe := shutil.which("notify-send")):
            return subprocess.run([exe, "HybridDev", title], timeout=5, capture_output=True).returncode == 0
        if sys.platform == "darwin" and (exe := shutil.which("osascript")):
            safe = title.replace("\\", "\\\\").replace('"', '\\"')
            return subprocess.run([exe, "-e", f'display notification "" with title "HybridDev" subtitle "{safe}"'], timeout=5, capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def deliver_pending(store: Store, cfg: Config) -> int:
    from hybriddev.plugins.loader import NOTIFIERS
    n = 0
    for r in store.q("SELECT * FROM notifications WHERE delivered=0 ORDER BY id LIMIT 50"):
        if cfg.notifications.desktop:
            _desktop(r["title"])
        for fn in list(NOTIFIERS.values()):
            try:  # external services get generic text unless the user opted in
                if cfg.notifications.external_include_details:
                    fn(r["kind"], r["title"], r["body"])
                else:
                    fn(r["kind"], "HybridDev: " + GENERIC.get(r["kind"], "notification"), None)
            except Exception as e:
                store.emit("daemon.error", None, None, {"error": f"notifier failed: {e!r}"})
        with store.tx() as c:
            c.execute("UPDATE notifications SET delivered=1 WHERE id=?", (r["id"],))
        n += 1
    return n
