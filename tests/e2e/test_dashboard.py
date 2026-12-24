"""Real-browser test of the web dashboard against a real daemon process (mock provider only).
Skipped automatically if Playwright/Chromium are unavailable."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

pw = pytest.importorskip("playwright.sync_api")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base, token, path, body=None):
    req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))


@pytest.fixture
def daemon(tmp_path, project):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text("providers:\n  codex: {enabled: false, executable: codex}\n  antigravity: {enabled: false, executable: agy}\n  opencode: {enabled: false, executable: opencode}\n  mock: {enabled: true, executable: mock, roles: [lead, worker, reviewer]}\n", encoding="utf-8")
    with (home / "config.yaml").open("a", encoding="utf-8") as config:
        commands = [[sys.executable, "-V"], [sys.executable, "--version"]]
        config.write("verification:\n  profiles:\n    runtime: " + json.dumps(commands) + "\n")
    env = {**os.environ, "HYBRIDDEV_HOME": str(home)}
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "hybriddev.cli.main", "daemon", "--port", str(port)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(60):
        try:
            urllib.request.urlopen(base + "/api/v1/health", timeout=1)
            break
        except Exception:
            time.sleep(0.25)
    else:
        proc.kill()
        pytest.fail("daemon did not start")
    token = (home / "api_token").read_text().strip()
    yield base, token, project
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def test_dashboard_end_to_end(daemon, tmp_path):
    base, token, project = daemon
    plan = {"mode": "planned", "tasks": [
        {"id": "design", "title": "Design API", "description": "noop", "risk": "high"},
        {"id": "build", "title": "Build API", "description": "[mock:write:api.py=x]", "dependencies": ["design"], "write_scope": ["api.py"]}]}
    call(base, token, "/api/v1/runs", {"project_root": str(project), "prompt": "demo", "plan": plan})
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(f"{base}/#token={token}")
        page.get_by_text("Tasks by state").wait_for(timeout=10000)
        assert "token=" not in page.url                      # token scrubbed from the address bar
        page.get_by_role("link", name="Runs & tasks").click()
        page.get_by_role("button", name="Inspect design").wait_for(timeout=10000)
        page.get_by_role("img", name="Task dependency graph").wait_for()
        page.get_by_role("link", name="Approvals").click()
        page.get_by_role("button", name="Approve", exact=False).first.wait_for(timeout=15000)  # high-risk review requested
        page.screenshot(path=os.environ.get("HD_SHOT", str(tmp_path / "approvals.png")))
        page.locator("button", has_text="Approve").first.click()
        page.get_by_role("link", name="Runs & tasks").click()
        deadline = time.time() + 20
        while time.time() < deadline:                        # dependent task runs only after the review is approved
            states = {t["key"]: t["state"] for t in call(base, token, "/api/v1/tasks")}
            if states.get("build") == "SUCCEEDED":
                break
            time.sleep(0.4)
        assert states["design"] == "SUCCEEDED" and states["build"] == "SUCCEEDED"
        page.get_by_role("link", name="Live").click()
        page.get_by_text("connection: live").wait_for(timeout=10000)
        page.get_by_role("link", name="Quota").click()
        page.get_by_text("unknown").first.wait_for()
        browser.close()


def test_workflows_page_run_and_import_gate(daemon):
    base, token, project = daemon
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(f"{base}/#token={token}")
        page.get_by_role("link", name="Workflows").click()
        page.get_by_role("button", name="bugfix").click()
        page.get_by_role("textbox", name="issue").fill("crash on save")
        page.get_by_role("combobox", name="Project root").fill(str(project))
        page.get_by_role("button", name="Start run").click()
        page.get_by_text("started run").wait_for(timeout=10000)
        titles = [t["key"] for t in call(base, token, "/api/v1/tasks")]
        assert titles == ["reproduce", "fix"]            # exactly one run (guards against double-submit)
        # importing a workflow that runs commands requires an explicit confirmation step in the UI
        yml = "version: 1\nname: w1\nstages:\n  - {id: a, title: t, description: d, verify: [[python, -c, pass]]}\n"
        page.get_by_role("textbox", name="Workflow YAML").fill(yml)
        page.get_by_role("button", name="Validate & import").click()
        page.get_by_text("you trust these commands").wait_for(timeout=5000)
        assert "w1" not in call(base, token, "/api/v1/workflows")
        page.get_by_role("button", name="I reviewed them - import").click()
        page.get_by_text("imported w1").wait_for(timeout=5000)
        assert "w1" in call(base, token, "/api/v1/workflows")
        browser.close()


def test_notifications_and_review_visible_in_ui(daemon):
    base, token, project = daemon
    plan = {"mode": "planned", "tasks": [{"id": "m", "title": "Medium task", "description": "[mock:write:m.txt=1]", "risk": "medium", "write_scope": ["m.txt"]},
                                         {"id": "bad", "title": "Bad task", "description": "[mock:fail]", "max_attempts": 1, "write_scope": ["bad/**"]}]}
    call(base, token, "/api/v1/runs", {"project_root": str(project), "prompt": "demo", "plan": plan})
    deadline = time.time() + 20
    while time.time() < deadline:
        notes = call(base, token, "/api/v1/notifications")
        if {"task_failed", "run_completed"} <= {n["kind"] for n in notes}:
            break
        time.sleep(0.4)
    assert {"task_failed", "run_completed"} <= {n["kind"] for n in notes}, call(base, token, "/api/v1/tasks")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(f"{base}/#token={token}")
        page.get_by_text("Task failed: bad").wait_for(timeout=10000)          # shown in the Notifications card
        page.get_by_role("link", name="Runs & tasks").click()
        page.get_by_role("button", name="Inspect m").click()
        page.get_by_text("APPROVE").first.wait_for(timeout=10000)              # the agent-review verdict badge
        page.get_by_role("heading", name="Agent review").wait_for()
        browser.close()


def test_dashboard_requires_new_workflow_review_after_edit(daemon):
    base, token, project = daemon
    folder = project / ".hybriddev" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "check.yaml"
    command = [sys.executable, "-V"]
    workflow = {"name": "local-check", "stages": [
        {"id": "check", "title": "Check", "description": "check Python", "verify": [command]}
    ]}
    path.write_text(json.dumps(workflow), encoding="utf-8")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(f"{base}/#token={token}")
        page.get_by_role("link", name="Workflows").click()
        page.get_by_role("button", name="bugfix").click()
        page.get_by_role("combobox", name="Project root").fill(str(project))
        page.get_by_role("button", name="local-check").click()
        page.get_by_role("button", name="Start run").click()
        page.get_by_role("alert").get_by_text(json.dumps(command, separators=(",", ":")), exact=True).wait_for()
        command[1] = "--version"
        path.write_text(json.dumps(workflow), encoding="utf-8")
        confirm = page.get_by_role("button", name="Approve and run")
        confirm.click()
        page.get_by_role("alert").get_by_text(json.dumps(command, separators=(",", ":")), exact=True).wait_for()
        assert call(base, token, "/api/v1/runs") == []
        confirm.click()
        page.get_by_text("started run").wait_for()
        assert len(call(base, token, "/api/v1/runs")) == 1
        browser.close()
