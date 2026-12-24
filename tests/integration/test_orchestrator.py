import json
import subprocess
import sys

from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.providers.mock import MockProvider
from hybriddev.providers.registry import register_provider
from tests.conftest import make


def PYEXISTS(name):
    return [sys.executable, "-c", f"import os,sys; sys.exit(0 if os.path.exists({name!r}) else 1)"]


def plan(*tasks, mode="planned"):
    return Plan.model_validate({"mode": mode, "tasks": [
        {"id": t[0], "title": t[0], "description": t[1], **(t[2] if len(t) > 2 else {})} for t in tasks]})


def states(store):
    return {r["key"]: r["state"] for r in store.q("SELECT key,state FROM tasks")}


async def go(store, cfg, orch, root, p, profile=None):
    await orch.start()
    rid = submit_plan(store, cfg, root, "prompt", p, profile)
    await orch.run_until_idle()
    return rid


async def test_dependencies_respected_and_changes_verified(store, project):
    cfg, orch = make(store)
    p = plan(("a", "[mock:write:a.txt=A]", {"write_scope": ["a.txt"]}),
             ("b", "[mock:write:b.txt=B]", {"write_scope": ["b.txt"], "dependencies": ["a"], "verify": [PYEXISTS("a.txt"), PYEXISTS("b.txt")]}))
    await go(store, cfg, orch, project, p)
    assert states(store) == {"a": "SUCCEEDED", "b": "SUCCEEDED"}
    assert not (project / "a.txt").exists()
    assert not (project / "b.txt").exists()
    child = store.one("SELECT a.* FROM approvals a JOIN tasks t ON a.task_id=t.id WHERE t.key='b'")
    store.decide_approval(child["id"], True)
    await orch.run_until_idle()
    assert not (project / "a.txt").exists()
    assert store.one("SELECT applied FROM approvals WHERE id=?", (child["id"],))["applied"] == 0
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='merge'")["id"], True)
    await orch.run_until_idle()
    assert states(store) == {"a": "SUCCEEDED", "b": "SUCCEEDED"}
    assert (project / "a.txt").read_text() == "A"
    assert (project / "b.txt").read_text() == "B"
    order = [r["task_id"] for r in store.q("SELECT task_id FROM transitions WHERE to_state='RUNNING' ORDER BY id")]
    keys = {r["id"]: r["key"] for r in store.q("SELECT id,key FROM tasks")}
    assert [keys[i] for i in order] == ["a", "b"]


async def test_independent_tasks_run_in_parallel(store, project):
    cfg, orch = make(store)
    p = plan(("a", "[mock:sleep:0.4][mock:write:a/data=done]", {"write_scope": ["a/**"], "verify": [PYEXISTS("a/data")]}), ("b", "[mock:sleep:0.4][mock:write:b/data=done]", {"write_scope": ["b/**"], "verify": [PYEXISTS("b/data")]}))
    await orch.start()
    submit_plan(store, cfg, project, "x", p)
    await orch.tick()
    assert len(orch._running) == 2  # both dispatched concurrently
    await orch.run_until_idle()
    assert set(states(store).values()) == {"SUCCEEDED"}


async def test_conflicting_write_scopes_serialized(store, project):
    cfg, orch = make(store)
    p = plan(("a", "[mock:sleep:0.2][mock:write:src/a.py=1]", {"write_scope": ["src/**"]}), ("b", "[mock:sleep:0.01][mock:write:src/x.py=2]", {"write_scope": ["src/x.py"]}))
    await orch.start()
    submit_plan(store, cfg, project, "x", p)
    await orch.tick()
    assert len(orch._running) == 1
    await orch.run_until_idle()
    assert set(states(store).values()) == {"SUCCEEDED"}


async def test_exit_zero_is_not_success_when_verification_fails(store, project):
    cfg, orch = make(store, {"execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})
    p = plan(("a", "noop", {"verify": [[sys.executable, "-c", "raise SystemExit(1)"]]}))
    await go(store, cfg, orch, project, p)
    assert states(store)["a"] == "FAILED"
    assert store.one("SELECT status FROM verification_results")["status"] == "failed"


async def test_missing_verification_tool_is_not_a_pass(store, project):
    cfg, orch = make(store, {"execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})
    await go(store, cfg, orch, project, plan(("a", "noop", {"verify": [["definitely-not-a-real-tool"]]})))
    assert states(store)["a"] == "FAILED"
    assert store.one("SELECT status FROM verification_results")["status"] == "unavailable"


async def test_out_of_scope_change_fails(store, project):
    cfg, orch = make(store, {"execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})
    await go(store, cfg, orch, project, plan(("a", "[mock:write:evil.txt=x]", {"write_scope": ["src/**"]})))
    assert states(store)["a"] == "FAILED"


async def test_retry_with_failure_context_then_success(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:failonce][mock:write:done.txt=yes]", {"verify": [PYEXISTS("done.txt")]})))
    assert states(store)["a"] == "SUCCEEDED"
    assert store.one("SELECT attempts FROM tasks")["attempts"] == 2
    assert MockProvider.calls[store.one("SELECT id FROM tasks")["id"]] == 2


async def test_retry_limit_then_failed_without_alternative(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:fail]")))
    assert states(store)["a"] == "FAILED"  # bounded: max_attempts, then escalation impossible


async def test_escalation_to_other_provider(store, project):
    register_provider("mock2", MockProvider)
    cfg, orch = make(store, {"providers": {"mock2": {"executable": "m", "roles": ["lead", "worker"]}},
                             "routing": {"preferred_worker": "mock"}})
    # task only fails on the first provider (mock) because the directive is attempt-based; make it fail everywhere once
    await go(store, cfg, orch, project, plan(("a", "[mock:failonce][mock:write:done.txt=yes]", {"verify": [PYEXISTS("done.txt")]})), None)
    # failonce succeeds on retry; to force escalation use persistent failure and check the exclude logic instead
    cfg2, orch2 = make(store, {"providers": {"mock2": {"executable": "m", "roles": ["lead", "worker"]}},
                               "routing": {"preferred_worker": "mock"}, "execution": {"max_attempts": 1}})
    await orch2.start()
    submit_plan(store, cfg2, project, "x", plan(("esc", "[mock:fail]")))
    await orch2.run_until_idle()
    row = store.one("SELECT * FROM tasks WHERE key='esc'")
    assert row["escalated"] == 1 and row["state"] == "FAILED"
    used = [r["provider"] for r in store.q("SELECT provider FROM attempts WHERE task_id=? ORDER BY id", (row["id"],))]
    assert len(set(used)) == 2  # tried one provider, then a different one


async def test_quota_exhaustion_preserves_task_and_other_provider_continues(store, project):
    register_provider("mock2", MockProvider)
    cfg, orch = make(store, {"providers": {"mock2": {"executable": "m", "roles": ["worker"]}, "mock": {"roles": ["lead", "worker"]}},
                             "routing": {"preferred_lead": "mock", "preferred_worker": "mock2"}})
    p = plan(("hard", "[mock:quota]", {"complexity": "high", "write_scope": ["h/**"]}),
             ("easy", "[mock:write:e.txt=1]", {"write_scope": ["e.txt"]}))
    await go(store, cfg, orch, project, p)
    s = states(store)
    assert s["hard"] == "WAITING_QUOTA"          # preserved, not silently downgraded to the worker-only provider
    assert s["easy"] == "SUCCEEDED"
    snap = orch.quota.snapshot()["mock"]
    assert snap["available"] is False and snap["confirmed_by_provider"] is False


async def test_rate_limit_uses_bounded_cooldown(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:rate:5]")))
    assert states(store)["a"] == "WAITING_QUOTA"
    assert not orch.quota.available("mock")
    orch.quota.clock = lambda: 10 ** 12   # simulate time passing: provider becomes usable again
    assert orch.quota.available("mock")


async def test_auth_failure_pauses_without_retry_or_escalation(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:auth]")))
    assert states(store)["a"] == "PAUSED"
    assert store.one("SELECT attempts FROM tasks")["attempts"] == 1


async def test_dependency_failure_propagates(store, project):
    cfg, orch = make(store, {"execution": {"max_attempts": 1}, "routing": {"automatic_fallback": False}})
    await go(store, cfg, orch, project, plan(("a", "[mock:fail]"), ("b", "x", {"dependencies": ["a"]})))
    assert states(store) == {"a": "FAILED", "b": "FAILED"}


async def test_worktree_isolation_preserves_user_changes_and_merge_needs_approval(store, project):
    (project / "README.md").write_text("USER EDIT\n")  # uncommitted user change
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:write:new.txt=hi]", {"write_scope": ["new.txt"]})))
    assert states(store)["a"] == "SUCCEEDED"
    assert not (project / "new.txt").exists()                    # isolated: not merged yet
    assert (project / "README.md").read_text() == "USER EDIT\n"   # untouched
    appr = store.one("SELECT * FROM approvals WHERE action='merge'")
    assert appr["status"] == "PENDING"
    store.decide_approval(appr["id"], True)
    await orch.tick()
    assert (project / "new.txt").read_text() == "hi"
    assert (project / "README.md").read_text() == "USER EDIT\n"
    assert any(r["kind"] == "git.merge" for r in store.q("SELECT kind FROM events"))


async def test_rejected_merge_never_touches_target(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:write:new.txt=hi]", {"write_scope": ["new.txt"]})))
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='merge'")["id"], False)
    await orch.tick()
    assert not (project / "new.txt").exists()


async def test_merge_conflict_is_reported_not_overwritten(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:write:app.py=THEIRS]", {"write_scope": ["app.py"]})))
    (project / "app.py").write_text("OURS\n")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "ours"], cwd=project, check=True)
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='merge'")["id"], True)
    await orch.tick()
    assert (project / "app.py").read_text() == "OURS\n"
    assert any(r["kind"] == "git.merge_conflict" for r in store.q("SELECT kind FROM events"))


async def test_high_risk_requires_approval(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "noop", {"risk": "high"})))
    assert states(store)["a"] == "WAITING_APPROVAL"
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='review'")["id"], True)
    await orch.tick()
    assert states(store)["a"] == "SUCCEEDED"


async def test_crash_recovery_marks_interrupted_and_never_auto_replays(store, project):
    cfg, orch = make(store)
    await orch.start()
    submit_plan(store, cfg, project, "x", plan(("a", "[mock:write:resumed=yes]", {"verify": [PYEXISTS("resumed")]})))
    tid = store.one("SELECT id FROM tasks")["id"]
    store.transition(tid, __import__("hybriddev.core.models", fromlist=["TaskState"]).TaskState.ASSIGNED, "simulated")
    store.transition(tid, __import__("hybriddev.core.models", fromlist=["TaskState"]).TaskState.RUNNING, "simulated")
    # "restart": fresh orchestrator, same database
    cfg2, orch2 = make(store)
    await orch2.start()
    assert states(store)["a"] == "INTERRUPTED"
    await orch2.run_until_idle()
    assert states(store)["a"] == "INTERRUPTED"  # not replayed automatically
    assert "ready" == await orch2.resume_task(tid)
    await orch2.run_until_idle()
    assert states(store)["a"] == "SUCCEEDED"


async def test_cancellation(store, project):
    cfg, orch = make(store)
    await orch.start()
    submit_plan(store, cfg, project, "x", plan(("a", "[mock:sleep:5]")))
    await orch.tick()
    tid = store.one("SELECT id FROM tasks")["id"]
    await orch.cancel_task(tid)
    await orch.run_until_idle()
    assert states(store)["a"] == "CANCELLED"


async def test_multi_project_global_concurrency_limit(store, project, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    cfg, orch = make(store, {"execution": {"max_parallel_tasks": 2}, "providers": {"mock": {"max_concurrency": 2}}})
    await orch.start()
    for root in (project, other):
        submit_plan(store, cfg, root, "x", plan(("a", "[mock:sleep:0.3][mock:write:a/done=yes]", {"write_scope": ["a/**"], "verify": [PYEXISTS("a/done")]}), ("b", "[mock:sleep:0.3][mock:write:b/done=yes]", {"write_scope": ["b/**"], "verify": [PYEXISTS("b/done")]})))
    await orch.tick()
    assert len(orch._running) == 2
    projs = {store.task(t)["project_id"] for t in orch._running}
    assert len(projs) == 2  # fairness: one slot per project rather than one project taking both
    await orch.run_until_idle()
    assert set(states(store).values()) == {"SUCCEEDED"}


async def test_unsupported_provider_capability_fails_honestly(store, project):
    cfg = None
    from hybriddev.config.settings import load_config
    from hybriddev.orchestration.orchestrator import Orchestrator
    from hybriddev.providers.registry import Registry
    cfg = load_config(overrides={"providers": {"codex": {"executable": "no-such-codex-binary"}, "antigravity": {"enabled": False}, "opencode": {"enabled": False}}})
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    assert orch.caps["codex"].installed is False
    submit_plan(store, cfg, project, "x", plan(("a", "noop")))
    await orch.run_until_idle()
    assert states(store)["a"] == "READY"  # nothing eligible: waits, never fabricates a provider
    d = store.one("SELECT explanation FROM routing_decisions")
    assert "no eligible provider" in d["explanation"]


async def test_antigravity_manual_handoff_flow(store, project):
    from hybriddev.config.settings import load_config
    from hybriddev.orchestration.orchestrator import Orchestrator
    from hybriddev.providers.registry import Registry
    cfg = load_config(overrides={"providers": {"codex": {"enabled": False}, "antigravity": {"executable": "agy-missing"}, "opencode": {"enabled": False}}})
    orch = Orchestrator(store, cfg, Registry(cfg))
    await orch.start()
    submit_plan(store, cfg, project, "x", plan(("a", "write hello.txt", {"write_scope": ["hello.txt"], "verify": [PYEXISTS("hello.txt")]})))
    await orch.run_until_idle()
    t = store.one("SELECT * FROM tasks")
    assert t["state"] == "WAITING_APPROVAL"
    handoff = project / ".hybriddev" / "worktrees" / t["id"] / ".hybriddev" / "handoffs" / f"{t['id']}.md"
    assert handoff.exists()
    (project / ".hybriddev" / "worktrees" / t["id"] / "hello.txt").write_text("hi")  # the human does the work
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='manual_handoff'")["id"], True)
    await orch.run_until_idle()
    assert states(store)["a"] == "SUCCEEDED"


async def test_routing_decisions_are_explained_and_manual_profile_waits(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "noop")))
    ex = json.loads(store.one("SELECT explanation FROM routing_decisions")["explanation"])
    assert any("score=" in e for e in ex) and any("selected mock" in e for e in ex)
    cfg2, orch2 = make(store)
    await orch2.start()
    submit_plan(store, cfg2, project, "x", plan(("m", "noop")), profile="manual")
    await orch2.run_until_idle()
    assert states(store)["m"] == "READY"


async def test_competing_scheduler_cannot_interrupt_or_duplicate_running_task(store, project):
    from hybriddev.storage.db import Store
    cfg, first = make(store)
    await first.start()
    submit_plan(store, cfg, project, "x", plan(("a", "[mock:sleep:0.4]")))
    await first.tick()
    peer_store = Store(store.path)
    _, peer = make(peer_store)
    await peer.start()
    assert not await peer.tick()
    tid = store.one("SELECT id FROM tasks")["id"]
    assert store.task(tid)["state"] in ("ASSIGNED", "RUNNING")
    await peer.cancel_task(tid)
    await first.tick()
    assert store.task(tid)["state"] == "CANCELLED"
    assert store.one("SELECT count(*) n FROM attempts")["n"] <= 1
    assert not store.q("SELECT * FROM transitions WHERE to_state='INTERRUPTED'")


async def test_merge_uses_verified_commit_and_preserves_later_workspace_edits(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:write:hello.txt=verified]")))
    from pathlib import Path
    ws = Path(store.one("SELECT workspace FROM tasks")["workspace"])
    (ws / "hello.txt").write_text("later edit")
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='merge'")["id"], True)
    await orch.tick()
    assert (project / "hello.txt").read_text() == "verified"
    assert (ws / "hello.txt").read_text() == "later edit"


async def test_local_budget_shared_across_roles_and_projects(store, project, tmp_path):
    cfg, orch = make(store, {"providers": {"mock": {"max_calls_24h": 1}}})
    await go(store, cfg, orch, project, plan(("a", "[mock:write:file.txt=ok]", {"risk": "high"})))
    assert store.one("SELECT count(*) n FROM provider_calls")["n"] == 1
    assert store.one("SELECT verdict FROM reviews")["verdict"] == "unavailable"
    other = tmp_path / "second"
    other.mkdir()
    submit_plan(store, cfg, other, "next", plan(("b", "request")))
    await orch.run_until_idle()
    assert states(store)["b"] == "WAITING_QUOTA"
    assert store.one("SELECT count(*) n FROM provider_calls")["n"] == 1


async def test_extend_completed_run_preserves_attempts_and_checks_existing_edges(store, project):
    import pytest

    from hybriddev.core.plan import PlanError
    from hybriddev.core.service import append_tasks

    cfg, orch = make(store)
    rid = await go(store, cfg, orch, project, plan(("a", "[mock:write:a.txt=yes]")))
    additions = plan(("b", "[mock:write:b.txt=yes]", {"dependencies": ["a"], "verify": [PYEXISTS("a.txt")]})).tasks
    append_tasks(store, rid, additions, cfg)
    with pytest.raises(PlanError):
        append_tasks(store, rid, additions, cfg)
    await orch.run_until_idle()
    assert states(store)["b"] == "SUCCEEDED"
    assert not (project / "a.txt").exists()
    store.decide_approval(store.one("SELECT id FROM approvals WHERE action='merge'")["id"], True)
    await orch.run_until_idle()
    assert states(store) == {"a": "SUCCEEDED", "b": "SUCCEEDED"}
    assert store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"] == "COMPLETED"
    assert len(store.q("SELECT id FROM attempts")) == 2


async def test_baseline_comparison_preserves_failure_and_isolates_workspace(store, project):
    cfg, orch = make(store, {"verification": {"baseline": True}, "execution": {"max_attempts": 1},
                             "routing": {"automatic_fallback": False}})
    verify = [sys.executable, "-c", "from pathlib import Path; assert Path('README.md').read_text() == 'hello\\n'"]
    await go(store, cfg, orch, project, plan(("a", "[mock:write:README.md=changed]", {"verify": [verify]})))
    assert states(store)["a"] == "FAILED"
    assert "regression from passing baseline" in store.one("SELECT failure_context FROM tasks")["failure_context"]
    assert store.one("SELECT status FROM verification_baselines")["status"] == "passed"
    assert (project / "README.md").read_text() == "hello\n"


async def test_ambiguous_merge_after_crash_requires_a_new_decision(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:write:new.txt=yes]")))
    previous = store.one("SELECT * FROM approvals")
    store.decide_approval(previous["id"], True)
    with store.tx() as c:
        c.execute("UPDATE approvals SET applied=-1 WHERE id=?", (previous["id"],))
    _, restarted = make(store)
    await restarted.start()
    await restarted.run_until_idle()
    pending = store.q("SELECT * FROM approvals WHERE status='PENDING'")
    assert len(pending) == 1 and "Interrupted" in pending[0]["description"]
    assert not (project / "new.txt").exists()


async def test_stale_merge_decision_rejects_changed_task_result(store, project):
    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:write:new.txt=yes]")))
    approval = store.one("SELECT * FROM approvals WHERE action='merge'")
    task = store.task(approval["task_id"])
    assert approval["checkpoint"] != task["base_commit"]
    store.decide_approval(approval["id"], True)
    store.set_fields(task["id"], result=json.dumps({"commit": task["base_commit"]}))
    await orch.tick()
    assert not (project / "new.txt").exists()
    assert store.one("SELECT 1 FROM events WHERE kind='git.merge_conflict'")


async def test_crash_after_merge_reconciles_without_replaying(store, project):
    from tests.conftest import sh

    cfg, orch = make(store)
    await go(store, cfg, orch, project, plan(("a", "[mock:write:new.txt=yes]")))
    approval = store.one("SELECT * FROM approvals WHERE action='merge'")
    store.decide_approval(approval["id"], True)
    with store.tx() as c:
        c.execute("UPDATE approvals SET applied=-1 WHERE id=?", (approval["id"],))
    sh(project, "git", "merge", "--ff-only", approval["checkpoint"])
    _, restarted = make(store)
    await restarted.start()
    await restarted.run_until_idle()
    assert (project / "new.txt").read_text() == "yes"
    assert [row["applied"] for row in store.q("SELECT applied FROM approvals")] == [1]
    assert not store.q("SELECT 1 FROM events WHERE kind='git.merge'")


async def test_private_fan_in_and_rejected_parent_preserve_target(store, project):
    cfg, orch = make(store)
    p = plan(("left", "[mock:write:left.txt=1]", {"write_scope": ["left.txt"]}),
             ("right", "[mock:write:right.txt=2]", {"write_scope": ["right.txt"]}),
             ("join", "[mock:write:joined.txt=done]", {"dependencies": ["left", "right"],
              "write_scope": ["joined.txt"], "verify": [PYEXISTS("left.txt"), PYEXISTS("right.txt")]}))
    await go(store, cfg, orch, project, p)
    assert set(states(store).values()) == {"SUCCEEDED"}
    for row in store.q("SELECT a.id,t.key FROM approvals a JOIN tasks t ON t.id=a.task_id"):
        store.decide_approval(row["id"], row["key"] != "right")
    await orch.run_until_idle()
    assert (project / "left.txt").read_text() == "1"
    assert not (project / "right.txt").exists()
    assert not (project / "joined.txt").exists()


async def test_private_fan_in_conflict_never_dispatches_child(store, project):
    cfg, orch = make(store)
    p = plan(("left", "[mock:write:shared.txt=left]"), ("right", "[mock:write:shared.txt=right]"),
             ("join", "noop", {"dependencies": ["left", "right"]}))
    await go(store, cfg, orch, project, p)
    child = store.one("SELECT * FROM tasks WHERE key='join'")
    assert child["state"] == "FAILED" and "dependency integration failed" in child["failure_context"]
    assert not store.q("SELECT id FROM attempts WHERE task_id=?", (child["id"],))
    assert not (project / "shared.txt").exists()
