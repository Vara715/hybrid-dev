"""Plan validation (strict schema + DAG checks) and deterministic request classification."""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from hybriddev.core.models import Plan, PlanTask


class PlanError(ValueError):
    pass


def validate_tasks(tasks: list[PlanTask], extra_deps: set[str] = frozenset()) -> None:
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise PlanError("duplicate task ids")
    if clash := (set(ids) & extra_deps):
        raise PlanError(f"duplicate task id(s) already in run: {sorted(clash)}")
    known = set(ids) | extra_deps
    for t in tasks:
        for d in t.dependencies:
            if d not in known:
                raise PlanError(f"task {t.id!r} depends on missing task {d!r}")
            if d == t.id:
                raise PlanError(f"task {t.id!r} depends on itself")
    # Kahn's algorithm: reject cycles among new tasks (extra_deps are already validated prior tasks)
    indeg = {t.id: sum(1 for d in t.dependencies if d not in extra_deps) for t in tasks}
    children: dict[str, list[str]] = {t.id: [] for t in tasks}
    for t in tasks:
        for d in t.dependencies:
            if d not in extra_deps:
                children[d].append(t.id)
    queue = [i for i, n in indeg.items() if n == 0]
    seen = 0
    while queue:
        n = queue.pop()
        seen += 1
        for c in children[n]:
            indeg[c] -= 1
            if indeg[c] == 0:
                queue.append(c)
    if seen != len(tasks):
        raise PlanError("circular dependency detected")


def parse_plan(data: Any, *, extra_deps: set[str] = frozenset()) -> Plan:
    """Validate an untrusted plan (e.g. produced by an AI agent). Raises PlanError."""
    try:
        plan = Plan.model_validate(data)
    except ValidationError as e:
        raise PlanError(f"malformed plan: {e}") from e
    validate_tasks(plan.tasks, extra_deps)
    return plan


def parse_plan_text(text: str, *, extra_deps: set[str] = frozenset()) -> Plan:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise PlanError("no JSON object found in plan output")
    try:
        return parse_plan(json.loads(m.group(0)), extra_deps=extra_deps)
    except json.JSONDecodeError as e:
        raise PlanError(f"invalid JSON: {e}") from e


_PROJECT_HINTS = re.compile(r"\b(from scratch|full[- ]stack|platform|architecture|complete (app|project)|entire|end[- ]to[- ]end|microservice)\b", re.IGNORECASE)
_PLANNED_HINTS = re.compile(r"\b(feature|implement|refactor|add .+ and|migrate|integrate|support|redesign|bug)\b", re.IGNORECASE)


def classify(prompt: str) -> str:
    """Deterministic mode selection - no model call."""
    words = len(prompt.split())
    if words > 250 or _PROJECT_HINTS.search(prompt):
        return "project"
    if words > 25 or _PLANNED_HINTS.search(prompt):
        return "planned"
    return "direct"


def direct_plan(prompt: str, complexity: str = "low") -> Plan:
    title = prompt.strip().splitlines()[0][:80] or "task"
    return Plan(mode="direct", tasks=[PlanTask(id="main", title=title, description=prompt, complexity=complexity)])  # type: ignore[arg-type]
