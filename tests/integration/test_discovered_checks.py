import json
import sys

from typer.testing import CliRunner

from hybriddev.cli.main import app
from hybriddev.core.service import open_store
from hybriddev.verification.discovery import discover_checks


def test_manifest_discovery_and_noninteractive_trust_gate(project):
    (project / "pyproject.toml").write_text("[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n")
    frontend = project / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text(json.dumps({"scripts": {"lint": "project-lint", "build": "project-build"}}))
    (frontend / "package-lock.json").write_text("{}")
    runner = CliRunner()
    args = ["--project", str(project)]
    inspected = runner.invoke(app, ["checks", *args, "--json"])
    assert inspected.exit_code == 0, inspected.output
    checks = json.loads(inspected.output)
    assert checks == [[sys.executable, "-m", "pytest", "-q"], [sys.executable, "-m", "ruff", "check", "."],
                      [sys.executable, "-m", "mypy", "."], ["npm", "--prefix", "frontend", "ls", "--all"],
                      ["npm", "--prefix", "frontend", "run", "lint"], ["npm", "--prefix", "frontend", "run", "build"]]
    result = runner.invoke(app, ["run", "fix typo in README", *args, "--mock", "--discover-checks"])
    assert result.exit_code == 3 and "No run submitted" in result.output
    assert not open_store().q("SELECT id FROM runs")
    assert not open_store().q("SELECT id FROM provider_calls")


def test_foreign_package_manager_and_malformed_manifest(tmp_path):
    (tmp_path / "package.json").write_text('{"packageManager":"pnpm@10","scripts":{"test":"test"}}')
    (tmp_path / "pyproject.toml").write_text("[")
    assert discover_checks(tmp_path) == []
