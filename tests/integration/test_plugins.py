import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hybriddev.cli.main import app as cli
from hybriddev.config.settings import load_config
from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.plugins import loader
from hybriddev.providers.registry import Registry

EX = Path(__file__).resolve().parents[2] / "examples" / "plugins"
runner = CliRunner()


@pytest.fixture(autouse=True)
def clean_plugin_state():
    loader._LOADED.clear()
    loader.ERRORS.clear()
    loader.VERIFIERS.clear()
    yield


def plan(**extra):
    return Plan.model_validate({"mode": "planned", "tasks": [{"id": "a", "title": "a", "description": "hello plugin", **extra}]})


def cfg_with_echo():
    return load_config(overrides={"providers": {"codex": {"enabled": False}, "antigravity": {"enabled": False},
                                                 "opencode": {"enabled": False},
                                                 "echo": {"executable": "echo", "roles": ["worker"]}}})


def test_install_requires_explicit_confirmation():
    r = runner.invoke(cli, ["plugin", "install", str(EX / "echo_provider.py")])
    assert r.exit_code == 2 and "--yes" in r.output
    assert loader.listing() == {}


def test_incompatible_or_malformed_plugins_rejected(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("PLUGIN_NAME='x'\nPLUGIN_API=99\ndef register(api): pass\n")
    with pytest.raises(loader.PluginError, match="incompatible"):
        loader.inspect(bad)
    bad.write_text("PLUGIN_NAME='x'\nPLUGIN_API=1\n")
    with pytest.raises(loader.PluginError, match="register"):
        loader.inspect(bad)


def test_untrusted_plugin_is_never_executed(tmp_path):
    marker = tmp_path / "pwned"
    p = tmp_path / "evil.py"
    p.write_text(f"open({str(marker)!r}, 'w').write('x')\nPLUGIN_NAME='evil'\nPLUGIN_API=1\ndef register(api): pass\n")
    loader.inspect(p)            # static inspection must not execute it
    Registry(cfg_with_echo())    # not trusted -> not loaded
    assert not marker.exists()


async def test_provider_plugin_works_without_touching_scheduler(store, project):
    assert runner.invoke(cli, ["plugin", "install", str(EX / "echo_provider.py"), "--yes"]).exit_code == 0
    cfg = cfg_with_echo()
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    submit_plan(store, cfg, project, "x", plan(write_scope=["echo.txt"]))
    await orch.run_until_idle()
    row = store.one("SELECT state, assigned_provider, workspace FROM tasks")
    assert row["state"] == "SUCCEEDED" and row["assigned_provider"] == "echo"
    assert (Path(row["workspace"]) / "echo.txt").read_text() == "hello plugin"


async def test_verifier_plugin_blocks_success(store, project):
    loader.trust(EX / "no_todo_verifier.py")
    cfg = load_config(overrides={"providers": {"codex": {"enabled": False}, "antigravity": {"enabled": False},
                                               "opencode": {"enabled": False}, "mock": {"enabled": True}},
                                 "execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    submit_plan(store, cfg, project, "x", plan(description="[mock:write:note.txt=TODO fix]", verify=[["plugin:no-todo"]], write_scope=["note.txt"]))
    await orch.run_until_idle()
    assert store.one("SELECT state FROM tasks")["state"] == "FAILED"
    assert "TODO found" in store.one("SELECT output FROM verification_results")["output"]


def test_modified_plugin_is_refused(tmp_path):
    p = tmp_path / "p.py"
    shutil.copy(EX / "echo_provider.py", p)
    loader.trust(p)
    p.write_text(p.read_text() + "\n# tampered\n")
    assert loader.listing()["echo-provider"]["status"].startswith("MODIFIED")
    assert loader.load_trusted() == [] and any("modified" in e for e in loader.ERRORS)


def test_broken_plugin_does_not_crash_host(tmp_path):
    p = tmp_path / "broken.py"
    p.write_text("PLUGIN_NAME='broken'\nPLUGIN_API=1\ndef register(api):\n    raise RuntimeError('boom')\n")
    loader.trust(p)
    Registry(cfg_with_echo())
    assert any("broken" in e and "boom" in e for e in loader.ERRORS)


def test_missing_verifier_plugin_is_a_failure_not_a_pass():
    import asyncio

    from hybriddev.verification.runner import run_verification
    r = asyncio.run(run_verification([["plugin:nope"]], Path("."), 5))
    assert r[0].status == "unavailable"


def test_cli_digest_approval_is_exact_and_idempotent(tmp_path):
    import json

    from hybriddev.core.service import open_store

    source = tmp_path / "example.py"
    shutil.copy(EX / "echo_provider.py", source)
    digest = loader.inspect(source)["sha256"]
    args = ["plugin", "install", str(source), "--yes", "--sha256"]
    assert runner.invoke(cli, [*args, "0" * 64]).exit_code == 2
    assert not loader.listing()
    for _ in range(2):
        assert runner.invoke(cli, [*args, digest]).exit_code == 0
    decisions = open_store().q("SELECT detail FROM audit WHERE action='plugin.trust'")
    assert [json.loads(row["detail"]) for row in decisions] == [
        {"name": "echo-provider", "path": str(source), "sha256": digest}]


def test_legacy_registry_imports_once_and_removed_trust_stays_removed():
    import json

    from hybriddev.config.settings import data_dir
    from hybriddev.core.service import open_store

    source = EX / "echo_provider.py"
    record = {"path": str(source), "sha256": loader.sha256(source)}
    (data_dir() / "plugins.json").write_text(json.dumps({"echo-provider": record}))
    assert loader.listing()["echo-provider"]["sha256"] == record["sha256"]
    assert loader.remove("echo-provider") and not loader.remove("echo-provider")
    assert not loader.listing()
    removed = open_store().one("SELECT detail FROM audit WHERE action='plugin.remove'")
    assert json.loads(removed["detail"]) == {"name": "echo-provider", **record}


def test_audit_failure_rolls_back_trust(monkeypatch):
    from hybriddev.storage.db import Store

    assert not loader.listing()
    def unavailable(*_):
        raise RuntimeError("audit unavailable")
    monkeypatch.setattr(Store, "audit", unavailable)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        loader.trust(EX / "echo_provider.py")
    assert not loader.listing()
