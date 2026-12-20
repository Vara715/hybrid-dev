import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app as cli
from tests.conftest import make

runner = CliRunner()


def test_api_requires_auth_and_replays_events(store, project):
    cfg, orch = make(store)
    app = create_app(store, cfg, orch, run_scheduler=False)
    c = TestClient(app)
    assert c.get("/api/v1/health").status_code == 200
    assert c.get("/api/v1/runs").status_code == 401
    assert c.get("/api/v1/runs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    h = {"Authorization": f"Bearer {load_token()}"}
    r = c.post("/api/v1/runs", headers=h, json={"project_root": str(project), "prompt": "fix typo in README [mock:write:README.md=fixed]"})
    assert r.status_code == 201
    bad = c.post("/api/v1/runs", headers=h, json={"project_root": str(project), "prompt": "x", "plan": {"mode": "planned", "tasks": [
        {"id": "a", "title": "a", "description": "d", "dependencies": ["a"]}]}})
    assert bad.status_code == 422
    ev = c.get("/api/v1/events?after=0", headers=h).json()
    assert ev and ev[0]["seq"] < ev[-1]["seq"] + 1
    assert c.get(f"/api/v1/events?after={ev[-1]['seq']}", headers=h).json() == []  # reconnect: nothing missed
    with pytest.raises(WebSocketDisconnect) as rejected, c.websocket_connect(f"/api/v1/ws?token={load_token()}"):
        pass
    assert rejected.value.code == 4401
    with c.websocket_connect("/api/v1/ws") as ws:
        ws.send_text("incorrect")
        with pytest.raises(WebSocketDisconnect) as denied:
            ws.receive_json()
        assert denied.value.code == 4401
    with c.websocket_connect("/api/v1/ws?after=0") as ws:
        ws.send_text(load_token())
        assert ws.receive_json() == {"authenticated": True}
        assert ws.receive_json()["seq"] == ev[0]["seq"]


def test_cli_run_mock_end_to_end_and_exit_codes(project):
    r = runner.invoke(cli, ["run", "fix typo in README [mock:write:README.md=fixed]", "--mock", "--project", str(project), "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["states"] == {"SUCCEEDED": 1}
    r = runner.invoke(cli, ["run", "[mock:quota] hard job", "--mock", "--project", str(project), "--json"])
    assert r.exit_code == 3  # waiting, reported honestly via exit code
    assert runner.invoke(cli, ["status", "--json"]).exit_code == 0
    assert runner.invoke(cli, ["doctor", "--json"]).exit_code == 0
    assert runner.invoke(cli, ["run"]).exit_code == 2


def test_api_task_controls_detail_and_static(store, project):
    cfg, orch = make(store)
    c = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    h = {"Authorization": f"Bearer {load_token()}"}
    c.post("/api/v1/runs", headers=h, json={"project_root": str(project), "prompt": "fix typo"})
    tid = c.get("/api/v1/tasks", headers=h).json()[0]["id"]
    assert c.post(f"/api/v1/tasks/{tid}/pause", headers=h).json()["message"] == "paused"
    assert c.post(f"/api/v1/tasks/{tid}/unpause", headers=h).json()["message"] == "ready"
    assert c.post(f"/api/v1/tasks/{tid}/reassign", headers=h, json={"provider": "nope"}).status_code == 422
    assert "applied" in c.post(f"/api/v1/tasks/{tid}/instruction", headers=h, json={"text": "be brief"}).json()["message"]
    d = c.get(f"/api/v1/tasks/{tid}", headers=h).json()
    assert "be brief" in d["task"]["spec"]["description"] and d["transitions"]
    assert c.get("/api/v1/overview", headers=h).json()["task_states"]
    assert c.get("/api/v1/tasks/zzz", headers=h).status_code == 404
    assert c.get("/api/v1/overview").status_code == 401


def test_daemon_scheduler_runs_tasks_and_serves_dashboard(store, project):
    import time as _t
    cfg, orch = make(store)
    with TestClient(create_app(store, cfg, orch)) as c:   # lifespan starts the background scheduler
        h = {"Authorization": f"Bearer {load_token()}"}
        r = c.post("/api/v1/runs", headers=h, json={"project_root": str(project), "prompt": "fix typo in README [mock:write:README.md=fixed]"})
        assert r.status_code == 201
        deadline = _t.time() + 15
        while _t.time() < deadline:
            states = {t["state"] for t in c.get("/api/v1/tasks", headers=h).json()}
            if states == {"SUCCEEDED"}:
                break
            _t.sleep(0.3)
        assert states == {"SUCCEEDED"}
        assert c.get("/api/v1/overview", headers=h).json()["scheduler_alive"] is True
        page = c.get("/")
        assert page.status_code == 200 and "<div id=\"root\">" in page.text
        asset = __import__("re").search(r'/assets/[^"]+\.js', page.text).group(0)
        assert c.get(asset).status_code == 200


def test_api_workflows_and_plugins(store, project):
    cfg, orch = make(store)
    c = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    h = {"Authorization": f"Bearer {load_token()}"}
    assert "bugfix" in c.get("/api/v1/workflows", headers=h).json()
    r = c.post("/api/v1/workflows/bugfix/run", headers=h, json={"project_root": str(project), "inputs": {"issue": "crash on save"}})
    assert r.status_code == 201
    titles = [json.loads(t["spec"])["title"] for t in store.q("SELECT spec FROM tasks")]
    assert "Fix crash on save" in titles
    assert c.post("/api/v1/workflows/bugfix/run", headers=h, json={"project_root": str(project), "inputs": {}}).status_code == 422
    yml = "version: 1\nname: w1\nstages:\n  - {id: a, title: t, description: d, verify: [[python, -c, pass]]}\n"
    r = c.post("/api/v1/workflows/import", headers=h, json={"yaml": yml}).json()
    assert r["needs_confirmation"] and r["commands"] == [["python", "-c", "pass"]] and "w1" not in c.get("/api/v1/workflows", headers=h).json()
    assert c.post("/api/v1/workflows/import", headers=h, json={"yaml": yml, "confirm_commands": True}).json()["imported"]
    assert c.get("/api/v1/plugins", headers=h).json()["plugins"] == {}
    assert c.get("/api/v1/plugins").status_code == 401


def test_workflow_confirmation_binds_project_and_expanded_plan(store, project):
    commands = [["python", "-V"], ["python", "--version"]]
    cfg, orch = make(store, {"verification": {"profiles": {"allowed": commands}}})
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    path = project / ".hybriddev" / "workflows" / "check.yaml"
    path.parent.mkdir(parents=True)
    workflow = "name: check\nstages:\n  - {id: a, title: t, description: d, verify: [[python, -V]]}\n"
    path.write_text(workflow)
    url = "/api/v1/workflows/check/run"
    headers = {"Authorization": f"Bearer {load_token()}"}
    body = {"project_root": str(project), "trust_commands": True}
    preview = client.post(url, headers=headers, json=body)
    assert preview.status_code == 409
    first = preview.json()["detail"]
    assert first["commands"] == commands[:1]
    body["review_id"] = first["review_id"]
    path.write_text(workflow.replace("-V", "--version"))
    changed = client.post(url, headers=headers, json=body)
    assert changed.status_code == 409
    second = changed.json()["detail"]
    assert second["commands"] == commands[1:] and second["review_id"] != first["review_id"]
    assert not store.q("SELECT id FROM runs")
    body["review_id"] = second["review_id"]
    accepted = client.post(url, headers=headers, json=body)
    assert accepted.status_code == 201
    decision = json.loads(store.one("SELECT detail FROM audit WHERE action='workflow.verification.approved'")["detail"])
    assert decision["run"] == accepted.json()["run_id"]
    assert json.loads(decision["commands"]) == second["commands"]
    assert decision["review_id"] == body["review_id"]
