import pytest

from hybriddev.core.models import TaskState
from hybriddev.core.service import append_tasks, submit_plan
from hybriddev.storage.db import Store
from tests.conftest import make
from tests.integration.test_orchestrator import plan


def test_completion_publishes_state_and_event_together_before_extension(store, project, monkeypatch):
    cfg, scheduler = make(store)
    rid = submit_plan(store, cfg, project, "cancelled", plan(("first", "work")))
    first = store.one("SELECT id FROM tasks WHERE run_id=?", (rid,))
    store.transition(first["id"], TaskState.CANCELLED, "user cancelled")
    observer = Store(store.path)
    emit = store.emit
    observations = []

    def observe(kind, run_id, task_id, payload=None):
        if kind == "run.finished":
            observations.append(observer.one("SELECT state FROM runs WHERE id=?", (rid,))["state"])
        return emit(kind, run_id, task_id, payload)

    monkeypatch.setattr(store, "emit", observe)
    scheduler._housekeeping()
    assert observations == ["ACTIVE"]
    assert observer.one("SELECT state FROM runs WHERE id=?", (rid,))["state"] == "FINISHED_WITH_FAILURES"
    append_tasks(observer, rid, plan(("second", "more work")).tasks, cfg)
    scheduler._housekeeping()
    assert store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"] == "ACTIVE"
    assert len(store.q("SELECT seq FROM events WHERE run_id=? AND kind='run.finished'", (rid,))) == 1


def test_completion_event_failure_leaves_run_eligible_for_recovery(store, project, monkeypatch):
    cfg, scheduler = make(store)
    rid = submit_plan(store, cfg, project, "cancel", plan(("first", "work")))
    tid = store.one("SELECT id FROM tasks WHERE run_id=?", (rid,))["id"]
    store.transition(tid, TaskState.CANCELLED, "cancel")
    def unavailable(*args, **kwargs):
        raise RuntimeError("event storage unavailable")
    monkeypatch.setattr(store, "emit", unavailable)
    with pytest.raises(RuntimeError, match="event storage"):
        scheduler._housekeeping()
    assert store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"] == "ACTIVE"
