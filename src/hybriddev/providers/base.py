"""Provider abstraction. Provider-specific CLI details live only inside adapters."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from hybriddev.config.settings import ProviderCfg

Support = Literal["yes", "no", "unknown"]


class Capabilities(BaseModel):
    installed: bool = False
    version: str | None = None
    authenticated: bool | None = None  # None = could not be determined
    execution: Literal["automated", "manual_handoff", "unavailable"] = "unavailable"
    structured_output: Support = "unknown"
    streaming: Support = "unknown"
    session_resume: Support = "unknown"
    attachments: Support = "unknown"
    sandbox: Support = "unknown"
    quota_reporting: Support = "no"
    models: list[str] = []
    model_details: dict[str, dict[str, Any]] = Field(default_factory=dict)
    agents: list[str] = []
    status: Literal["implemented", "experimental", "unsupported", "planned"] = "experimental"
    notes: list[str] = []


class EventKind(str, Enum):
    STARTED = "started"
    OUTPUT = "output"
    TOOL = "tool_activity"
    FILE_CHANGE = "file_change"
    APPROVAL = "approval_required"
    USAGE = "usage"
    COMPLETED = "completed"
    FAILED = "failed"
    RATE_LIMITED = "rate_limited"
    QUOTA_EXHAUSTED = "quota_exhausted"
    CANCELLED = "cancelled"
    AUTH_REQUIRED = "authentication_required"
    NEEDS_INPUT = "needs_input"
    INTERRUPTED = "interrupted"


class ProviderEvent(BaseModel):
    kind: EventKind
    text: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = None


class ExecutionRequest(BaseModel):
    task_id: str
    project_id: str
    workspace: Path
    model: str | None = None
    reasoning_effort: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,32}$")
    instructions: str
    context: str = ""
    allowed_scope: list[str] = ["**"]
    attachments: list[Path] = Field(default_factory=list)
    permission_policy: str = "workspace-write"
    timeout: float = 1800
    session: str | None = None
    role: Literal["lead", "worker", "reviewer"] | None = None


class Provider(ABC):
    name: str

    def __init__(self, name: str, cfg: ProviderCfg):
        self.name, self.cfg = name, cfg

    @abstractmethod
    async def discover(self) -> Capabilities: ...

    @abstractmethod
    def execute(self, req: ExecutionRequest) -> AsyncIterator[ProviderEvent]: ...

    async def cancel(self, task_id: str) -> None:  # best effort; orchestrator also cancels the asyncio task
        return None
