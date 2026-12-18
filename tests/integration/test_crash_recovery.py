"""Exercise restart against a database and worktree left by a killed scheduler."""
import asyncio
import multiprocessing
from pathlib import Path

from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.providers.base import EventKind
from hybriddev.providers.mock import MockProvider
from hybriddev.storage.db import Store
from tests.conftest import make


def _run_until_killed(database, wrote_file):
    class PausingMock(MockProvider):
        async def execute(self, request):
            async for event in super().execute(request):
                yield event
                if event.kind == EventKind.FILE_CHANGE:
                    # The orchestrator has persisted the file event before requesting another.
                    wrote_file.set()
                    await asyncio.Event().wait()

    async def run():
        cfg, scheduler = make(Store(database))
        scheduler.registry.providers["mock"] = PausingMock("mock", cfg.providers["mock"])
        await scheduler.start()
        await scheduler.run_until_idle()

    asyncio.run(run())


async def test_killed_scheduler_preserves_partial_work_without_replaying(store, project):
    cfg, successor = make(store, {"execution": {"auto_resume": True}})
    plan = Plan.model_validate({"mode": "direct", "tasks": [{
        "id": "write", "title": "Create draft",
        "description": "[mock:write:draft.txt=partial]", "write_scope": ["draft.txt"],
    }]})
    submit_plan(store, cfg, project, "create draft", plan)
    context = multiprocessing.get_context("spawn")
    wrote_file = context.Event()
    worker = context.Process(target=_run_until_killed, args=(store.path, wrote_file))
    worker.start()
    try:
        assert await asyncio.to_thread(wrote_file.wait, 15), f"worker exit code {worker.exitcode}"
        row = store.one("SELECT id,state,workspace FROM tasks")
        tid = row["id"]
        draft = Path(row["workspace"]) / "draft.txt"
        assert draft.read_text(encoding="utf-8") == "partial"

        await successor.start()
        await successor.tick()
        assert store.task(tid)["state"] == "RUNNING"
    finally:
        if worker.is_alive():
            worker.kill()
        await asyncio.to_thread(worker.join, 10)
    assert worker.exitcode and worker.exitcode != 0
    assert store.task(tid)["state"] == "RUNNING"

    await successor.start()
    await successor.run_until_idle()
    task = store.task(tid)
    assert task["state"] == "INTERRUPTED"
    assert task["lease_owner"] is None and task["lease_expires"] is None
    assert "partial changes" in await successor.resume_task(tid)
    await successor.tick()

    attempts = store.q("SELECT outcome,finished FROM attempts WHERE task_id=?", (tid,))
    assert len(attempts) == 1 and attempts[0]["outcome"] == "interrupted"
    assert attempts[0]["finished"] is not None
    assert store.task(tid)["state"] == "INTERRUPTED"
    assert draft.read_text(encoding="utf-8") == "partial"
    assert not (project / "draft.txt").exists()
    await successor.shutdown()
