"""Deterministic mock provider for development and tests (never touches real quotas).

Directives inside the task instructions control behaviour:
  [mock:fail]  [mock:failonce]  [mock:quota]  [mock:rate:SECONDS]  [mock:auth]
  [mock:sleep:SECONDS]  [mock:write:path=content]  [mock:plan:<json>]
"""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator

from hybriddev.providers.base import Capabilities, EventKind, ExecutionRequest, Provider, ProviderEvent
from hybriddev.security.policy import resolve_inside


class MockProvider(Provider):
    calls: dict[str, int] = {}

    async def discover(self) -> Capabilities:
        return Capabilities(installed=True, version="mock-1", authenticated=True, execution="automated",
                            structured_output="yes", streaming="yes", session_resume="no", attachments="no",
                            sandbox="no", quota_reporting="no", models=["mock-model"], status="implemented",
                            notes=["deterministic test double; no real model is invoked"])

    async def execute(self, req: ExecutionRequest) -> AsyncIterator[ProviderEvent]:
        n = MockProvider.calls[req.task_id] = MockProvider.calls.get(req.task_id, 0) + 1
        text = req.instructions
        yield ProviderEvent(kind=EventKind.STARTED, text="mock start")
        if text.startswith("ROLE: REVIEWER"):  # review mode: only review directives apply
            if "[mock:review:quota]" in text:
                yield ProviderEvent(kind=EventKind.QUOTA_EXHAUSTED, text="mock reviewer: quota exhausted")
                return
            m = re.search(r"\[mock:review:(approve|reject):([^\]]*)\]", text)
            verdict = "changes_requested" if m and m.group(1) == "reject" else "approve"
            findings = [m.group(2)] if m and m.group(1) == "reject" else []
            yield ProviderEvent(kind=EventKind.OUTPUT, text=json.dumps({"verdict": verdict, "findings": findings}))
            yield ProviderEvent(kind=EventKind.COMPLETED, text="mock review done")
            return
        if m := re.search(r"\[mock:sleep:([\d.]+)\]", text):
            await asyncio.sleep(float(m.group(1)))
        if "[mock:auth]" in text:
            yield ProviderEvent(kind=EventKind.AUTH_REQUIRED, text="mock: not logged in")
            return
        if "[mock:quota]" in text:
            yield ProviderEvent(kind=EventKind.QUOTA_EXHAUSTED, text="mock: quota exhausted")
            return
        if m := re.search(r"\[mock:rate:(\d+)\]", text):
            yield ProviderEvent(kind=EventKind.RATE_LIMITED, text="mock: rate limited", data={"retry_after": int(m.group(1))})
            return
        if "[mock:fail]" in text or ("[mock:failonce]" in text and n == 1):
            yield ProviderEvent(kind=EventKind.FAILED, text="mock: simulated implementation failure")
            return
        yield ProviderEvent(kind=EventKind.OUTPUT, text="mock working...")
        for rel, content in re.findall(r"\[mock:write:([^=\]]+)=([^\]]*)\]", text):
            target = resolve_inside(req.workspace, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content.replace("\\n", "\n"), encoding="utf-8")
            yield ProviderEvent(kind=EventKind.FILE_CHANGE, text=rel)
        if m := re.search(r"\[mock:plan:(\{.*\})\]", text, re.DOTALL):
            yield ProviderEvent(kind=EventKind.OUTPUT, text=m.group(1))
        yield ProviderEvent(kind=EventKind.USAGE, data={"calls": n})
        yield ProviderEvent(kind=EventKind.COMPLETED, text="mock done")
