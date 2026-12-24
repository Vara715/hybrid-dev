"""Drive the OpenCode adapter against a stand-in executable (never a live provider account)."""
import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from hybriddev.config.settings import ProviderCfg, load_config
from hybriddev.providers import opencode
from hybriddev.providers.base import EventKind, ExecutionRequest
from hybriddev.providers.opencode import OpenCodeProvider
from hybriddev.providers.registry import Registry

FAKE = textwrap.dedent('''
    import json, pathlib, sys
    a = sys.argv[1:]
    if a == ["--version"]:
        print("fake-opencode 1.19.6"); sys.exit(0)
    if a == ["--help"]:
        print("Commands:\\n  opencode run [message..]\\n  opencode models [provider]\\n  opencode agent\\n  opencode providers", file=sys.stderr); sys.exit(0)
    if a == ["run", "--help"]:
        print("opencode run [message..]\\n  --format choices: default, json\\n  --agent [string]\\n  --dir [string]\\n  --model [string]\\n  --session [string]\\n  --file [array]\\n  --variant [string]\\n  --auto dangerous", file=sys.stderr); sys.exit(0)
    if a == ["models"]:
        print("opencode/free-alpha\\nopencode/free-beta"); sys.exit(0)
    if a == ["models", "--verbose"]:
        for mid in ("opencode/free-alpha", "opencode/free-beta"):
            print(mid)
            print(json.dumps({
                "id": mid,
                "cost": {"input": 0, "output": 0, "cache": {"read": 0, "write": 0}},
                "capabilities": {"toolcall": True, "reasoning": True, "input": {"text": True, "image": True}},
                "limit": {"context": 128000},
                "variants": {"low": {}, "high": {}, "max": {}},
                "status": "active",
            }))
        sys.exit(0)
    if a == ["agent", "list"]:
        print("build (primary)\\nplan (primary)\\nexplore (subagent)"); sys.exit(0)
    if a == ["auth", "list"]:
        print("0 credentials"); sys.exit(0)
    if a[:1] == ["run"]:
        prompt = sys.stdin.read()
        assert "--auto" not in a
        session = "ses_fake123"
        def emit(kind, **extra):
            print(json.dumps({"type": kind, "timestamp": 1, "sessionID": session, **extra}), flush=True)
        emit("step_start", part={"type": "step-start"})
        if "FAKE_RATE" in prompt:
            emit("error", error={"name": "APIError", "data": {"message": "429 too many requests"}})
            sys.exit(1)
        if "FAKE_QUOTA" in prompt:
            emit("error", error={"name": "APIError", "data": {"message": "usage limit exceeded"}})
            sys.exit(1)
        if "FAKE_AUTH" in prompt:
            emit("error", error={"name": "ProviderAuthError", "data": {"message": "authentication required"}})
            sys.exit(1)
        if "SESSION_RETRY" in prompt:
            if "--session" in a:
                assert a[a.index("--session") + 1] == session
                outcome = "good"
            else:
                outcome = "bad"
            pathlib.Path("hello.txt").write_text(outcome, encoding="utf-8")
            emit("text", part={"type": "text", "text": "attempted"})
            emit("step_finish", part={"type": "step-finish", "reason": "stop"})
            sys.exit(0)
        if "FAKE_NOTHING" not in prompt:
            if "WRITE_HELLO" in prompt:
                pathlib.Path("hello.txt").write_text("hi from fake opencode", encoding="utf-8")
            emit("text", part={"type": "text", "text": "working"})
            emit("tool_use", part={"type": "tool", "tool": "edit", "state": {"status": "completed"}})
            emit("step_finish", part={"type": "step-finish", "reason": "stop", "tokens": {"input": 7, "output": 3, "cache": {"read": 2}}, "cost": 0})
        sys.exit(0)
    sys.exit(2)
''')


def make_fake(tmp_path: Path, *, agents: str = "build (primary)\nplan (primary)\nexplore (subagent)", json_format: bool = True) -> str:
    script = tmp_path / "fake_opencode.py"
    text = FAKE.replace("opencode/free-alpha", "opencode/free-alpha" if json_format else "")
    if not json_format:
        text = text.replace("--format choices: default, json\\n", "--format choices: default\\n")
    text = text.replace("build (primary)\\nplan (primary)\\nexplore (subagent)", agents.replace("\n", "\\n"))
    script.write_text(text, encoding="utf-8")
    if os.name == "nt":
        wrapper = tmp_path / "opencode.cmd"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return str(wrapper)
    wrapper = tmp_path / "opencode"
    wrapper.write_text(f"#!{sys.executable}\n" + text, encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return str(wrapper)


def cfg_for(exe: str, **provider):
    return load_config(overrides={"providers": {
        "codex": {"enabled": False}, "antigravity": {"enabled": False}, "mock": {"enabled": False},
        "opencode": {"enabled": True, "executable": exe, "allow_experimental": True, **provider},
    }})


async def test_discovery_reports_verified_capabilities(tmp_path):
    cfg = cfg_for(make_fake(tmp_path))
    caps = (await Registry(cfg).discover_all())["opencode"]
    assert caps.installed and caps.version == "fake-opencode 1.19.6"
    assert caps.execution == "automated" and caps.structured_output == "yes" and caps.streaming == "yes"
    assert caps.session_resume == "yes" and caps.attachments == "yes" and caps.sandbox == "no"
    assert caps.models == ["opencode/free-alpha", "opencode/free-beta"]
    assert caps.agents == ["build", "plan"]
    assert caps.authenticated is None and caps.quota_reporting == "no"


async def test_discovery_requires_json_and_primary_agents(tmp_path):
    cfg = cfg_for(make_fake(tmp_path, json_format=False))
    caps = await Registry(cfg).discover_all()
    assert caps["opencode"].execution == "unavailable"


async def test_missing_binary_is_not_installed(tmp_path):
    cfg = cfg_for(str(tmp_path / "missing"))
    caps = (await Registry(cfg).discover_all())["opencode"]
    assert not caps.installed and caps.execution == "unavailable"


def test_resolve_executable_checks_npm_global_bin(tmp_path, monkeypatch):
    bin_dir = tmp_path / ".npm-global" / "bin"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / "opencode"
    exe.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(opencode.shutil, "which", lambda _: None)
    monkeypatch.setattr(opencode.Path, "home", classmethod(lambda cls: tmp_path))
    assert opencode._resolve_executable("opencode") == str(exe)
    assert opencode._resolve_executable(str(tmp_path / "missing" / "opencode")) is None


async def test_variant_selection_adapts_to_model_metadata(tmp_path, monkeypatch):
    cfg = cfg_for(make_fake(tmp_path), reasoning_effort="max").providers["opencode"]
    adapter = OpenCodeProvider("opencode", cfg)
    caps = await adapter.discover()
    caps.model_details["opencode/deepseek"] = {"variants": ["high", "low", "max"]}
    caps.model_details["opencode/vl"] = {"variants": ["high", "low", "xhigh"]}
    caps.model_details["opencode/novar"] = {"variants": []}
    seen = []

    async def stream(argv, cwd, *, input_text):
        seen.append(argv)
        yield "out", json.dumps({"type": "step_finish", "sessionID": "ses_v", "part": {"type": "step-finish", "reason": "stop"}})
        yield "exit", "0"

    monkeypatch.setattr(opencode, "stream_lines", stream)
    for model in ("opencode/deepseek", "opencode/vl", "opencode/novar"):
        req = ExecutionRequest(task_id="t", project_id="p", workspace=tmp_path, instructions="x", model=model)
        events = [ev async for ev in adapter.execute(req)]
        assert events[-1].kind == EventKind.COMPLETED
    assert seen[0][seen[0].index("--variant") + 1] == "max"
    assert seen[1][seen[1].index("--variant") + 1] == "xhigh"
    assert "--variant" not in seen[2]


async def test_execute_uses_plan_for_read_only_and_build_for_workspace_write(tmp_path, monkeypatch):
    adapter = OpenCodeProvider("opencode", cfg_for(make_fake(tmp_path)).providers["opencode"])
    caps = await adapter.discover()
    assert caps.execution == "automated"
    calls = []

    async def stream(argv, cwd, *, input_text):
        calls.append((argv, cwd, input_text))
        yield "out", json.dumps({"type": "step_start", "sessionID": "ses_1", "part": {"type": "step-start"}})
        yield "out", json.dumps({"type": "text", "sessionID": "ses_1", "part": {"type": "text", "text": "doing work"}})
        yield "out", json.dumps({"type": "tool_use", "sessionID": "ses_1", "part": {"type": "tool", "tool": "edit", "state": {"status": "completed"}}})
        yield "out", json.dumps({"type": "step_finish", "sessionID": "ses_1", "part": {"type": "step-finish", "reason": "stop", "tokens": {"input": 7, "output": 3, "cache": {"read": 2}}, "cost": 0}})
        yield "exit", "0"

    monkeypatch.setattr(opencode, "stream_lines", stream)
    attachment = tmp_path / "note.txt"
    attachment.write_text("note", encoding="utf-8")
    req = ExecutionRequest(task_id="t", project_id="p", workspace=tmp_path, instructions="secret prompt", context="ctx",
                           model="opencode/free-alpha", reasoning_effort="high", session="ses_old", attachments=[attachment],
                           permission_policy="read-only", role="reviewer")
    events = [ev async for ev in adapter.execute(req)]
    assert [ev.kind for ev in events] == [EventKind.STARTED, EventKind.OUTPUT, EventKind.TOOL, EventKind.USAGE, EventKind.COMPLETED]
    assert events[-1].session_id == "ses_1" and events[-1].data["session_id"] == "ses_1"
    assert events[-1].kind == EventKind.COMPLETED and events[-1].data == {"session_id": "ses_1"}
    assert events[3].data["input_tokens"] == 7 and events[3].data["output_tokens"] == 3 and events[3].data["cache_read_tokens"] == 2
    argv, cwd, prompt = calls[0]
    assert cwd == tmp_path and prompt == "secret prompt\n\nctx"
    assert argv[0].endswith("fake_opencode.py") or argv[0].endswith("opencode") or "opencode" in argv[0]
    assert argv[1:6] == ["run", "--format", "json", "--agent", "plan"]
    assert argv[argv.index("--dir") + 1] == str(tmp_path)
    assert argv[argv.index("--model") + 1] == "opencode/free-alpha"
    assert argv[argv.index("--variant") + 1] == "high"
    assert argv[argv.index("--session") + 1] == "ses_old"
    assert argv[argv.index("--file") + 1] == str(attachment)
    assert "--auto" not in argv
    assert str(attachment) not in prompt

    write_req = req.model_copy(update={"permission_policy": "workspace-write", "role": "worker"})
    [ev async for ev in adapter.execute(write_req)]
    write_argv = calls[1][0]
    assert write_argv[write_argv.index("--agent") + 1] == "build"


async def test_configured_role_agent_and_primary_validation(tmp_path, monkeypatch):
    cfg = cfg_for(make_fake(tmp_path), role_agents={"lead": "explore"}).providers["opencode"]
    adapter = OpenCodeProvider("opencode", cfg)
    await adapter.discover()
    seen = []

    async def stream(argv, cwd, *, input_text):
        seen.append(argv)
        yield "out", json.dumps({"type": "step_finish", "sessionID": "ses_x", "part": {"type": "step-finish", "reason": "stop"}})
        yield "exit", "0"

    monkeypatch.setattr(opencode, "stream_lines", stream)
    req = ExecutionRequest(task_id="t", project_id="p", workspace=tmp_path, instructions="x", role="lead")
    events = [ev async for ev in adapter.execute(req)]
    assert events[-1].kind == EventKind.FAILED and events[-1].data.get("unsupported")
    assert not seen

    cfg2 = cfg_for(make_fake(tmp_path), agent="nope").providers["opencode"]
    adapter2 = OpenCodeProvider("opencode", cfg2)
    await adapter2.discover()
    events = [ev async for ev in adapter2.execute(req)]
    assert events[-1].kind == EventKind.FAILED and "not available" in events[-1].text


async def test_completion_requires_verified_terminal_state(tmp_path, monkeypatch):
    adapter = OpenCodeProvider("opencode", cfg_for(make_fake(tmp_path)).providers["opencode"])
    await adapter.discover()

    async def run_stream(records, rc="0"):
        async def stream(argv, cwd, *, input_text):
            for record in records:
                yield "out", json.dumps(record)
            yield "exit", rc
        monkeypatch.setattr(opencode, "stream_lines", stream)
        req = ExecutionRequest(task_id="t", project_id="p", workspace=tmp_path, instructions="x")
        return [ev async for ev in adapter.execute(req)]

    session = "ses_x"
    no_terminal = await run_stream([{"type": "text", "sessionID": session, "part": {"type": "text", "text": "hi"}}])
    assert no_terminal[-1].kind == EventKind.FAILED and "without a verified completed turn" in no_terminal[-1].text
    truncated = await run_stream([{"type": "step_finish", "sessionID": session, "part": {"type": "step-finish", "reason": "length"}}])
    assert truncated[-1].kind == EventKind.FAILED and "length" in truncated[-1].text
    tool_end = await run_stream([{"type": "step_finish", "sessionID": session, "part": {"type": "step-finish", "reason": "tool-calls"}}])
    assert tool_end[-1].kind == EventKind.FAILED and "tool calls" in tool_end[-1].text
    idle = await run_stream([
        {"type": "text", "sessionID": session, "part": {"type": "text", "text": "done"}},
        {"type": "session.status", "properties": {"sessionID": session, "status": {"type": "idle"}}},
    ])
    assert idle[-1].kind == EventKind.COMPLETED
    stray = await run_stream([
        {"type": "step_finish", "sessionID": session, "part": {"type": "step-finish", "reason": "stop"}},
    ])
    assert stray[-1].kind == EventKind.COMPLETED


@pytest.mark.parametrize(("marker", "expected"), [
    ("FAKE_RATE", EventKind.RATE_LIMITED),
    ("FAKE_QUOTA", EventKind.QUOTA_EXHAUSTED),
    ("FAKE_AUTH", EventKind.AUTH_REQUIRED),
])
async def test_error_events_classify_without_burning_success(tmp_path, marker, expected):
    adapter = OpenCodeProvider("opencode", cfg_for(make_fake(tmp_path)).providers["opencode"])
    await adapter.discover()
    req = ExecutionRequest(task_id="t", project_id="p", workspace=tmp_path, instructions=marker)
    events = [ev async for ev in adapter.execute(req)]
    assert events[-1].kind == expected and "exit_code" in events[-1].data


async def test_stray_non_json_line_ignored_when_turn_completes(tmp_path, monkeypatch):
    adapter = OpenCodeProvider("opencode", cfg_for(make_fake(tmp_path)).providers["opencode"])
    await adapter.discover()

    async def stream(argv, cwd, *, input_text):
        yield "out", "warning: banner"
        yield "out", json.dumps({"type": "step_finish", "sessionID": "ses_1", "part": {"type": "step-finish", "reason": "stop"}})
        yield "exit", "0"

    monkeypatch.setattr(opencode, "stream_lines", stream)
    req = ExecutionRequest(task_id="t", project_id="p", workspace=tmp_path, instructions="x")
    events = [ev async for ev in adapter.execute(req)]
    assert events[-1].kind == EventKind.COMPLETED

    async def bad_stream(argv, cwd, *, input_text):
        yield "out", "not json"
        yield "exit", "0"

    monkeypatch.setattr(opencode, "stream_lines", bad_stream)
    events = [ev async for ev in adapter.execute(req)]
    assert events[-1].kind == EventKind.FAILED and "malformed" in events[-1].text


async def test_invalid_session_and_missing_optional_flags_fail_unsupported(tmp_path, monkeypatch):
    adapter = OpenCodeProvider("opencode", cfg_for(make_fake(tmp_path)).providers["opencode"])
    await adapter.discover()
    called = []

    async def stream(argv, cwd, *, input_text):
        called.append(argv)
        yield "exit", "0"

    monkeypatch.setattr(opencode, "stream_lines", stream)
    req = ExecutionRequest(task_id="t", project_id="p", workspace=tmp_path, instructions="x", session="-bad")
    events = [ev async for ev in adapter.execute(req)]
    assert events[-1].kind == EventKind.FAILED and events[-1].data.get("unsupported")
    assert not called


async def test_hybrid_run_routes_verifies_and_never_passes_auto(store, project, tmp_path):
    from hybriddev.core.models import Plan
    from hybriddev.core.service import submit_plan
    from hybriddev.orchestration.orchestrator import Orchestrator

    exe = make_fake(tmp_path)
    cfg = cfg_for(exe, role_models={"lead": "opencode/free-beta"})
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    plan = Plan.model_validate({"mode": "planned", "tasks": [{
        "id": "hello", "title": "hello", "description": "WRITE_HELLO", "complexity": "high", "write_scope": ["hello.txt"],
        "verify": [[sys.executable, "-c", "from pathlib import Path; assert Path('hello.txt').read_text() == 'hi from fake opencode'"]],
    }]})
    submit_plan(store, cfg, project, "hello", plan)
    await orch.run_until_idle()
    task = store.one("SELECT * FROM tasks")
    assert task["state"] == "SUCCEEDED" and task["assigned_provider"] == "opencode"
    assert task["assigned_model"] == "opencode/free-beta"
    assert (Path(task["workspace"]) / "hello.txt").read_text() == "hi from fake opencode"
    assert not (project / "hello.txt").exists()


async def test_verification_retry_resumes_same_provider_session(store, project, tmp_path):
    from hybriddev.core.models import Plan
    from hybriddev.core.service import submit_plan
    from hybriddev.orchestration.orchestrator import Orchestrator

    cfg = cfg_for(make_fake(tmp_path))
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    plan = Plan.model_validate({"mode": "planned", "tasks": [{
        "id": "retry-session", "title": "retry session", "description": "SESSION_RETRY", "write_scope": ["hello.txt"],
        "verify": [[sys.executable, "-c", "from pathlib import Path; assert Path('hello.txt').read_text() == 'good'"]],
    }]})
    submit_plan(store, cfg, project, "session", plan)
    await orch.run_until_idle()
    task = store.one("SELECT * FROM tasks")
    assert task["state"] == "SUCCEEDED" and task["attempts"] == 2
    attempt_rows = store.q("SELECT * FROM attempts ORDER BY id")
    assert len(attempt_rows) == 2
    checks = store.q("SELECT status FROM verification_results ORDER BY id")
    assert [c["status"] for c in checks] == ["failed", "passed"]
    assert store.meta_get(f"provider_session/{task['id']}/opencode")


def test_role_model_and_agent_selection_and_validation():
    cfg = ProviderCfg(executable="opencode", preferred_model="base-model",
                       role_models={"lead": "lead-model", "worker": "worker-model"},
                       role_agents={"lead": "plan", "worker": "build"}, agent="build")
    assert cfg.model_for("lead") == "lead-model" and cfg.model_for("worker") == "worker-model"
    assert cfg.model_for("reviewer") == "base-model" and cfg.model_for() == "base-model"
    assert cfg.agent_for("lead") == "plan" and cfg.agent_for("worker") == "build"
    assert cfg.agent_for("reviewer") == "build" and cfg.agent_for() == "build"
    with pytest.raises(ValueError):
        ProviderCfg(executable="opencode", role_agents={"lead": "bad agent"})
    with pytest.raises(ValueError):
        ProviderCfg(executable="opencode", role_models={"worker": "--flag"})
    with pytest.raises(ValueError):
        ProviderCfg(executable="opencode", role_models={"bogus": "model"})
