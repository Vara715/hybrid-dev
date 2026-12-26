import pytest

from hybriddev.config.settings import ConfigError, load_config
from hybriddev.core.models import TRANSITIONS, InvalidTransition, TaskState
from hybriddev.core.plan import PlanError, classify, parse_plan, parse_plan_text
from hybriddev.security.policy import (
    PathViolation,
    in_scope,
    is_sensitive_file,
    redact,
    resolve_inside,
    scopes_overlap,
)


def T(id, deps=(), **k):
    return {"id": id, "title": id, "description": "d", "dependencies": list(deps), **k}


def test_cycle_rejected():
    with pytest.raises(PlanError, match="circular"):
        parse_plan({"mode": "planned", "tasks": [T("a", ["b"]), T("b", ["a"])]})


def test_missing_dependency_rejected():
    with pytest.raises(PlanError, match="missing"):
        parse_plan({"mode": "planned", "tasks": [T("a", ["zzz"])]})


def test_malformed_and_unsafe_paths_rejected():
    with pytest.raises(PlanError):
        parse_plan({"mode": "planned", "tasks": [T("a", write_scope=["../etc"])]})
    with pytest.raises(PlanError):
        parse_plan({"mode": "planned", "tasks": [T("a", write_scope=["/abs"])]})
    with pytest.raises(PlanError):
        parse_plan({"mode": "planned", "tasks": [T("a", verify=[[]])]})
    with pytest.raises(PlanError):
        parse_plan({"mode": "planned", "tasks": [T("a", bogus=1)]})


def test_plan_text_extraction():
    p = parse_plan_text('here {"mode":"direct","tasks":[{"id":"x","title":"t","description":"d"}]} done')
    assert p.tasks[0].id == "x"


def test_classify_modes():
    assert classify("fix typo in README") == "direct"
    assert classify("Implement user login feature with sessions and tests for the API") == "planned"
    assert classify("build a full-stack platform from scratch") == "project"


def test_invalid_transitions_rejected(store):
    from hybriddev.storage.db import Store  # noqa
    assert TaskState.RUNNING not in TRANSITIONS[TaskState.SUCCEEDED]
    assert TRANSITIONS[TaskState.CANCELLED] == set()


def test_invalid_config_rejected():
    with pytest.raises(ConfigError):
        load_config(overrides={"execution": {"max_parallel_tasks": 0}})
    with pytest.raises(ConfigError):
        load_config(overrides={"bogus": 1})


def test_layered_config(tmp_path):
    (tmp_path / ".hybriddev").mkdir()
    (tmp_path / ".hybriddev" / "config.yaml").write_text("optimization:\n  profile: quota-saving\n")
    assert load_config(tmp_path).optimization.profile == "quota-saving"
    assert load_config(tmp_path, {"optimization": {"profile": "speed-first"}}).optimization.profile == "speed-first"
    assert load_config().budget.additional_paid_usage is False


def test_path_traversal_and_symlink(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    with pytest.raises(PathViolation):
        resolve_inside(root, "../x")
    (tmp_path / "outside").mkdir()
    try:
        (root / "link").symlink_to(tmp_path / "outside")
    except OSError:
        pytest.skip("symlinks need privileges on this OS")
    with pytest.raises(PathViolation):
        resolve_inside(root, "link/file")


def test_redaction_and_sensitive_files():
    assert "sk-abcdefghijklmnopqrstuv" not in redact("key sk-abcdefghijklmnopqrstuv end")
    assert "hunter22" not in redact("password = hunter22")
    assert "MySecretValue" not in redact("secret: MySecretValue")
    assert "Abc123xyz" not in redact("api_key: Abc123xyz,")
    assert "string" not in redact('token: "string")')
    assert redact("function parseRangeToken(token: string): void") == "function parseRangeToken(token: string): void"
    assert redact("const token: WorldObject = {}") == "const token: WorldObject = {}"
    assert redact("  readonly password: string\n") == "  readonly password: string\n"
    assert redact("  readonly password: string") == "  readonly password: string"
    assert is_sensitive_file("a/.env") and is_sensitive_file("id_rsa") and not is_sensitive_file("main.py")


def test_scope_helpers():
    assert in_scope("src/a.py", ["src/**"]) and not in_scope("docs/a.md", ["src/**"])
    assert scopes_overlap(["src/**"], ["src/a.py"]) and not scopes_overlap(["src/**"], ["docs/**"])


def test_state_machine_enforced(store, tmp_path):
    pid = store.add_project(tmp_path)
    rid = store.create_run(pid, "p", "direct", "balanced")
    ids = store.add_tasks(rid, pid, [T("a", write_scope=["**"], category="c", complexity="low", risk="low")])
    with pytest.raises(InvalidTransition):
        store.transition(ids["a"], TaskState.SUCCEEDED, "skip ahead")
