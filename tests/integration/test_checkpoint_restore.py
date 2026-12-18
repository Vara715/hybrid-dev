import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app
from hybriddev.core.service import open_store
from tests.conftest import make, sh


def test_cli_and_api_restore_verified_snapshot_preserving_edits(project):
    runner = CliRunner()
    run = runner.invoke(app, ["run", "fix typo [mock:write:note.txt=verified]", "--mock", "--project", str(project)])
    assert run.exit_code == 0, run.output
    store = open_store()
    task = store.one("SELECT * FROM tasks")
    sha = json.loads(task["result"])["commit"]
    (project / "README.md").write_text("staged work")
    sh(project, "git", "add", "README.md")
    (project / "README.md").write_text("unstaged work")
    (Path(task["workspace"]) / "note.txt").write_text("later edit")
    restored = runner.invoke(app, ["rollback", task["id"], "--json"])
    assert restored.exit_code == 0, restored.output
    cli_path = Path(json.loads(restored.output)["workspace"])
    cfg, orch = make(store)
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    url = f"/api/v1/tasks/{task['id']}/rollback"
    assert client.post(url).status_code == 401
    headers = {"Authorization": f"Bearer {load_token()}"}
    reply = client.post(url, headers=headers)
    assert reply.status_code == 201, reply.text
    api_path = Path(reply.json()["workspace"])
    assert cli_path != api_path
    for restored_path in [api_path, cli_path]:
        assert (restored_path / "note.txt").read_text() == "verified"
        assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=restored_path, text=True).strip() == sha
    assert subprocess.check_output(["git", "show", ":README.md"], cwd=project, text=True) == "staged work"
    assert (project / "README.md").read_text() == "unstaged work"
    assert (Path(task["workspace"]) / "note.txt").read_text() == "later edit"
    assert store.one("SELECT status FROM approvals")["status"] == "PENDING"
    assert client.post("/api/v1/tasks/absent/rollback", headers=headers).status_code == 404
    with store.tx() as c:
        c.execute("UPDATE verification_results SET status='failed' WHERE task_id=?", (task["id"],))
    assert client.post(url, headers=headers).status_code == 409
