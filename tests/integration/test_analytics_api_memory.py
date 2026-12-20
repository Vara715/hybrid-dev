import csv
import io
import json

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hybriddev.analytics import stats
from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app as cli
from hybriddev.core.service import plan_for_prompt, submit_plan
from tests.conftest import make


def _client(store):
    cfg, orch = make(store)
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    headers = {"Authorization": f"Bearer {load_token()}"}
    return cfg, client, headers


def test_api_register_project_and_priority(store, tmp_path):
    _, client, headers = _client(store)
    proj = tmp_path / "demo"
    proj.mkdir()
    missing = client.post("/api/v1/projects", headers=headers, json={"root": str(tmp_path / "nope")})
    assert missing.status_code == 422
    created = client.post("/api/v1/projects", headers=headers, json={"root": str(proj), "name": "Demo", "priority": 2})
    assert created.status_code == 201
    row = created.json()
    assert row["name"] == "Demo" and row["priority"] == 2
    assert store.one("SELECT action FROM audit WHERE action='project.register'")


def test_api_memory_create_update_list_delete(store, project):
    _, client, headers = _client(store)
    pid = store.add_project(project)
    bad = client.post("/api/v1/memory", headers=headers, json={"key": "k", "value": "v", "scope": "project"})
    assert bad.status_code == 422
    created = client.post(
        "/api/v1/memory",
        headers=headers,
        json={"key": "conventions", "value": "use Ruff", "scope": "project", "project_id": pid, "include_in_context": True},
    )
    assert created.status_code == 201
    entry = created.json()
    assert entry["include_in_context"] == 1 and entry["project_id"] == pid
    updated = client.put(
        f"/api/v1/memory/{entry['id']}",
        headers=headers,
        json={"key": "conventions", "value": "use Ruff and pytest", "scope": "project", "project_id": pid, "include_in_context": False},
    )
    assert updated.status_code == 200
    assert updated.json()["value"] == "use Ruff and pytest" and updated.json()["include_in_context"] == 0
    listed = client.get(f"/api/v1/memory?scope=project&project_id={pid}", headers=headers)
    assert len(listed.json()) == 1
    assert client.delete(f"/api/v1/memory/{entry['id']}", headers=headers).status_code == 200
    assert client.get("/api/v1/memory", headers=headers).json() == []


def test_analytics_report_csv_and_cli(project):
    from hybriddev.core.service import open_store

    store = open_store()
    cfg, client, headers = _client(store)
    rid = submit_plan(store, cfg, project, "fix typo", plan_for_prompt("fix typo"))
    pid = store.one("SELECT project_id FROM runs WHERE id=?", (rid,))["project_id"]
    stats.record(store, "mock", "implementation", True, 2.5)
    data = client.get(f"/api/v1/analytics?project_id={pid}", headers=headers).json()
    assert data["confirmed_provider_credits"] is None
    assert len(data["per_project"]) == 1 and data["per_project"][0]["project_id"] == pid
    assert data["provider_stats"][0]["provider"] == "mock"
    csv_res = client.get("/api/v1/analytics?format=csv", headers=headers)
    assert csv_res.status_code == 200 and csv_res.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(csv_res.text)))
    assert rows[0][0] == "section"
    assert any(r[0] == "project" and r[1] == pid for r in rows[1:])
    assert any(r[0] == "provider" and r[1] == "mock" for r in rows[1:])

    runner = CliRunner()
    res_json = runner.invoke(cli, ["analytics", "--project", pid, "--json"])
    assert res_json.exit_code == 0, res_json.output
    assert json.loads(res_json.output)["per_project"][0]["project_id"] == pid
    res_csv = runner.invoke(cli, ["analytics", "--format", "csv"])
    assert res_csv.exit_code == 0 and "provider,mock,implementation" in res_csv.output
