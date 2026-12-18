"""A competing client must leave an active worker alone until its process exits."""
import os
import subprocess
import sys
import time

from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from tests.conftest import make


async def test_scheduler_death_releases_ownership_without_replay(store, project):
    cfg, other = make(store)
    plan = Plan.model_validate({"mode": "direct", "tasks": [
        {"id": "slow", "title": "Wait", "description": "[mock:sleep:60]"},
    ]})
    submit_plan(store, cfg, project, "wait", plan)
    script = """
import asyncio, sys
from pathlib import Path
from hybriddev.storage.db import Store
from tests.conftest import make

async def main():
    _, scheduler = make(Store(Path(sys.argv[1])))
    await scheduler.start()
    await scheduler.run_until_idle()

asyncio.run(main())
"""
    worker = subprocess.Popen([sys.executable, "-c", script, str(store.path)], env=os.environ.copy())
    try:
        deadline = time.monotonic() + 15
        while not store.one("SELECT id FROM attempts WHERE finished IS NULL"):
            assert worker.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        await other.start()
        assert not await other.tick()
        assert store.one("SELECT state FROM tasks")["state"] == "RUNNING"
    finally:
        worker.kill()
        worker.wait(timeout=10)
    await other.run_until_idle()
    assert store.one("SELECT state FROM tasks")["state"] == "INTERRUPTED"
    assert [row["outcome"] for row in store.q("SELECT outcome FROM attempts")] == ["interrupted"]
    assert store.one("SELECT COUNT(*) AS n FROM transitions WHERE to_state='RUNNING'")["n"] == 1
