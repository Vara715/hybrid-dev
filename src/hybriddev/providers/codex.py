"""OpenAI Codex CLI integration using the installed executable's documented interface."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from collections.abc import AsyncIterator

from hybriddev.core.proc import run_capture, stream_lines
from hybriddev.providers.base import Capabilities, EventKind, ExecutionRequest, Provider, ProviderEvent


def classify_failure(stderr: str) -> EventKind:
    s = stderr.lower()
    if re.search(r"not logged in|log in|login required|unauthori[sz]ed|authentication", s):
        return EventKind.AUTH_REQUIRED
    if re.search(r"usage limit|quota|exceeded your", s):
        return EventKind.QUOTA_EXHAUSTED
    if re.search(r"rate limit|too many requests|429", s):
        return EventKind.RATE_LIMITED
    return EventKind.FAILED


class CodexProvider(Provider):
    _caps: Capabilities | None = None
    _exec_help = ""
    _api_auth = False

    async def discover(self) -> Capabilities:
        exe = shutil.which(self.cfg.executable)
        if not exe:
            self._caps = Capabilities(notes=[f"{self.cfg.executable!r} not found on PATH"])
            return self._caps
        ver_rc, ver, _ = await run_capture([exe, "--version"], timeout=15)
        rc, commands, _ = await run_capture([exe, "--help"], timeout=15)
        self._exec_help = ""
        if rc == 0 and re.search(r"^\s*exec\s", commands, re.M):
            help_rc, usage, _ = await run_capture([exe, "exec", "--help"], timeout=15)
            if help_rc == 0:
                self._exec_help = usage
        h = self._exec_help
        safe_exec = all(s in h for s in ("--sandbox", "read-only", "workspace-write", "stdin"))
        auth = None
        if rc == 0 and re.search(r"^\s*login\s", commands, re.M):
            login_rc, usage, _ = await run_capture([exe, "login", "--help"], timeout=10)
            if login_rc == 0 and re.search(r"^\s*status\s", usage, re.M):
                status_rc, out, err = await run_capture([exe, "login", "status"], timeout=10)
                if status_rc == 0:
                    auth = True
                    self._api_auth = "api key" in (out + err).lower()
                elif "not logged in" in (out + err).lower():
                    auth = False
        self._caps = Capabilities(
            installed=True, version=ver.strip() if ver_rc == 0 else None, authenticated=auth,
            execution="automated" if safe_exec else "unavailable",
            sandbox="yes" if safe_exec else "unknown", structured_output="yes" if "--json" in h else "unknown",
            streaming="yes" if "--json" in h else "unknown",
            session_resume="yes" if re.search(r"^\s*resume\s", h, re.M) else "unknown",
            attachments="yes" if "--image" in h else "unknown", quota_reporting="no",
            notes=["uses existing CLI authentication; installed model IDs unknown"] if safe_exec else
                  ["exec with explicit sandbox and stdin prompt support required"])
        return self._caps

    async def execute(self, req: ExecutionRequest) -> AsyncIterator[ProviderEvent]:
        caps = self._caps or await self.discover()
        if caps.execution != "automated" or req.permission_policy not in ("read-only", "workspace-write"):
            yield ProviderEvent(kind=EventKind.FAILED, text="requested Codex execution policy unavailable", data={"unsupported": True})
            return
        if self._api_auth or "CODEX_API_KEY" in os.environ:
            yield ProviderEvent(kind=EventKind.FAILED, text="subscription execution requires ChatGPT login without an API key override",
                                data={"unsupported": True})
            return
        if req.session:
            yield ProviderEvent(kind=EventKind.FAILED, text="Codex session ownership has not been verified for this task",
                                data={"unsupported": True})
            return
        argv = [self.cfg.executable, "exec", "--sandbox", req.permission_policy]
        if req.model:
            if "--model" not in self._exec_help:
                yield ProviderEvent(kind=EventKind.FAILED, text="explicit model selection unavailable", data={"unsupported": True})
                return
            argv.extend(["--model", req.model])
        if "--skip-git-repo-check" in self._exec_help and not (req.workspace / ".git").exists():
            argv.append("--skip-git-repo-check")
        effort = req.reasoning_effort if "reasoning_effort" in req.model_fields_set else self.cfg.reasoning_effort
        if effort:
            if "--config" not in self._exec_help or "model_reasoning_effort" not in self._exec_help:
                yield ProviderEvent(kind=EventKind.FAILED, text="reasoning effort unavailable", data={"unsupported": True})
                return
            argv.extend(["--config", "model_reasoning_effort=" + json.dumps(effort)])
        structured = "--json" in self._exec_help
        if structured:
            argv.append("--json")
        for path in req.attachments:
            if "--image" not in self._exec_help:
                yield ProviderEvent(kind=EventKind.FAILED, text="image input unavailable", data={"unsupported": True})
                return
            argv.extend(["--image", str(path)])
        argv.append("-")
        prompt = req.instructions + ("\n\n" + req.context if req.context else "")
        yield ProviderEvent(kind=EventKind.STARTED)
        rc, stderr = 1, ""
        completed = False
        failure = ""
        malformed = False
        async with asyncio.timeout(req.timeout):
            async for kind, val in stream_lines(argv, req.workspace, input_text=prompt):
                if kind == "err":
                    stderr = val
                elif kind == "exit":
                    rc = int(val)
                elif not structured:
                    yield ProviderEvent(kind=EventKind.OUTPUT, text=val)
                else:
                    try:
                        event = json.loads(val)
                    except ValueError:
                        malformed = True
                        continue
                    if not isinstance(event, dict):
                        malformed = True
                        continue
                    typ = event.get("type")
                    item = event.get("item")
                    if typ == "turn.completed":
                        completed = True
                        usage = event.get("usage")
                        if isinstance(usage, dict):
                            counts = {k: v for k, v in usage.items() if k.endswith("_tokens") and type(v) is int and v >= 0}
                            yield ProviderEvent(kind=EventKind.USAGE, data=counts)
                    elif typ == "turn.failed":
                        error = event.get("error")
                        failure = str(error.get("message", "Codex turn failed") if isinstance(error, dict) else "Codex turn failed")
                    elif typ == "item.completed" and isinstance(item, dict):
                        if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                            yield ProviderEvent(kind=EventKind.OUTPUT, text=item["text"])
                        elif item.get("type") == "file_change":
                            yield ProviderEvent(kind=EventKind.FILE_CHANGE, text="Codex reported a file change")
                        elif item.get("type") == "command_execution":
                            yield ProviderEvent(kind=EventKind.TOOL, text="Codex ran a command")
        if structured and not completed and not failure:
            failure = "malformed Codex JSON event" if malformed else "Codex exited without a completed turn"
        if rc == 0 and not failure:
            yield ProviderEvent(kind=EventKind.COMPLETED)
        else:
            detail = (failure + "\n" + stderr).strip()
            yield ProviderEvent(kind=classify_failure(detail), text=detail[-2000:], data={"exit_code": rc})
