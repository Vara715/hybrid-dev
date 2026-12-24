"""Domain models: task state machine and plan schema."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TaskState(str, Enum):
    CREATED = "CREATED"
    PLANNING = "PLANNING"
    BLOCKED = "BLOCKED"
    READY = "READY"
    QUEUED = "QUEUED"
    ASSIGNED = "ASSIGNED"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    REVIEWING = "REVIEWING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    WAITING_QUOTA = "WAITING_QUOTA"
    RETRY_PENDING = "RETRY_PENDING"
    ESCALATED = "ESCALATED"
    PAUSED = "PAUSED"
    INTERRUPTED = "INTERRUPTED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    ROLLED_BACK = "ROLLED_BACK"


S = TaskState
TRANSITIONS: dict[TaskState, set[TaskState]] = {
    S.CREATED: {S.PLANNING, S.BLOCKED, S.READY, S.CANCELLED},
    S.PLANNING: {S.READY, S.BLOCKED, S.FAILED, S.CANCELLED},
    S.BLOCKED: {S.READY, S.FAILED, S.CANCELLED},
    S.READY: {S.QUEUED, S.ASSIGNED, S.WAITING_QUOTA, S.PAUSED, S.CANCELLED, S.BLOCKED, S.FAILED},
    S.QUEUED: {S.ASSIGNED, S.WAITING_QUOTA, S.PAUSED, S.CANCELLED, S.READY},
    S.WAITING_QUOTA: {S.READY, S.ASSIGNED, S.CANCELLED, S.PAUSED},
    S.ASSIGNED: {S.RUNNING, S.READY, S.WAITING_QUOTA, S.INTERRUPTED, S.CANCELLED, S.PAUSED, S.FAILED},
    S.RUNNING: {S.VERIFYING, S.RETRY_PENDING, S.WAITING_QUOTA, S.WAITING_APPROVAL, S.INTERRUPTED,
                S.FAILED, S.CANCELLED, S.PAUSED, S.ESCALATED},
    S.VERIFYING: {S.REVIEWING, S.SUCCEEDED, S.RETRY_PENDING, S.ESCALATED, S.FAILED,
                  S.WAITING_APPROVAL, S.INTERRUPTED, S.CANCELLED},
    S.REVIEWING: {S.SUCCEEDED, S.RETRY_PENDING, S.ESCALATED, S.WAITING_APPROVAL, S.FAILED, S.INTERRUPTED, S.CANCELLED},
    S.WAITING_APPROVAL: {S.VERIFYING, S.READY, S.SUCCEEDED, S.REVIEWING, S.CANCELLED, S.FAILED, S.RETRY_PENDING},
    S.RETRY_PENDING: {S.READY, S.ESCALATED, S.FAILED, S.CANCELLED},
    S.ESCALATED: {S.READY, S.FAILED, S.CANCELLED},
    S.PAUSED: {S.READY, S.CANCELLED},
    S.INTERRUPTED: {S.READY, S.FAILED, S.CANCELLED, S.ROLLED_BACK},
    S.SUCCEEDED: {S.ROLLED_BACK},
    S.FAILED: {S.READY, S.BLOCKED, S.ROLLED_BACK},
    S.CANCELLED: set(),
    S.ROLLED_BACK: {S.READY},
}
TERMINAL = {S.SUCCEEDED, S.FAILED, S.CANCELLED, S.ROLLED_BACK}
ACTIVE = {S.ASSIGNED, S.RUNNING, S.VERIFYING, S.REVIEWING}


class InvalidTransition(Exception):
    pass


Level = Literal["low", "medium", "high"]


class PlanTask(BaseModel):
    """Strict schema every task (user-, workflow- or AI-generated) must satisfy."""
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)
    category: str = "implementation"
    complexity: Level = "medium"
    risk: Level = "low"
    role: Literal["lead", "worker", "reviewer"] | None = None
    dependencies: list[str] = []
    files: list[str] = []
    write_scope: list[str] = ["**"]
    acceptance: list[str] = []
    verify: list[list[str]] = []  # each command is an argv array; never a shell string
    preferred_provider: str | None = None
    requires: list[Literal["vision", "reasoning", "tools", "long_context"]] = []
    estimated_context_tokens: int | None = Field(None, ge=1)
    review: Literal["auto", "required"] = "auto"  # "required" forces an agent review regardless of risk
    requires_approval: bool = False          # explicit approval gate before the task may be marked successful
    max_attempts: int | None = Field(None, ge=1, le=10)  # per-task retry policy override

    @field_validator("files", "write_scope")
    @classmethod
    def _safe_paths(cls, v: list[str]) -> list[str]:
        for p in v:
            if p.startswith(("/", "\\")) or ".." in p.replace("\\", "/").split("/") or (len(p) > 1 and p[1] == ":"):
                raise ValueError(f"unsafe path or pattern: {p!r}")
        return v

    @field_validator("verify")
    @classmethod
    def _argv(cls, v: list[list[str]]) -> list[list[str]]:
        for cmd in v:
            if not cmd or not all(isinstance(a, str) for a in cmd):
                raise ValueError("verify commands must be non-empty argument arrays")
        return v


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["direct", "planned", "project"]
    tasks: list[PlanTask] = Field(min_length=1)
