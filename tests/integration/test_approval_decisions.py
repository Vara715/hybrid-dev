from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from hybriddev.core.service import plan_for_prompt, submit_plan
from tests.conftest import make


def pending(store, project):
    cfg, _ = make(store)
    run = submit_plan(store, cfg, project, "fix typo", plan_for_prompt("fix typo"))
    task = store.one("SELECT id FROM tasks WHERE run_id=?", (run,))["id"]
    return store.create_approval(run, task, "review", "medium", "Verify output")


def test_parallel_confirmation_keeps_one_audit_and_event(store, project):
    approval = pending(store, project)
    start = Barrier(2)

    def confirm(actor):
        start.wait(timeout=5)
        store.decide_approval(approval, True, actor)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(confirm, ["cli-user", "api-user"]))
    decision = store.one("SELECT status,decided_by,decided_at FROM approvals WHERE id=?", (approval,))
    assert decision["status"] == "APPROVED"
    assert [r["actor"] for r in store.q("SELECT actor FROM audit WHERE action='approval.approve'")] == [decision["decided_by"]]
    assert len(store.q("SELECT seq FROM events WHERE kind='approval.decided'")) == 1
    with pytest.raises(ValueError, match="already APPROVED"):
        store.decide_approval(approval, False)
    assert store.one("SELECT decided_at FROM approvals WHERE id=?", (approval,))["decided_at"] == decision["decided_at"]


def test_decision_waits_if_audit_cannot_be_persisted(store, project, monkeypatch):
    approval = pending(store, project)

    def unavailable(*args):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(store, "audit", unavailable)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        store.decide_approval(approval, False)
    assert store.one("SELECT status FROM approvals WHERE id=?", (approval,))["status"] == "PENDING"
    assert not store.q("SELECT seq FROM events WHERE kind='approval.decided'")
