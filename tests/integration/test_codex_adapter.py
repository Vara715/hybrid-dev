"""Drives the Codex ADAPTER against a stand-in executable (NOT the real Codex CLI): detection from --help, streaming,
failure classification, and orchestrator reactions. A real-CLI smoke test is separate and opt-in (see docs)."""
import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from hybriddev.config.settings import load_config
from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.providers.registry import Registry

FAKE = textwrap.dedent('''
    import sys, pathlib
    a = sys.argv[1:]
    if a[:1] == ["--version"]:
        print("fake-codex 1.2.3"); sys.exit(0)
    if a[:1] == ["--help"]:
        print("Usage: codex [COMMAND]\\n\\nCommands:\\n  exec    Run non-interactively\\n  login   Log in"); sys.exit(0)
    if a == ["exec", "--help"]:
        print("--sandbox read-only workspace-write --model --skip-git-repo-check; read prompt from stdin"); sys.exit(0)
    if a[:1] == ["exec"]:
        assert a[1:3] == ["--sandbox", "workspace-write"] and a[-1] == "-"
        prompt = sys.stdin.read()
        if "FAKE_RATE" in prompt: print("429 Too many requests", file=sys.stderr); sys.exit(1)
        if "FAKE_QUOTA" in prompt: print("You have exceeded your usage limit", file=sys.stderr); sys.exit(1)
        if "FAKE_AUTH" in prompt: print("Not logged in. Please log in.", file=sys.stderr); sys.exit(1)
        print("working..."); pathlib.Path("hello.txt").write_text("hi from fake codex"); print("done"); sys.exit(0)
    sys.exit(2)
''')


def make_fake(tmp_path: Path, with_exec: bool = True) -> str:
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE if with_exec else FAKE.replace("  exec    Run non-interactively\\n", ""), encoding="utf-8")
    if os.name == "nt":
        wrapper = tmp_path / "codex.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return str(wrapper)
    wrapper = tmp_path / "codex"
    wrapper.write_text(f"#!{sys.executable}\n" + FAKE if with_exec else f"#!{sys.executable}\n" + FAKE.replace("  exec    Run non-interactively\\n", ""), encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return str(wrapper)


def cfg_for(exe: str):
    return load_config(overrides={"providers": {"codex": {"executable": exe}, "antigravity": {"enabled": False}},
                                  "execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})


async def go(store, project, exe, desc, **extra):
    cfg = cfg_for(exe)
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    submit_plan(store, cfg, project, "x", Plan.model_validate({"mode": "planned", "tasks": [
        {"id": "a", "title": "a", "description": desc, "write_scope": ["hello.txt"], **extra}]}))
    await orch.run_until_idle()
    return orch


async def test_discovery_reads_version_and_detects_exec_from_help(tmp_path):
    cfg = cfg_for(make_fake(tmp_path))
    caps = (await Registry(cfg).discover_all())["codex"]
    assert caps.installed and caps.version == "fake-codex 1.2.3" and caps.execution == "automated"
    assert caps.authenticated is None and caps.quota_reporting == "no"      # never claims what it cannot verify


async def test_no_exec_subcommand_means_no_automation(tmp_path):
    cfg = cfg_for(make_fake(tmp_path, with_exec=False))
    caps = (await Registry(cfg).discover_all())["codex"]
    assert caps.installed and caps.execution == "unavailable"


async def test_successful_task_streams_output_and_is_verified(store, project, tmp_path):
    await go(store, project, make_fake(tmp_path), "write the file", verify=[[sys.executable, "-c", "import pathlib,sys; sys.exit(0 if pathlib.Path('hello.txt').exists() else 1)"]])
    t = store.one("SELECT * FROM tasks")
    assert t["state"] == "SUCCEEDED" and (Path(t["workspace"]) / "hello.txt").read_text() == "hi from fake codex"
    outs = [json.loads(e["payload"])["text"] if isinstance(e["payload"], str) else e["payload"]["text"] for e in store.events_after(0) if e["kind"] == "provider.output"]
    assert outs == ["working...", "done"]


@pytest.mark.parametrize("marker,state,reason", [("FAKE_RATE", "WAITING_QUOTA", "rate_limited"), ("FAKE_QUOTA", "WAITING_QUOTA", "quota_exhausted"),
                                                  ("FAKE_AUTH", "PAUSED", "auth_required")])
async def test_failure_classification_drives_scheduler_behaviour(store, project, tmp_path, marker, state, reason):
    orch = await go(store, project, make_fake(tmp_path), f"do it {marker}")
    assert store.one("SELECT state FROM tasks")["state"] == state
    assert orch.quota.reason["codex"] == reason and not orch.quota.available("codex")
    assert store.one("SELECT attempts FROM tasks")["attempts"] == 1       # not retried against an exhausted provider


async def test_missing_binary_means_task_waits_never_fakes_success(store, project, tmp_path):
    cfg = cfg_for(str(tmp_path / "nope"))
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    submit_plan(store, cfg, project, "x", Plan.model_validate({"mode": "planned", "tasks": [{"id": "a", "title": "a", "description": "d"}]}))
    await orch.run_until_idle()
    assert store.one("SELECT state FROM tasks")["state"] == "READY"


async def test_json_turn_requires_completion_and_forwards_model_image_and_effort(tmp_path, monkeypatch):
    from hybriddev.providers import codex
    from hybriddev.providers.base import EventKind, ExecutionRequest

    cfg = cfg_for(make_fake(tmp_path)).providers["codex"]
    cfg.reasoning_effort = "low"
    adapter = codex.CodexProvider("codex", cfg)
    await adapter.discover()
    adapter._exec_help += " --json --image --config model_reasoning_effort"
    attachment = tmp_path / "diagram.png"
    records = [{"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
               {"type": "turn.completed", "usage": {"input_tokens": 5}}]

    async def stream(argv, cwd, *, input_text):
        assert argv[argv.index("--model") + 1] == "selected-model"
        assert argv[argv.index("--image") + 1] == str(attachment)
        assert argv[argv.index("--config") + 1] == 'model_reasoning_effort="low"'
        assert argv[-1] == "-" and input_text == "--untrusted-prompt" and cwd == tmp_path
        for record in records:
            yield "out", json.dumps(record)
        yield "exit", "0"

    monkeypatch.setattr(codex, "stream_lines", stream)
    req = ExecutionRequest(task_id="a", project_id="p", workspace=tmp_path, instructions="--untrusted-prompt",
                           model="selected-model", attachments=[attachment])
    events = [ev async for ev in adapter.execute(req)]
    assert [ev.kind for ev in events] == [EventKind.STARTED, EventKind.OUTPUT, EventKind.USAGE, EventKind.COMPLETED]
    assert events[-2].data == {"input_tokens": 5}
    records.pop()
    assert [ev.kind async for ev in adapter.execute(req)][-1] == EventKind.FAILED
