import sys
from pathlib import Path

from tests.conftest import make
from tests.integration.test_orchestrator import go, plan


async def test_invalid_workspace_stops_host_verifier_before_execution(store, project):
    cfg, orch = make(store, {"routing": {"automatic_fallback": False}})
    command = [sys.executable, "-c", "from pathlib import Path; Path('ran.txt').touch()"]
    await go(store, cfg, orch, project, plan(("a", "[mock:write:other.txt=outside]", {
        "max_attempts": 1, "write_scope": ["ran.txt"], "verify": [command]})))
    t = store.one("SELECT * FROM tasks")
    assert t["state"] == "FAILED" and not (Path(t["workspace"]) / "ran.txt").exists()
    assert len(store.q("SELECT * FROM verification_results WHERE status='failed'")) == 1


async def test_verifier_generated_changes_must_also_pass_scope_check(store, project):
    cfg, orch = make(store, {"routing": {"automatic_fallback": False}})
    command = [sys.executable, "-c", "from pathlib import Path; Path('unexpected.txt').touch()"]
    await go(store, cfg, orch, project, plan(("a", "[mock:write:allowed.txt=ok]", {
        "max_attempts": 1, "write_scope": ["allowed.txt"], "verify": [command]})))
    t = store.one("SELECT * FROM tasks")
    assert t["state"] == "FAILED" and "unexpected.txt" in t["failure_context"]
    assert not store.q("SELECT id FROM approvals WHERE action='merge'")


async def test_required_review_falls_back_to_operator_if_automated_review_disabled(store, project):
    cfg, orch = make(store, {"review": {"enabled": False}})
    await go(store, cfg, orch, project, plan(("a", "[mock:write:allowed.txt=ok]", {"review": "required"})))
    assert store.one("SELECT state FROM tasks")["state"] == "WAITING_APPROVAL"
    approval = store.one("SELECT * FROM approvals WHERE action='review'")
    assert "automated review is disabled" in approval["description"]
    assert not store.q("SELECT id FROM provider_calls WHERE role='review'")
