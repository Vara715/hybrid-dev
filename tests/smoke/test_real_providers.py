"""OPT-IN smoke tests against REAL provider CLIs installed on your machine. Skipped by default.

  HYBRID_REAL_SMOKE=1        read-only: detection, version, capability discovery (consumes no quota)
  HYBRID_REAL_EXEC=1         ALSO runs one tiny real task through Codex (consumes a small amount of your quota)
"""
import os
import shutil
import sys
from pathlib import Path

import pytest

from hybriddev.config.settings import load_config
from hybriddev.providers.registry import Registry

pytestmark = pytest.mark.skipif(os.environ.get("HYBRID_REAL_SMOKE") != "1", reason="set HYBRID_REAL_SMOKE=1 to run real-provider smoke tests")


async def test_real_codex_discovery_reports_honestly():
    if not shutil.which("codex"):
        pytest.skip("codex not installed")
    caps = (await Registry(load_config()).discover_all())["codex"]
    assert caps.installed and caps.version
    assert caps.quota_reporting == "no"


async def test_real_antigravity_discovery():
    caps = (await Registry(load_config()).discover_all())["antigravity"]
    assert caps.installed == bool(shutil.which("agy"))
    if caps.execution == "automated":
        assert caps.installed and caps.version and caps.sandbox == "yes"
    else:
        assert caps.execution == "manual_handoff"
    assert caps.quota_reporting == "no"


async def test_real_opencode_discovery_reports_honestly():
    if not shutil.which("opencode"):
        pytest.skip("opencode not installed")
    cfg = load_config(overrides={"providers": {"opencode": {"enabled": True}}})
    caps = (await Registry(cfg).discover_all())["opencode"]
    assert caps.installed and caps.version
    assert caps.quota_reporting == "no"
    if caps.execution == "automated":
        assert caps.structured_output == "yes" and caps.agents
        assert "plan" in caps.agents


@pytest.mark.skipif(os.environ.get("HYBRID_REAL_EXEC") != "1", reason="set HYBRID_REAL_EXEC=1 to spend real quota on one tiny task")
async def test_real_codex_executes_a_tiny_task(project, store):
    from hybriddev.core.models import Plan
    from hybriddev.core.service import submit_plan
    from hybriddev.orchestration.orchestrator import Orchestrator

    cfg = load_config(overrides={
        "providers": {"antigravity": {"enabled": False}},
        "execution": {"max_attempts": 1, "task_timeout_seconds": 120},
        "routing": {"automatic_fallback": False},
        "review": {"enabled": False},
    })
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    verify = [sys.executable, "-c",
              "from pathlib import Path; import sys; "
              "sys.exit(Path('hello.txt').read_text(encoding='utf-8').strip() != 'hello')"]
    plan = Plan.model_validate({"mode": "direct", "tasks": [{
        "id": "a",
        "title": "hello",
        "description": "Create hello.txt containing only the word hello.",
        "write_scope": ["hello.txt"],
        "verify": [verify],
    }]})
    try:
        submit_plan(store, cfg, project, "smoke", plan)
        await orch.run_until_idle()
    finally:
        await orch.shutdown()

    task = store.one("SELECT id, state, assigned_provider, workspace FROM tasks")
    assert task["state"] == "SUCCEEDED"
    assert task["assigned_provider"] == "codex"
    checks = store.q("SELECT status FROM verification_results WHERE task_id=?", (task["id"],))
    assert [row["status"] for row in checks] == ["passed"]
    assert (Path(task["workspace"]) / "hello.txt").read_text(encoding="utf-8").strip() == "hello"
    assert not (project / "hello.txt").exists()
