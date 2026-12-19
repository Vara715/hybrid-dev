from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app
from hybriddev.core.service import open_store, submit_plan
from tests.conftest import make
from tests.integration.test_orchestrator import plan


async def test_priority_orders_dispatch_without_starving_lower_priority(tmp_path):
    store = open_store()
    cfg, scheduler = make(store, {"execution": {"max_parallel_tasks": 1}})
    roots = [tmp_path / name for name in ("low", "high")]
    for root in roots:
        root.mkdir()
    low, high = [store.add_project(root) for root in roots]
    client = TestClient(create_app(store, cfg, scheduler, run_scheduler=False))
    headers = {"Authorization": f"Bearer {load_token()}"}
    url = f"/api/v1/projects/{low}/priority"
    assert client.patch(url, json={"priority": 3}).status_code == 401
    assert client.patch(url, headers=headers, json={"priority": -1}).status_code == 422
    assert client.patch(url, headers=headers, json={"priority": 3}).json()["priority"] == 3
    assert CliRunner().invoke(app, ["project-priority", high, "1"]).exit_code == 0
    submit_plan(store, cfg, roots[0], "low", plan(("low", "[mock:write:low.txt=done]")))
    submit_plan(store, cfg, roots[1], "high", plan(*[(f"t{i}", f"[mock:write:t{i}.txt=done]") for i in range(7)]))
    await scheduler.start()
    await scheduler.run_until_idle()
    order = [r["project_id"] for r in store.q("SELECT t.project_id FROM transitions x JOIN tasks t ON x.task_id=t.id "
                                              "WHERE x.to_state='ASSIGNED' ORDER BY x.id")]
    assert len(order) == 8
    assert order[0] == high and 0 < order.index(low) <= 3
    assert len(store.q("SELECT id FROM audit WHERE action='project.priority'")) == 2
