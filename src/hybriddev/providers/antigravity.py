"""Google Antigravity CLI headless execution and manual task handoff."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

from hybriddev.core.proc import run_capture
from hybriddev.providers.base import Capabilities, EventKind, ExecutionRequest, Provider, ProviderEvent
from hybriddev.security.policy import redact, resolve_inside

_REQUIRED = {"--print", "--sandbox", "--disable-slash-commands", "--output-format", "--mode", "--settings"}


def _failure(message: str) -> EventKind:
    message = message.lower()
    if re.search(r"authentication required|not (?:logged|signed) in|unauthenticated", message):
        return EventKind.AUTH_REQUIRED
    if re.search(r"quota (?:exhausted|exceeded|reached)|exceeded.{0,30}quota|out of (?:ai )?credits", message):
        return EventKind.QUOTA_EXHAUSTED
    if re.search(r"too many requests|rate.limit|\b429\b", message):
        return EventKind.RATE_LIMITED
    return EventKind.FAILED


def _handoff(req: ExecutionRequest) -> ProviderEvent:
    if not re.fullmatch(r"[\w.-]+", req.task_id):
        return ProviderEvent(kind=EventKind.FAILED, text="Invalid task ID for a manual handoff.")
    folder = resolve_inside(req.workspace, ".hybriddev/handoffs")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{req.task_id}.md"
    content = (f"# HybridDev handoff: {req.task_id}\n\nWrite scope: {', '.join(req.allowed_scope)}\n"
               f"Workspace: {req.workspace}\nRequested model: {req.model or 'provider default'}\n\n"
               f"## Task\n{req.instructions}\n\n## Context\n{req.context}\n")
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, encoding="utf-8", delete=False) as tmp:
        tmp.write(content)
    try:
        os.replace(tmp.name, target)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return ProviderEvent(kind=EventKind.APPROVAL,
                         text=f"Manual handoff: complete the task described in {target}, then approve to run verification.",
                         data={"handoff_file": str(target)})


class AntigravityProvider(Provider):
    async def _probe(self) -> tuple[str | None, Capabilities, set[str]]:
        exe = shutil.which(self.cfg.executable)
        caps = Capabilities(installed=bool(exe), execution="manual_handoff")
        if not exe:
            caps.notes.append("Executable unavailable. Manual handoff is available.")
            return None, caps, set()
        version, help_result = await asyncio.gather(run_capture([exe, "--version"], timeout=10),
                                                  run_capture([exe, "--help"], timeout=10))
        if version[0] == 0:
            caps.version = (version[1] or version[2]).strip()[:200] or None
        help_text = "\n".join(help_result[1:]) if help_result[0] == 0 else ""
        flags = set(re.findall(r"^\s*(--[\w-]+)\s", help_text, re.M))
        if _REQUIRED <= flags and re.search(r"^\s*--output-format\s+.*\bjson\b", help_text, re.M):
            caps.execution = "automated"
            caps.structured_output = "yes"
            caps.streaming = "no"  # this adapter consumes the final JSON object
            caps.session_resume = "yes" if "--conversation" in flags else "no"
            caps.sandbox = "yes"
            caps.notes.append("Requests native terminal sandbox. Host support determines containment. "
                              "Read-only requests are unsupported. Account models and quota have not been queried.")
        else:
            caps.notes.append("Required headless, JSON or permission controls unavailable. Use manual handoff.")
        return exe, caps, flags

    async def discover(self) -> Capabilities:
        _, caps, _ = await self._probe()
        return caps

    async def execute(self, req: ExecutionRequest) -> AsyncIterator[ProviderEvent]:
        if req.permission_policy != "workspace-write":
            yield ProviderEvent(kind=EventKind.FAILED, text=f"Unsupported permission policy: {req.permission_policy}",
                                data={"unsupported": True})
            return
        exe, caps, flags = await self._probe()
        if not exe or caps.execution == "manual_handoff":
            yield ProviderEvent(kind=EventKind.STARTED)
            yield _handoff(req)
            return
        if "GEMINI_API_KEY" in os.environ or "AGY_ADC_AUTH" in os.environ:
            yield ProviderEvent(kind=EventKind.FAILED, text="Subscription execution requires an environment without "
                                "Gemini API key or ADC authentication overrides.", data={"unsupported": True})
            return
        argv = [exe, "--sandbox", "--mode", "accept-edits", "--disable-slash-commands", "--settings",
                '{"useG1Credits":false,"toolPermission":"proceed-in-sandbox","allowNonWorkspaceAccess":false}', "--output-format", "json"]
        effort = req.reasoning_effort if "reasoning_effort" in req.model_fields_set else self.cfg.reasoning_effort
        for flag, value in (("--model", req.model), ("--effort", effort), ("--conversation", req.session)):
            if value is None:
                continue
            if flag not in flags:
                yield ProviderEvent(kind=EventKind.FAILED, text=f"Installed CLI lacks {flag}", data={"unsupported": True})
                return
            argv.extend([flag, value])
        prompt = req.instructions + ("\n\n" + req.context if req.context else "")
        yield ProviderEvent(kind=EventKind.STARTED)
        rc, out, err = await run_capture([*argv, "--print", prompt], req.workspace, timeout=req.timeout)
        try:
            result = json.loads(out)
        except (ValueError, RecursionError):
            result = {}
        if not isinstance(result, dict):
            result = {}
        status = result.get("status")
        if status == "WAITING":
            yield ProviderEvent(kind=EventKind.NEEDS_INPUT, text="Antigravity needs operator input. Inspect the task before resuming.")
            return
        if status == "INTERRUPTED":
            yield ProviderEvent(kind=EventKind.INTERRUPTED, text="Antigravity turn was interrupted.")
            return
        if status == "CANCELED":
            yield ProviderEvent(kind=EventKind.CANCELLED, text="Antigravity cancelled the turn.")
            return
        response = result.get("response")
        if rc != 0 or status != "SUCCESS" or not isinstance(response, str):
            error = result.get("error")
            message = error if isinstance(error, str) and error else err or "Missing or invalid terminal response."
            yield ProviderEvent(kind=_failure(message), text=redact(message)[-2000:], data={"exit_code": rc})
            return
        if not response.strip():
            yield ProviderEvent(
                kind=EventKind.FAILED,
                text="Antigravity returned an empty response (a tool action may have been denied in print mode or the terminal sandbox may be unavailable).",
                data={"exit_code": rc, "empty_response": True},
            )
            return
        yield ProviderEvent(kind=EventKind.OUTPUT, text=response)
        usage = result.get("usage")
        if isinstance(usage, dict):
            tokens = {key: usage[key] for key in ("input_tokens", "output_tokens", "total_tokens")
                      if type(usage.get(key)) is int and usage[key] >= 0}
            if tokens:
                yield ProviderEvent(kind=EventKind.USAGE, data=tokens)
        yield ProviderEvent(kind=EventKind.COMPLETED)
