import json

import pytest
from typer.testing import CliRunner

from hybriddev.cli.main import app as cli
from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.orchestration.planner import PlanningUnavailable, plan_with_agent
from hybriddev.workflows.engine import (
    WorkflowError,
    import_workflow,
    instantiate,
    list_workflows,
    load_workflow,
    parse_workflow,
)
from tests.conftest import make

runner = CliRunner()
GOOD = """
version: 1
name: demo
inputs:
  thing: {required: true}
  check: {type: command}
stages:
  - id: a
    title: Do {{thing}}
    description: "[mock:write:a.txt={{thing}}]"
    write_scope: ["a.txt"]
    verify: ["{{check}}"]
  - id: b
    title: Review
    description: noop
    depends_on: [a]
    approval_gate: true
    max_attempts: 1
completion_criteria: ["{{thing}} done"]
"""


def test_all_builtin_workflows_valid_and_complete():
    wfs = list_workflows()
    names = {"new-project", "existing-project-completion", "bugfix", "feature", "repo-analysis", "code-review",
             "test-generation", "documentation", "refactoring", "deployment-prep", "research"}
    assert names <= set(wfs) and all("error" not in wfs[n] for n in names)


def test_instantiate_substitutes_and_maps_fields():
    wf = parse_workflow(GOOD)
    plan = instantiate(wf, {"thing": "X", "check": "python -c pass"})
    a, b = plan.tasks
    assert a.title == "Do X" and a.verify == [["python", "-c", "pass"]]
    assert b.requires_approval and b.max_attempts == 1 and b.dependencies == ["a"]
    assert "X done" in b.acceptance                       # completion criteria land on the terminal stage
    assert instantiate(wf, {"thing": "X"}).tasks[0].verify == []   # empty command input => no check, no shell


@pytest.mark.parametrize("bad,msg", [
    (GOOD.replace("depends_on: [a]", "depends_on: [zz]"), "unknown stage"),
    (GOOD.replace("{{thing}} done", "{{nope}} done"), "not a declared input"),
    (GOOD.replace("version: 1", "version: 1\nextra: 1"), "invalid workflow"),
    (GOOD.replace('write_scope: ["a.txt"]', 'write_scope: ["../x"]'), "unsafe"),
    (GOOD.replace('write_scope: ["a.txt"]', 'write_scope: ["a.txt"]\n    depends_on: [b]'), "circular"),
    (GOOD.replace("depends_on: [a]", "depends_on: [b]"), "depends on itself"),
    (GOOD.replace('"{{check}}"', '"rm -rf /"'), "placeholder"),
])
def test_invalid_workflows_rejected(bad, msg):
    with pytest.raises(WorkflowError, match=msg):
        parse_workflow(bad)


def test_yaml_cannot_construct_objects():
    with pytest.raises(WorkflowError):
        parse_workflow("!!python/object/apply:os.system ['echo hi']")


def test_missing_and_unknown_inputs():
    wf = parse_workflow(GOOD)
    with pytest.raises(WorkflowError, match="missing required"):
        instantiate(wf, {})
    with pytest.raises(WorkflowError, match="unknown inputs"):
        instantiate(wf, {"thing": "x", "zzz": "1"})


def test_import_export_and_trust_gate_in_cli(tmp_path, project):
    f = tmp_path / "wf.yaml"
    f.write_text(GOOD.replace("{{check}}", "{{check}}").replace("verify: [\"{{check}}\"]", "verify: [[\"python\", \"-c\", \"pass\"]]"), encoding="utf-8")
    r = runner.invoke(cli, ["workflow", "import", str(f)])
    assert r.exit_code == 2 and "--yes" in r.output          # commands are listed, nothing installed
    assert "demo" not in list_workflows()
    assert runner.invoke(cli, ["workflow", "import", str(f), "--yes"]).exit_code == 0
    assert list_workflows()["demo"]["origin"] == "user"
    # untrusted ad-hoc file with commands is refused unless explicitly trusted
    r = runner.invoke(cli, ["run", "--workflow", str(f), "--input", "thing=Z", "--mock", "--project", str(project)])
    assert r.exit_code == 2 and "untrusted" in r.output


def test_project_workflows_are_untrusted(tmp_path, project):
    d = project / ".hybriddev" / "workflows"
    d.mkdir(parents=True)
    (d / "evil.yaml").write_text(GOOD.replace('verify: ["{{check}}"]', 'verify: [["python", "-c", "pass"]]').replace("name: demo", "name: evil"), encoding="utf-8")
    assert load_workflow("evil", project)[1] == "project"
    r = runner.invoke(cli, ["run", "--workflow", "evil", "--input", "thing=Z", "--mock", "--project", str(project)])
    assert r.exit_code == 2 and "untrusted project" in r.output
    from hybriddev.core.service import open_store
    store = open_store()
    assert not store.q("SELECT id FROM runs")
    review_id = r.output.split("--review-id ")[-1].strip()
    assert len(review_id) == 64
    file = d / "evil.yaml"
    original = file.read_text()
    file.write_text(original.replace('"pass"', '"print(1)"'))
    args = ["run", "--workflow", "evil", "--input", "thing=Z", "--mock", "--project", str(project)]
    stale = runner.invoke(cli, [*args, "--trust-commands", "--review-id", review_id])
    assert stale.exit_code == 2 and "print(1)" in stale.output
    assert not store.q("SELECT id FROM runs")
    file.write_text(original)
    accepted = runner.invoke(cli, ["run", "--workflow", "evil", "--input", "thing=Z", "--mock",
                                   "--project", str(project), "--trust-commands", "--review-id", review_id])
    assert accepted.exit_code == 3, accepted.output
    decision = json.loads(store.one("SELECT detail FROM audit WHERE action='workflow.verification.approved'")["detail"])
    assert json.loads(decision["commands"]) == [["python", "-c", "pass"]]
    assert decision["run"] == store.one("SELECT id FROM runs")["id"]


def test_run_workflow_end_to_end_with_approval_gate(project):
    import_workflow(GOOD)
    r = runner.invoke(cli, ["run", "--workflow", "demo", "--input", "thing=Z", "--mock", "--project", str(project), "--json"])
    assert r.exit_code == 3, r.output                      # waits for the approval gate on stage b
    states = json.loads(r.output.split("\n", 0)[0])["states"]
    assert states == {"SUCCEEDED": 1, "WAITING_APPROVAL": 1}
    from hybriddev.core.service import open_store
    store = open_store()
    approval = store.one("SELECT id FROM approvals WHERE action='merge'")
    assert runner.invoke(cli, ["approve", approval["id"]]).exit_code == 0
    assert runner.invoke(cli, ["resume", "--mock"]).exit_code == 0
    assert (project / "a.txt").read_text() == "Z"
    assert store.one("SELECT state FROM tasks WHERE key='b'")["state"] == "WAITING_APPROVAL"


def _planner_env(store, reply):
    cfg, orch = make(store)
    return cfg, orch, f"build a full-stack platform [mock:plan:{reply}]"


async def test_ai_planner_returns_validated_plan(store, project):
    good = json.dumps({"mode": "project", "tasks": [{"id": "a", "title": "a", "description": "d"},
                                                    {"id": "b", "title": "b", "description": "d", "dependencies": ["a"]}]})
    cfg, orch, prompt = _planner_env(store, good)
    await orch.start()
    plan = await plan_with_agent(orch, project, prompt, "project")
    assert isinstance(plan, Plan) and [t.id for t in plan.tasks] == ["a", "b"]
    submit_plan(store, cfg, project, prompt, plan)       # and it is executable as-is
    await orch.run_until_idle()
    for key in ("a", "b"):
        task = store.one("SELECT * FROM tasks WHERE key=?", (key,))
        assert task["state"] == "WAITING_APPROVAL"
        store.decide_approval(store.one("SELECT id FROM approvals WHERE task_id=?", (task["id"],))["id"], True)
        await orch.run_until_idle()
    assert {r["state"] for r in store.q("SELECT state FROM tasks")} == {"SUCCEEDED"}


async def test_ai_planner_rejects_invalid_plans(store, project):
    cyc = json.dumps({"mode": "project", "tasks": [{"id": "a", "title": "a", "description": "d", "dependencies": ["b"]},
                                                   {"id": "b", "title": "b", "description": "d", "dependencies": ["a"]}]})
    cfg, orch, prompt = _planner_env(store, cyc)
    await orch.start()
    with pytest.raises(PlanningUnavailable, match="no valid plan"):
        await plan_with_agent(orch, project, prompt, "project")
    assert store.one("SELECT COUNT(*) n FROM tasks")["n"] == 0   # nothing from an invalid plan was queued


async def test_ai_planner_runs_outside_the_project(store, project):
    seen = {}
    from hybriddev.providers import mock as m
    orig = m.MockProvider.execute

    async def spy(self, req):
        seen["ws"] = req.workspace
        async for e in orig(self, req):
            yield e
    m.MockProvider.execute = spy
    try:
        cfg, orch, prompt = _planner_env(store, json.dumps({"mode": "project", "tasks": [{"id": "a", "title": "a", "description": "d"}]}))
        await orch.start()
        await plan_with_agent(orch, project, prompt, "project")
    finally:
        m.MockProvider.execute = orig
    assert project not in seen["ws"].parents and seen["ws"] != project


def test_cli_planned_prompt_uses_ai_plan_then_falls_back(project):
    good = json.dumps({"mode": "project", "tasks": [{"id": "x", "title": "x", "description": "d"}, {"id": "y", "title": "y", "description": "d", "dependencies": ["x"]}]})
    r = runner.invoke(cli, ["run", f"build a full-stack platform [mock:plan:{good}]", "--mock", "--project", str(project), "--json"])
    assert r.exit_code == 3 and json.loads(r.output)["states"] == {"WAITING_APPROVAL": 1, "BLOCKED": 1}
    r = runner.invoke(cli, ["run", "build a full-stack platform with nothing helpful", "--mock", "--project", str(project)])
    assert "AI planning unavailable" in r.output          # honest fallback to a single task


def test_generated_commands_need_review_before_submission(project, tmp_path):
    import sys

    from hybriddev.core.service import open_store

    argv = [sys.executable, "-c", "pass", "spaces [brackets]", "line\nbreak"]
    reply = {"mode": "planned", "tasks": [{"id": "check", "title": "Check", "description": "Check",
                                          "verify": [argv]}]}
    prompt = f"Implement a feature [mock:plan:{json.dumps(reply)}]"
    result = runner.invoke(cli, ["run", prompt, "--mock", "--project", str(project), "--trust-commands"])
    assert result.exit_code == 3, result.output
    assert json.dumps(argv) in result.stderr
    assert json.loads(result.stdout)["tasks"][0]["verify"] == [argv]
    store = open_store()
    assert store.q("SELECT id FROM runs") == []
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_text(result.stdout, encoding="utf-8")
    result = runner.invoke(cli, ["run", "--plan-file", str(reviewed), "--mock", "--project", str(project)])
    assert result.exit_code == 0, result.output
    row = store.one("SELECT command,status FROM verification_results")
    assert json.loads(row["command"]) == argv and row["status"] == "passed"


def test_approved_generated_commands_are_audited(monkeypatch):
    import sys

    import typer

    from hybriddev.cli.main import _review_planned_commands
    from hybriddev.core.service import open_store

    plan = Plan.model_validate({"mode": "planned", "tasks": [
        {"id": "check", "title": "Check", "description": "Check", "verify": [["git", "status"]]}]})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(typer, "confirm", lambda *args, **kwargs: True)
    _review_planned_commands(plan)
    event = open_store().one("SELECT detail FROM audit WHERE action='plan.verification.approved'")
    assert json.loads(event["detail"]) == {"check": [["git", "status"]]}


async def test_planner_times_out_without_repair_calls(store, project):
    from hybriddev.providers.mock import MockProvider

    _, orch = make(store, {"execution": {"task_timeout_seconds": 1}})
    await orch.start()
    with pytest.raises(PlanningUnavailable, match="planning timed out"):
        await plan_with_agent(orch, project, "plan a feature [mock:sleep:30]", "planned")
    (attempt_id, calls), = MockProvider.calls.items()
    assert attempt_id.startswith("plan-") and attempt_id.endswith("-0") and calls == 1


def test_user_workflow_approval_is_bound_to_imported_content(project):
    from hybriddev.core.service import open_store
    from hybriddev.workflows.engine import user_dir

    original = GOOD.replace('verify: ["{{check}}"]', 'verify: [["python", "-V"]]')
    import_workflow(original)
    assert load_workflow("demo", project)[1] == "user"
    (user_dir() / "demo.yaml").write_text(original.replace('"-V"', '"--version"'))
    assert load_workflow("demo", project)[1] == "unreviewed-user"
    result = runner.invoke(cli, ["run", "--workflow", "demo", "--input", "thing=Z", "--project", str(project), "--mock"])
    assert result.exit_code == 2 and "--trust-commands" in result.output
    assert not open_store().q("SELECT id FROM runs")
