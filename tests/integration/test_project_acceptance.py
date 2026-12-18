import json
from pathlib import Path

from typer.testing import CliRunner

from hybriddev.cli.main import app
from hybriddev.core.service import open_store


def test_new_project_from_master_prompt_through_approved_merge(tmp_path):
    runner = CliRunner()
    project = tmp_path / "new-project"
    init = runner.invoke(app, ["init", str(project), "--git"])
    assert init.exit_code == 0, init.output
    proposed = {"mode": "project", "tasks": [{"id": "docs", "title": "Write introduction",
                 "description": "[mock:write:README.md=Introduction]", "write_scope": ["README.md"]}]}
    prompt = tmp_path / "requirements.md"
    prompt.write_text("Build a full-stack platform. Start by writing the introduction.\n[mock:plan:" + json.dumps(proposed) + "]")
    result = runner.invoke(app, ["run", "--prompt", str(prompt), "--project", str(project), "--mock", "--json"])
    assert result.exit_code == 0, result.output
    store = open_store()
    assert json.loads(result.output)["states"] == {"SUCCEEDED": 1}
    assert [r["role"] for r in store.q("SELECT role FROM provider_calls ORDER BY id")] == ["planning", "implementation"]
    assert store.one("SELECT status FROM verification_results")["status"] == "passed"
    assert not (project / "README.md").exists()
    approval = store.one("SELECT id FROM approvals WHERE action='merge'")
    assert runner.invoke(app, ["approve", approval["id"]]).exit_code == 0
    assert runner.invoke(app, ["resume", "--mock"]).exit_code == 0
    assert (project / "README.md").read_text() == "Introduction"


def test_simple_correction_uses_one_worker_without_index_or_agent_review(project):
    runner = CliRunner()
    result = runner.invoke(app, ["run", "fix typo in README [mock:write:README.md=Corrected]",
                                "--mock", "--project", str(project), "--json"])
    assert result.exit_code == 0, result.output
    store = open_store()
    assert json.loads(result.output)["mode"] == "direct"
    assert [r["role"] for r in store.q("SELECT role FROM provider_calls")] == ["implementation"]
    assert not store.q("SELECT path FROM indexed_files")
    task = store.one("SELECT * FROM tasks")
    assert task["state"] == "SUCCEEDED"
    assert (Path(task["workspace"]) / "README.md").read_text() == "Corrected"
