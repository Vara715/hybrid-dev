"""Exercise the documented agy JSON protocol without invoking a live account."""
import json

import pytest

from hybriddev.config.settings import ProviderCfg
from hybriddev.providers import antigravity
from hybriddev.providers.base import EventKind, ExecutionRequest

HELP = """
  --print                         Run a prompt
  --sandbox                       Run in a sandbox
  --disable-slash-commands        Disable expansions
  --output-format                 Output format (text, json, stream-json)
  --mode                          Choose execution mode
  --settings                      Session settings
  --model                         Select model
"""


@pytest.mark.parametrize(("status", "rc", "error", "expected"), [
    ("SUCCESS", 0, "", EventKind.COMPLETED),
    ("WAITING", 0, "", EventKind.NEEDS_INPUT),
    ("INTERRUPTED", 1, "", EventKind.INTERRUPTED),
    ("ERROR", 1, "quota exhausted", EventKind.QUOTA_EXHAUSTED),
    ("ERROR", 1, "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 64h56m15s.", EventKind.QUOTA_EXHAUSTED),
    ("ERROR", 1, "authentication required", EventKind.AUTH_REQUIRED),
    ("ERROR", 1, "429 too many requests", EventKind.RATE_LIMITED),
    ("SUCCESS", 1, "", EventKind.FAILED),
])
async def test_headless_terminal_status_and_permissions(monkeypatch, tmp_path, status, rc, error, expected):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("AGY_ADC_AUTH", raising=False)
    monkeypatch.setattr(antigravity.shutil, "which", lambda _: "test-agy")
    invocations = []

    async def capture(argv, cwd=None, timeout=30):
        if argv[1:] == ["--version"]:
            return 0, "test-version", ""
        if argv[1:] == ["--help"]:
            return 0, HELP, ""
        invocations.append(argv)
        assert cwd == tmp_path and timeout == 10
        return rc, json.dumps(dict(status=status, response="done", error=error)), ""

    monkeypatch.setattr(antigravity, "run_capture", capture)
    adapter = antigravity.AntigravityProvider("antigravity", ProviderCfg(executable="test-agy"))
    req = ExecutionRequest(task_id="task", project_id="project", workspace=tmp_path,
                           instructions="Do the task", model="user-selected", timeout=10)
    assert (await adapter.discover()).execution == "automated"
    events = [event async for event in adapter.execute(req)]
    assert events[-1].kind == expected
    argv, = invocations
    assert argv[argv.index("--model") + 1] == req.model
    assert {"--sandbox", "--disable-slash-commands"} <= set(argv)
    assert json.loads(argv[argv.index("--settings") + 1])["useG1Credits"] is False
    assert json.loads(argv[argv.index("--settings") + 1])["toolPermission"] == "proceed-in-sandbox"
    assert "--dangerously-skip-permissions" not in argv
    assert [event.text for event in events if event.kind == EventKind.OUTPUT] == (["done"] if expected == EventKind.COMPLETED else [])
    readonly = req.model_copy(update={"permission_policy": "read-only"})
    assert [event.kind async for event in adapter.execute(readonly)] == [EventKind.FAILED]
    assert len(invocations) == 1


async def test_hybrid_run_routes_isolates_verifies_and_merges(store, project, tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    from hybriddev.config.settings import load_config
    from hybriddev.core.models import Plan
    from hybriddev.core.service import submit_plan
    from hybriddev.orchestration.orchestrator import Orchestrator
    from hybriddev.providers.registry import Registry
    from tests.integration.test_codex_adapter import make_fake

    # Use a real stand-in executable for Codex and a synthetic agy subprocess boundary.
    fake_codex = make_fake(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("AGY_ADC_AUTH", raising=False)
    async def capture(argv, cwd=None, timeout=30):
        if argv[1:] == ["--help"]:
            return 0, HELP, ""
        if argv[1:] == ["--version"]:
            return 0, "test-agy", ""
        (cwd / "routine.txt").write_text("worker")
        return 0, json.dumps({"status": "SUCCESS", "response": "worker output"}), ""

    monkeypatch.setattr(antigravity, "run_capture", capture)
    cfg = load_config(overrides={"providers": {"codex": {"executable": fake_codex},
                                              "antigravity": {"executable": sys.executable},
                                              "opencode": {"enabled": False}, "mock": {"enabled": False}}})
    orch = Orchestrator(store, cfg, Registry(cfg))
    def task(key, file, text, complexity):
        return {"id": key, "description": key, "title": key, "complexity": complexity, "write_scope": [file],
                "verify": [[sys.executable, "-c", f"from pathlib import Path; assert Path({file!r}).read_text() == {text!r}"]]}

    await orch.start()
    submit_plan(store, cfg, project, "hybrid", Plan.model_validate({"mode": "planned", "tasks": [
        task("hard", "hello.txt", "hi from fake codex", "high"), task("easy", "routine.txt", "worker", "low")]}))
    await orch.tick()
    assert len(orch._running) == 2
    await orch.run_until_idle()
    tasks = {r["key"]: dict(r) for r in store.q("SELECT * FROM tasks")}
    assert tasks["hard"]["assigned_provider"] == "codex" and tasks["easy"]["assigned_provider"] == "antigravity"
    assert tasks["hard"]["workspace"] != tasks["easy"]["workspace"]
    assert all(r["state"] == "SUCCEEDED" and Path(r["workspace"]).is_dir() for r in tasks.values())
    assert not (project / "hello.txt").exists() and not (project / "routine.txt").exists()
    approvals = store.q("SELECT id FROM approvals WHERE action='merge' AND status='PENDING'")
    assert len(approvals) == 2
    for approval in approvals:
        store.decide_approval(approval["id"], True)
    await orch.run_until_idle()
    assert (project / "hello.txt").read_text() == "hi from fake codex"
    assert (project / "routine.txt").read_text() == "worker"


async def test_empty_success_response_fails_instead_of_silent_noop(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("AGY_ADC_AUTH", raising=False)
    monkeypatch.setattr(antigravity.shutil, "which", lambda _: "test-agy")

    async def capture(argv, cwd=None, timeout=30):
        if argv[1:] == ["--version"]:
            return 0, "test-version", ""
        if argv[1:] == ["--help"]:
            return 0, HELP, ""
        return 0, json.dumps({"status": "SUCCESS", "response": "   "}), ""

    monkeypatch.setattr(antigravity, "run_capture", capture)
    adapter = antigravity.AntigravityProvider("antigravity", ProviderCfg(executable="test-agy"))
    req = ExecutionRequest(task_id="t1", project_id="p1", workspace=tmp_path, instructions="edit file", timeout=10)
    events = [event async for event in adapter.execute(req)]
    assert events[-1].kind == EventKind.FAILED and events[-1].data.get("empty_response") is True
