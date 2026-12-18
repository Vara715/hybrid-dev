import json

from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.tui.app import HybridDashboard
from tests.conftest import make


def plan(*tasks):
    return Plan.model_validate({"mode": "planned", "tasks": [
        {"id": k, "title": k, "description": d, **extra} for k, d, extra in tasks]})


async def test_dashboard_shows_state_and_handles_keys(store, project):
    cfg, orch = make(store)
    await orch.start()
    submit_plan(store, cfg, project, "x", plan(("hi", "noop", {"risk": "high"}), ("p", "[mock:write:p.txt=1]", {"dependencies": ["hi"]})))
    await orch.run_until_idle()  # hi -> WAITING_APPROVAL (review), p stays BLOCKED
    app = HybridDashboard(store, cfg, orch)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        assert app.query_one("#runs").row_count == 1
        assert app.query_one("#tasks").row_count == 2
        assert app.query_one("#approvals").row_count >= 1
        await pilot.press("a")                      # approve the selected approval
        await pilot.pause()
        assert store.one("SELECT status FROM approvals WHERE action='review'")["status"] == "APPROVED"
        await pilot.press("i")                      # instruction modal -> type -> enter
        await pilot.pause()
        await pilot.press(*"use logger", "enter")
        await pilot.pause()
        assert "use logger" in json.loads(store.one("SELECT spec FROM tasks WHERE key='hi'")["spec"])["description"]
        await pilot.press("down", "p")              # second task is BLOCKED: pause is refused honestly
        await pilot.pause()
        assert store.one("SELECT state FROM tasks WHERE key='p'")["state"] == "BLOCKED"
        await pilot.press("q")


async def test_pause_reassign_and_cancel_from_tui(store, project):
    cfg, orch = make(store)
    submit_plan(store, cfg, project, "x", plan(("a", "noop", {})))
    app = HybridDashboard(store, cfg, orch)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause()
        assert store.one("SELECT state FROM tasks")["state"] == "PAUSED"
        await pilot.press("p")
        await pilot.pause()
        assert store.one("SELECT state FROM tasks")["state"] == "READY"
        await pilot.press("g")
        await pilot.pause()
        assert json.loads(store.one("SELECT spec FROM tasks")["spec"])["preferred_provider"] == "mock"
        await pilot.press("c")
        await pilot.pause()
        assert store.one("SELECT state FROM tasks")["state"] == "CANCELLED"
