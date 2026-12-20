"""Declarative workflows: validated YAML -> strict Plan. Workflows are DATA, never code:
placeholders are plain {{name}} substitutions (no expressions, no attribute access, no eval)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tempfile
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hybriddev.config.settings import data_dir
from hybriddev.core.models import Plan
from hybriddev.core.plan import PlanError, parse_plan
from hybriddev.core.service import open_store
from hybriddev.storage.db import Store

REVIEW_COMMANDS_FROM = {"file", "project", "unreviewed-user"}
BUILTIN_DIR = Path(__file__).parent / "builtin"
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class WorkflowError(ValueError):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InputDef(Strict):
    description: str = ""
    required: bool = False
    default: str | None = None
    type: Literal["string", "command"] = "string"  # "command" is split into an argv array (never a shell string)


class Stage(Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    title: str
    description: str
    category: str = "implementation"
    complexity: Literal["low", "medium", "high"] = "medium"
    risk: Literal["low", "medium", "high"] = "low"
    role: Literal["lead", "worker", "reviewer"] | None = None
    depends_on: list[str] = []
    files: list[str] = []
    write_scope: list[str] = ["**"]
    acceptance: list[str] = []
    verify: list[list[str] | str] = []   # argv arrays, or a single "{{input}}" naming a command-type input
    preferred_provider: str | None = None
    approval_gate: bool = False
    review: Literal["auto", "required"] = "auto"
    max_attempts: int | None = Field(None, ge=1, le=10)


class Workflow(Strict):
    version: Literal[1] = 1
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    description: str = ""
    mode: Literal["planned", "project"] = "planned"
    inputs: dict[str, InputDef] = {}
    stages: list[Stage] = Field(min_length=1)
    completion_criteria: list[str] = []


def parse_workflow(text: str) -> Workflow:
    try:
        data = yaml.safe_load(text)  # safe_load: no arbitrary object construction
        wf = Workflow.model_validate(data)
    except (yaml.YAMLError, ValidationError) as e:
        raise WorkflowError(f"invalid workflow: {e}") from e
    ids = {s.id for s in wf.stages}
    if len(ids) != len(wf.stages):
        raise WorkflowError("duplicate stage ids")
    used = set()
    for s in wf.stages:
        for d in s.depends_on:
            if d not in ids:
                raise WorkflowError(f"stage {s.id!r} depends on unknown stage {d!r}")
        for field in (s.title, s.description, *s.acceptance, *s.files, *s.write_scope, *wf.completion_criteria):
            used |= set(PLACEHOLDER.findall(field))
        for v in s.verify:
            if isinstance(v, str):
                m = PLACEHOLDER.fullmatch(v.strip())
                if not m or wf.inputs.get(m.group(1), InputDef()).type != "command":
                    raise WorkflowError(f"stage {s.id!r}: a string verify entry must be a single {{{{command_input}}}} placeholder")
                used.add(m.group(1))
            else:
                for a in v:
                    used |= set(PLACEHOLDER.findall(a))
    for name in used - set(wf.inputs):
        raise WorkflowError(f"placeholder {{{{{name}}}}} is not a declared input")
    instantiate(wf, {k: (i.default or "x") for k, i in wf.inputs.items() if i.type == "string"} |
                {k: "" for k, i in wf.inputs.items() if i.type == "command"})  # dry run: DAG + schema validity
    return wf


def _sub(text: str, values: dict[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


def instantiate(wf: Workflow, provided: dict[str, str]) -> Plan:
    values: dict[str, str] = {}
    for name, d in wf.inputs.items():
        v = provided.get(name, d.default)
        if v is None:
            if d.required:
                raise WorkflowError(f"missing required input {name!r}")
            v = ""
        values[name] = v
    unknown = set(provided) - set(wf.inputs)
    if unknown:
        raise WorkflowError(f"unknown inputs: {sorted(unknown)}")
    dependents = {d for s in wf.stages for d in s.depends_on}
    tasks = []
    for s in wf.stages:
        verify: list[list[str]] = []
        for v in s.verify:
            if isinstance(v, str):
                cmd = values[PLACEHOLDER.fullmatch(v.strip()).group(1)]  # type: ignore[union-attr]
                if cmd.strip():
                    verify.append(shlex.split(cmd, posix=True))
            else:
                verify.append([_sub(a, values) for a in v])
        acceptance = [_sub(a, values) for a in s.acceptance]
        if s.id not in dependents:  # terminal stages carry the workflow-level completion criteria
            acceptance += [_sub(c, values) for c in wf.completion_criteria]
        tasks.append({
            "id": s.id, "title": _sub(s.title, values), "description": _sub(s.description, values), "category": s.category,
            "complexity": s.complexity, "risk": s.risk, "role": s.role, "dependencies": s.depends_on,
            "files": [_sub(f, values) for f in s.files], "write_scope": [_sub(w, values) for w in s.write_scope],
            "acceptance": acceptance, "verify": verify, "preferred_provider": s.preferred_provider,
            "requires_approval": s.approval_gate, "review": s.review, "max_attempts": s.max_attempts})
    try:
        return parse_plan({"mode": wf.mode, "tasks": tasks})
    except PlanError as e:
        raise WorkflowError(str(e)) from e


def workflow_review_id(project_root: Path, workflow: str, plan: Plan) -> str:
    snapshot = [str(project_root.resolve()), workflow, plan.model_dump(mode="json")]
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def commands_in(wf: Workflow, inputs: dict[str, str] | None = None) -> list[list[str]]:
    """Every command this workflow would execute - shown to the user before trusting a third-party workflow."""
    vals = {k: (inputs or {}).get(k, i.default if i.default is not None else ("x" if i.type == "string" else ""))
            for k, i in wf.inputs.items()}
    return [c for t in instantiate(wf, vals).tasks for c in t.verify]


# ---------- discovery ----------
def user_dir() -> Path:
    d = data_dir() / "workflows"
    d.mkdir(parents=True, exist_ok=True)
    return d


def search_paths(project_root: Path | None) -> list[tuple[str, Path]]:
    paths = []
    if project_root:
        paths.append(("project", project_root / ".hybriddev" / "workflows"))
    paths += [("user", user_dir()), ("builtin", BUILTIN_DIR)]
    return paths


def list_workflows(project_root: Path | None = None) -> dict[str, dict[str, Any]]:
    from hybriddev.security.policy import PathViolation, ensure_no_symlink_inside, read_bytes_no_follow

    found: dict[str, dict[str, Any]] = {}
    for origin, d in reversed(search_paths(project_root)):  # more specific origins override
        if origin == "project" and project_root is not None:
            try:
                ensure_no_symlink_inside(project_root, d)
            except PathViolation as exc:
                found["project-workflows"] = {"origin": origin, "path": str(d), "error": str(exc)}
                continue
        if d.is_dir():
            for f in sorted(d.glob("*.y*ml")):
                try:
                    if origin == "project" and project_root is not None:
                        real = ensure_no_symlink_inside(project_root, f)
                        text = read_bytes_no_follow(real).decode("utf-8")
                    elif origin == "user":
                        if f.is_symlink():
                            raise WorkflowError("user workflow must not be a symbolic link")
                        text = read_bytes_no_follow(f).decode("utf-8")
                    else:
                        text = f.read_text(encoding="utf-8")
                    wf = parse_workflow(text)
                    found[wf.name] = {"origin": origin, "path": str(f), "description": wf.description, "inputs": {k: v.model_dump() for k, v in wf.inputs.items()},
                                      "stages": len(wf.stages)}
                except (WorkflowError, PathViolation, OSError, UnicodeDecodeError) as e:
                    found[f.stem] = {"origin": origin, "path": str(f), "error": str(e)}
    return found


def load_workflow(name_or_path: str, project_root: Path | None = None, *, store: Store | None = None) -> tuple[Workflow, str]:
    """Return a parsed workflow and its execution trust classification."""
    from hybriddev.security.policy import PathViolation, ensure_no_symlink_inside, read_bytes_no_follow

    p = Path(name_or_path)
    if p.suffix in (".yaml", ".yml") and p.exists():
        return parse_workflow(p.read_text(encoding="utf-8")), "file"
    info = list_workflows(project_root).get(name_or_path)
    if not info or "error" in info:
        raise WorkflowError(f"unknown workflow {name_or_path!r}" if not info else info["error"])
    path = Path(info["path"])
    origin = info["origin"]
    try:
        if origin == "project" and project_root is not None:
            real = ensure_no_symlink_inside(project_root, path)
            source = read_bytes_no_follow(real)
        elif origin == "user":
            if path.is_symlink():
                raise WorkflowError("user workflow must not be a symbolic link")
            source = read_bytes_no_follow(path)
        else:
            source = path.read_bytes()
    except (PathViolation, OSError) as exc:
        raise WorkflowError(f"cannot read workflow {name_or_path!r}: {exc}") from exc
    wf = parse_workflow(source.decode("utf-8"))
    if origin == "user":
        store = store or open_store()
        digest = store.meta_get(f"workflow.import/{wf.name}")
        if path != user_dir() / f"{wf.name}.yaml" or digest != hashlib.sha256(source).hexdigest():
            origin = "unreviewed-user"
    return wf, origin


def import_workflow(text: str, *, store: Store | None = None, actor: str = "user") -> Workflow:
    wf = parse_workflow(text)
    source = text.encode("utf-8")
    digest = hashlib.sha256(source).hexdigest()
    store = store or open_store()
    directory = user_dir()
    fd, filename = tempfile.mkstemp(dir=directory)
    temp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as staging:
            staging.write(source)
        with store.tx():
            os.replace(temp, directory / f"{wf.name}.yaml")
            store.meta_set(f"workflow.import/{wf.name}", digest)
            store.audit(actor, "workflow.import", json.dumps({"name": wf.name, "sha256": digest}))
    finally:
        temp.unlink(missing_ok=True)
    return wf
