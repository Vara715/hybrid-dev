from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app
from hybriddev.core.service import append_tasks, open_store, submit_plan
from tests.conftest import make
from tests.integration.test_orchestrator import plan


async def test_pause_survives_append_and_restarts_without_blocking_other_runs(project):
    store = open_store()
    cfg, scheduler = make(store)
    paused = submit_plan(store, cfg, project, "first", plan(("a", "[mock:write:a.txt=a]")))
    runner = CliRunner()
    assert runner.invoke(app, ["pause", "--run", paused]).exit_code == 0
    append_tasks(store, paused, plan(("b", "[mock:write:b.txt=b]")).tasks, cfg)
    other = submit_plan(store, cfg, project, "second", plan(("c", "[mock:write:c.txt=c]")))
    await scheduler.start()
    await scheduler.run_until_idle()
    assert store.one("SELECT state FROM runs WHERE id=?", (other,))["state"] == "COMPLETED"
    assert not store.q("SELECT id FROM tasks WHERE run_id=? AND attempts>0", (paused,))
    client = TestClient(create_app(store, cfg, scheduler, run_scheduler=False))
    url = f"/api/v1/runs/{paused}/unpause"
    assert client.post(url).status_code == 401
    assert client.post(url, headers={"Authorization": f"Bearer {load_token()}"}).json() == {"state": "ACTIVE"}
    await scheduler.run_until_idle()
    assert store.one("SELECT state FROM runs WHERE id=?", (paused,))["state"] == "COMPLETED"
