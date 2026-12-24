"""OpenCode CLI integration using the installed executable's JSON event interface."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

from hybriddev.core.proc import run_capture, stream_lines
from hybriddev.providers.base import Capabilities, EventKind, ExecutionRequest, Provider, ProviderEvent
from hybriddev.security.policy import redact

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_AGENT_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$")
_AGENT_LINE = re.compile(r"^\s*([A-Za-z0-9_][A-Za-z0-9_.:-]*)\s+\((primary|subagent|all)\)\s*$", re.M)
_MODEL_LINE = re.compile(r"^[A-Za-z0-9_.:@+-]+(?:/[A-Za-z0-9_.:@+-]+)+$")


def _strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def _number(value: object) -> float | None:
    import math

    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def _model_metadata(model: str, obj: dict) -> dict:
    cost = obj.get("cost") if isinstance(obj.get("cost"), dict) else {}
    input_cost, output_cost = _number(cost.get("input")), _number(cost.get("output"))
    pricing = "unknown"
    if input_cost is not None and output_cost is not None:
        unknown_cache = False
        values = [input_cost, output_cost]
        cache = cost.get("cache") if isinstance(cost.get("cache"), dict) else {}
        for key in ("read", "write"):
            if key in cache:
                parsed = _number(cache[key])
                if parsed is None:
                    unknown_cache = True
                else:
                    values.append(parsed)
        if unknown_cache:
            pricing = "unknown"
        elif all(v == 0 for v in values):
            pricing = "verified_free"
        elif any(v > 0 for v in values):
            pricing = "verified_paid"
    caps = obj.get("capabilities") if isinstance(obj.get("capabilities"), dict) else {}
    def support(value: object) -> str:
        return "yes" if value is True else "no" if value is False else "unknown"
    inputs = caps.get("input") if isinstance(caps.get("input"), dict) else {}
    input_types = [name for name, enabled in inputs.items() if enabled is True] or ["text"]
    limit = obj.get("limit") if isinstance(obj.get("limit"), dict) else {}
    context = limit.get("context")
    variants = obj.get("variants") if isinstance(obj.get("variants"), dict) else {}
    return {
        "name": obj.get("name") if isinstance(obj.get("name"), str) else None,
        "pricing_status": pricing,
        "free": pricing == "verified_free",
        "tool_calling": support(caps.get("toolcall")),
        "reasoning": support(caps.get("reasoning")),
        "input_types": input_types,
        "context_limit": context if type(context) is int and context > 0 else None,
        "variants": sorted(variants),
        "provider_status": obj.get("status") if isinstance(obj.get("status"), str) else None,
        "release_date": obj.get("release_date") if isinstance(obj.get("release_date"), str) else None,
    }


def parse_model_catalog(text: str) -> tuple[list[str], dict[str, dict]]:
    cleaned = _strip_ansi(text)
    matches = list(re.finditer(r"(?m)^\s*([A-Za-z0-9_.:@+-]+/[A-Za-z0-9_.:@+-]+)\s*$", cleaned))
    models: list[str] = []
    details: dict[str, dict] = {}
    decoder = json.JSONDecoder()
    for index, match in enumerate(matches):
        model = match.group(1)
        if model not in models:
            models.append(model)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(cleaned)
        segment = cleaned[match.end():end]
        brace = segment.find("{")
        if brace < 0:
            continue
        try:
            obj, _ = decoder.raw_decode(segment[brace:])
        except ValueError:
            continue
        if isinstance(obj, dict):
            details[model] = _model_metadata(model, obj)
    return models, details


def classify_failure(message: str, error_name: str = "") -> EventKind:
    text = f"{error_name} {message}".lower()
    if re.search(r"providerautherror|authentication|not logged in|login required|unauthori[sz]ed|invalid api key|api key|no credentials|\b401\b", text):
        return EventKind.AUTH_REQUIRED
    if re.search(r"quota|usage limit|insufficient balance|insufficient credits|credit balance|billing|budget exceeded|exceeded your|\b402\b", text):
        return EventKind.QUOTA_EXHAUSTED
    if re.search(r"rate.?limit|too many requests|\b429\b|overloaded", text):
        return EventKind.RATE_LIMITED
    return EventKind.FAILED


def _error_details(event: dict) -> tuple[str, str]:
    error = event.get("error")
    if error is None and isinstance(event.get("properties"), dict):
        error = event["properties"].get("error")
    if isinstance(error, dict):
        name = error.get("name") if isinstance(error.get("name"), str) else ""
        raw_data = error.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        message = data.get("message")
        if not isinstance(message, str) or not message:
            message = raw_data if isinstance(raw_data, str) else ""
        if not isinstance(message, str) or not message:
            message = error.get("message") if isinstance(error.get("message"), str) else ""
        if not message:
            message = name or "OpenCode reported an error"
        return name, message
    if isinstance(error, str) and error:
        return "", error
    message = event.get("message") if isinstance(event.get("message"), str) else ""
    return "", message or "OpenCode reported an error"


def _session_from(event: dict) -> str | None:
    for container in (event, event.get("part"), event.get("properties")):
        if not isinstance(container, dict):
            continue
        for key in ("sessionID", "session_id"):
            value = container.get(key)
            if isinstance(value, str) and _SESSION_ID.fullmatch(value):
                return value
    return None


def _nonneg_int(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _token_usage(part: dict) -> dict[str, int | float]:
    tokens = part.get("tokens") if isinstance(part.get("tokens"), dict) else {}
    data: dict[str, int | float] = {}
    for keys, name in (
        (("input", "input_tokens", "inputTokens"), "input_tokens"),
        (("output", "output_tokens", "outputTokens"), "output_tokens"),
        (("reasoning", "reasoning_tokens", "reasoningTokens"), "reasoning_tokens"),
    ):
        for key in keys:
            count = _nonneg_int(tokens.get(key))
            if count is not None:
                data[name] = count
                break
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    for keys, name in (
        (("read", "cache_read_tokens", "cacheReadTokens"), "cache_read_tokens"),
        (("write", "cache_write_tokens", "cacheWriteTokens"), "cache_write_tokens"),
    ):
        for key in keys:
            count = _nonneg_int(cache.get(key) if key in cache else tokens.get(key))
            if count is not None:
                data[name] = count
                break
    cost = part.get("cost")
    if type(cost) in (int, float) and cost >= 0:
        data["cost"] = cost
    return data


def _resolve_executable(executable: str) -> str | None:
    """Resolve an executable from PATH, falling back to common user-local npm/bin directories."""
    if found := shutil.which(executable):
        return found
    if os.sep in executable or (os.altsep and os.altsep in executable):
        return None
    home = Path.home()
    candidates = [executable]
    if os.name == "nt" and not Path(executable).suffix:
        candidates = [executable + ext for ext in (".cmd", ".exe", ".bat")]
    for directory in (home / ".npm-global" / "bin", home / ".local" / "bin"):
        for name in candidates:
            path = directory / name
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return None


class OpenCodeProvider(Provider):
    _caps: Capabilities | None = None
    _run_flags: set[str] = set()
    _agents: dict[str, str] = {}
    _primary: list[str] = []

    async def discover(self) -> Capabilities:
        exe = _resolve_executable(self.cfg.executable)
        self._run_flags, self._agents, self._primary = set(), {}, []
        if not exe:
            self._caps = Capabilities(notes=[f"{self.cfg.executable!r} not found on PATH"])
            return self._caps

        ver_rc, ver_out, _ = await run_capture([exe, "--version"], timeout=15)
        top_rc, top_out, top_err = await run_capture([exe, "--help"], timeout=15)
        top = _strip_ansi(top_out + "\n" + top_err) if top_rc == 0 else ""
        version = None
        if ver_rc == 0:
            version = (_strip_ansi(ver_out).strip().splitlines() or [""])[0][:200] or None

        run_help, run_rc = "", 2
        if re.search(r"^\s*(?:opencode\s+)?run\b", top, re.M):
            run_rc, usage, usage_err = await run_capture([exe, "run", "--help"], timeout=15)
            if run_rc == 0:
                run_help = _strip_ansi(usage + "\n" + usage_err)
        flags = set(re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]*)", run_help)) if run_help else set()
        self._run_flags = flags
        json_format = "--format" in flags and re.search(r"--format[\s\S]{0,300}?\bjson\b", run_help) is not None

        models: list[str] = []
        model_details: dict[str, dict] = {}
        if re.search(r"^\s*(?:opencode\s+)?models\b", top, re.M):
            mrc, mout, _ = await run_capture([exe, "models"], timeout=20)
            if mrc == 0:
                for line in _strip_ansi(mout).splitlines():
                    token = line.strip()
                    if token and _MODEL_LINE.fullmatch(token) and token not in models:
                        models.append(token)
            vrc, vout, verr = await run_capture([exe, "models", "--verbose"], timeout=30)
            if vrc == 0:
                catalogued, parsed = parse_model_catalog(vout + "\n" + verr)
                if catalogued:
                    models = catalogued
                    model_details = parsed

        agents: dict[str, str] = {}
        if re.search(r"^\s*(?:opencode\s+)?agent\b", top, re.M):
            arc, aout, _ = await run_capture([exe, "agent", "list"], timeout=20)
            if arc == 0:
                for name, mode in _AGENT_LINE.findall(_strip_ansi(aout)):
                    agents[name] = mode
        self._agents = agents
        self._primary = [name for name, mode in agents.items() if mode in ("primary", "all")]

        auth: bool | None = None
        credential_zero = False
        if re.search(r"^\s*(?:opencode\s+)?(?:providers|auth)\b", top, re.M):
            auth_rc, auth_out, auth_err = await run_capture([exe, "auth", "list"], timeout=10)
            if auth_rc == 0:
                inventory = _strip_ansi(auth_out + "\n" + auth_err)
                match = re.search(r"(\d+)\s+credentials?\b", inventory, re.I)
                if match:
                    count = int(match.group(1))
                    if count > 0:
                        auth = True
                    else:
                        credential_zero = True
                elif re.search(r"\bno credentials\b", inventory, re.I):
                    credential_zero = True

        automated = bool(run_rc == 0 and json_format and "--agent" in flags and self._primary)
        notes: list[str] = []
        if automated:
            notes.append("uses the installed OpenCode CLI and its existing authentication; never passes --auto")
            notes.append("read-only requests use the native plan agent; workspace-write uses build or a configured primary agent")
            if credential_zero:
                notes.append("0 stored credentials reported; free models may still be usable")
        else:
            missing = []
            if not top or not re.search(r"^\s*(?:opencode\s+)?run\b", top, re.M):
                missing.append("run subcommand")
            else:
                if not json_format:
                    missing.append("--format json")
                if "--agent" not in flags:
                    missing.append("--agent")
                if not self._primary:
                    missing.append("primary agent inventory")
            notes.append("automated OpenCode execution requires " + ", ".join(missing or ["a verified CLI interface"]))

        self._caps = Capabilities(
            installed=True, version=version, authenticated=auth,
            execution="automated" if automated else "unavailable",
            structured_output="yes" if json_format else "unknown",
            streaming="yes" if json_format else "unknown",
            session_resume="yes" if "--session" in flags else "unknown",
            attachments="yes" if "--file" in flags else "unknown",
            sandbox="no", quota_reporting="no", models=models, model_details=model_details,
            agents=self._primary, notes=notes,
        )
        return self._caps

    def _choose_agent(self, req: ExecutionRequest) -> tuple[str | None, str]:
        if req.permission_policy == "read-only":
            return ("plan", "") if "plan" in self._primary else (None, "read-only execution requires the native plan agent")
        if req.permission_policy != "workspace-write":
            return None, f"Unsupported permission policy: {req.permission_policy}"
        configured = self.cfg.agent_for(req.role)
        candidate = configured or "build"
        if not _AGENT_NAME.fullmatch(candidate):
            return None, f"Invalid OpenCode agent name: {candidate!r}"
        if candidate not in self._agents:
            return None, f"OpenCode agent {candidate!r} is not available"
        if candidate not in self._primary:
            return None, f"OpenCode agent {candidate!r} is not a primary agent"
        return candidate, ""

    async def execute(self, req: ExecutionRequest) -> AsyncIterator[ProviderEvent]:
        caps = self._caps or await self.discover()
        if not caps.installed:
            yield ProviderEvent(kind=EventKind.FAILED, text="OpenCode executable unavailable", data={"unsupported": True})
            return
        if caps.execution != "automated":
            yield ProviderEvent(kind=EventKind.FAILED, text="OpenCode automated execution is unavailable", data={"unsupported": True})
            return
        exe = _resolve_executable(self.cfg.executable)
        if not exe:
            yield ProviderEvent(kind=EventKind.FAILED, text="OpenCode executable unavailable", data={"unsupported": True})
            return
        if req.permission_policy not in ("read-only", "workspace-write"):
            yield ProviderEvent(kind=EventKind.FAILED, text=f"Unsupported permission policy: {req.permission_policy}", data={"unsupported": True})
            return
        agent, problem = self._choose_agent(req)
        if agent is None:
            yield ProviderEvent(kind=EventKind.FAILED, text=problem, data={"unsupported": True})
            return
        argv = [exe, "run", "--format", "json", "--agent", agent]
        if "--dir" in self._run_flags:
            argv.extend(["--dir", str(req.workspace)])
        if req.model is not None:
            if "--model" not in self._run_flags:
                yield ProviderEvent(kind=EventKind.FAILED, text="explicit model selection unavailable", data={"unsupported": True})
                return
            argv.extend(["--model", req.model])
        effort = req.reasoning_effort if "reasoning_effort" in req.model_fields_set else self.cfg.reasoning_effort
        if effort:
            if "--variant" not in self._run_flags:
                yield ProviderEvent(kind=EventKind.FAILED, text="reasoning effort unavailable", data={"unsupported": True})
                return
            details = caps.model_details.get(req.model) if req.model else None
            variants = details.get("variants") if isinstance(details, dict) else None
            if isinstance(variants, list):
                if effort in variants:
                    selected_effort: str | None = effort
                elif effort == "max":
                    selected_effort = next((v for v in ("xhigh", "high") if v in variants), None)
                else:
                    selected_effort = None
            else:
                selected_effort = effort
            if selected_effort:
                argv.extend(["--variant", selected_effort])
        if req.session:
            if "--session" not in self._run_flags:
                yield ProviderEvent(kind=EventKind.FAILED, text="session resume unavailable", data={"unsupported": True})
                return
            if not _SESSION_ID.fullmatch(req.session):
                yield ProviderEvent(kind=EventKind.FAILED, text="invalid OpenCode session id", data={"unsupported": True})
                return
            argv.extend(["--session", req.session])
        for path in req.attachments:
            if "--file" not in self._run_flags:
                yield ProviderEvent(kind=EventKind.FAILED, text="file attachment unavailable", data={"unsupported": True})
                return
            argv.extend(["--file", str(path)])

        prompt = req.instructions + ("\n\n" + req.context if req.context else "")
        session_id: str | None = req.session
        saw_event = False

        def event(kind: EventKind, text: str = "", data: dict | None = None) -> ProviderEvent:
            payload = dict(data or {})
            if session_id:
                payload.setdefault("session_id", session_id)
            return ProviderEvent(kind=kind, text=text, data=payload, session_id=session_id)

        yield event(EventKind.STARTED)
        rc, stderr, failure, error_name, malformed = 1, "", "", "", False
        saw_idle = saw_finish = saw_output = saw_tool = False
        finish_reasons: list[str] = []
        async with asyncio.timeout(req.timeout):
            async for kind, val in stream_lines(argv, req.workspace, input_text=prompt):
                if kind == "err":
                    stderr = val
                    continue
                if kind == "exit":
                    rc = int(val)
                    continue
                try:
                    parsed = json.loads(val)
                except ValueError:
                    malformed = True
                    continue
                if not isinstance(parsed, dict):
                    malformed = True
                    continue
                saw_event = True
                found = _session_from(parsed)
                if found:
                    session_id = found
                typ = parsed.get("type")
                if typ in ("error", "session.error"):
                    name, message = _error_details(parsed)
                    error_name = name or error_name
                    failure = (failure + "\n" if failure else "") + message
                    continue
                if typ == "session.status":
                    props = parsed.get("properties") if isinstance(parsed.get("properties"), dict) else {}
                    status = props.get("status") if isinstance(props, dict) else None
                    if isinstance(status, dict) and status.get("type") == "idle":
                        saw_idle = True
                    continue
                if typ == "permission.asked":
                    props = parsed.get("properties") if isinstance(parsed.get("properties"), dict) else parsed
                    permission = str(props.get("permission", "permission"))[:80]
                    saw_tool = True
                    yield event(EventKind.TOOL, text=f"OpenCode permission request auto-rejected: {permission}",
                                data={"permission": permission, "auto_rejected": True})
                    continue
                part = parsed.get("part")
                if not isinstance(part, dict):
                    continue
                if typ == "text":
                    text = part.get("text")
                    if isinstance(text, str) and text.strip():
                        saw_output = True
                        yield event(EventKind.OUTPUT, text=text)
                elif typ == "tool_use":
                    state = part.get("state") if isinstance(part.get("state"), dict) else {}
                    status = state.get("status")
                    if status in ("completed", "error"):
                        tool = str(part.get("tool") or "tool")[:80]
                        saw_tool = True
                        yield event(EventKind.TOOL, text=f"OpenCode tool {tool} {status}",
                                    data={"tool": tool, "status": status})
                elif typ == "step_finish":
                    saw_finish = True
                    reason = part.get("reason")
                    if isinstance(reason, str):
                        finish_reasons.append(reason)
                    usage = _token_usage(part)
                    if usage:
                        yield event(EventKind.USAGE, data=usage)

        last_reason = finish_reasons[-1] if finish_reasons else None
        completed = last_reason == "stop" or (
            saw_idle and last_reason in (None, "stop") and (saw_finish or saw_output or saw_tool)
        )
        if rc == 0 and not failure and completed:
            yield event(EventKind.COMPLETED)
            return
        if not failure:
            if last_reason in ("length", "content-filter", "error"):
                failure = f"OpenCode turn ended with finish reason {last_reason}"
            elif last_reason == "tool-calls":
                failure = "OpenCode ended after tool calls without a completed turn"
            elif rc != 0:
                failure = f"OpenCode exited with status {rc}"
            elif malformed and not saw_event:
                failure = "malformed OpenCode JSON event"
            else:
                failure = "OpenCode exited without a verified completed turn"
        detail = f"{failure}\n{stderr}".strip()
        data = {"exit_code": rc}
        if error_name:
            data["error_name"] = error_name
        yield event(classify_failure(detail, error_name), text=redact(detail)[-2000:], data=data)
