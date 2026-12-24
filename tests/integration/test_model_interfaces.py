import json
import time

import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hybriddev.api.app import create_app, load_token
from hybriddev.cli.main import app as cli
from hybriddev.config.settings import _merge, global_config_path, load_config
from hybriddev.core.models import Plan
from hybriddev.core.service import open_store, submit_plan
from hybriddev.model_registry.catalog import (
    get_model,
    mark_rate_limited,
    record_qualification,
    sync_discovery,
)
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.providers.base import Capabilities
from hybriddev.providers.registry import Registry

DETAILS = {
    "fake/free-a": {
        "pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "yes",
        "input_types": ["text", "image"], "context_limit": 128000,
    },
    "fake/free-b": {
        "pricing_status": "verified_free", "free": True, "tool_calling": "yes", "reasoning": "no",
        "input_types": ["text"], "context_limit": 32000,
    },
    "fake/paid": {
        "pricing_status": "verified_paid", "free": False, "tool_calling": "yes", "reasoning": "yes",
        "input_types": ["text"], "context_limit": 200000,
    },
}


def fake_caps(models=("fake/free-a", "fake/free-b", "fake/paid")):
    return {"fakefree": Capabilities(
        installed=True, version="fake-1", authenticated=True, execution="automated",
        structured_output="yes", streaming="yes", models=list(models),
        model_details={m: DETAILS[m] for m in models}, status="implemented",
    )}


def api_cfg(over=None):
    base = {
        "providers": {
            "codex": {"enabled": False}, "antigravity": {"enabled": False}, "opencode": {"enabled": False},
            "mock": {"enabled": False},
            "fakefree": {
                "enabled": True, "executable": "fake", "tier": "free", "requires_free_model": True,
                "roles": ["lead", "worker", "reviewer"], "preferred_models": ["fake/free-a", "fake/free-b"],
            },
        },
        "routing": {"preferred_lead": "fakefree", "preferred_senior": "fakefree", "preferred_worker": "fakefree"},
    }
    if over:
        base = _merge(base, over)
    return load_config(overrides=base)


def api_client(store, cfg=None, caps=None):
    cfg = cfg or api_cfg()
    orch = Orchestrator(store, cfg, Registry(cfg))
    if caps is not None:
        orch.caps = caps
    client = TestClient(create_app(store, cfg, orch, run_scheduler=False))
    headers = {"Authorization": f"Bearer {load_token()}"}
    return client, headers


def test_api_model_catalog_toggle_reset_brain_and_task_model_fields(store, project):
    cfg = api_cfg()
    caps = fake_caps()
    sync_discovery(store, cfg, caps)
    record_qualification(store, "fakefree", "fake/free-a", "standard", "v1", True, 1.0, {"ok": True}, 1, 2)
    client, headers = api_client(store, cfg, caps)

    catalog = client.get("/api/v1/models", headers=headers)
    assert catalog.status_code == 200
    provider = catalog.json()["fakefree"]
    assert provider["enabled"] is True and provider["tier"] == "free"
    assert provider["installed"] is True and provider["execution"] == "automated"
    assert provider["discovered"] == ["fake/free-a", "fake/free-b", "fake/paid"]
    assert provider["preferred_models"] == ["fake/free-a", "fake/free-b"]
    assert provider["brain"]
    rows = {r["model"]: r for r in provider["models"]}
    assert rows["fake/free-a"]["qualified"] is True and rows["fake/free-b"]["qualified"] is False
    assert rows["fake/free-a"]["free"] is True and rows["fake/paid"]["free"] is False

    qualified = client.get("/api/v1/models?provider=fakefree&qualified=true", headers=headers).json()
    assert [r["model"] for r in qualified["fakefree"]["models"]] == ["fake/free-a"]
    free_only = client.get("/api/v1/models?provider=fakefree&free=true", headers=headers).json()
    assert {r["model"] for r in free_only["fakefree"]["models"]} == {"fake/free-a", "fake/free-b"}
    experimental = client.get("/api/v1/models?provider=fakefree&experimental=true", headers=headers).json()
    assert {r["model"] for r in experimental["fakefree"]["models"]} == {"fake/free-b", "fake/paid"}
    assert client.get("/api/v1/models?provider=unknown", headers=headers).json() == {}

    toggled = client.patch("/api/v1/models/fakefree", headers=headers,
                           json={"model": "fake/free-b", "enabled": False})
    assert toggled.status_code == 200 and toggled.json()["enabled"] is False
    assert dict(store.one("SELECT action,actor FROM audit WHERE action='model.disable'")) == {
        "action": "model.disable", "actor": "api-user"}
    assert client.patch("/api/v1/models/fakefree", headers=headers,
                        json={"model": "missing", "enabled": True}).status_code == 404
    assert client.patch("/api/v1/models/nope", headers=headers,
                        json={"model": "fake/free-b", "enabled": True}).status_code == 404

    mark_rate_limited(store, "fakefree", "fake/free-a", time.time() + 300)
    reset = client.post("/api/v1/models/reset", headers=headers,
                        json={"provider": "fakefree", "model": "fake/free-a", "stats": True})
    assert reset.status_code == 200
    assert reset.json() == {"updated": 1, "provider": "fakefree", "model": "fake/free-a", "stats": True}
    assert get_model(store, "fakefree", "fake/free-a")["rate_limited_until"] is None
    assert store.one("SELECT action FROM audit WHERE action='model.reset'")["action"] == "model.reset"
    assert client.post("/api/v1/models/reset", headers=headers,
                       json={"provider": "fakefree", "model": "missing"}).status_code == 404

    brain = client.get("/api/v1/brain", headers=headers)
    assert brain.status_code == 200
    assert brain.json()["active_brain"]["provider"] == "fakefree"
    assert brain.json()["active_brain"]["model"] == "fake/free-a"
    assert brain.json()["routing"]["preferred_lead"] == "fakefree"
    overview = client.get("/api/v1/overview", headers=headers).json()
    assert overview["active_brain"]["provider"] == "fakefree"

    plan = Plan.model_validate({"mode": "planned", "tasks": [
        {"id": "a", "title": "a", "description": "noop"}]})
    rid = submit_plan(store, cfg, project, "prompt", plan)
    tid = store.one("SELECT id FROM tasks WHERE key='a'")["id"]
    with store.tx() as c:
        c.execute("UPDATE tasks SET assigned_model=?,assigned_provider=? WHERE id=?", ("fake/free-a", "fakefree", tid))
        c.execute("INSERT INTO routing_decisions(task_id,provider,model,score,explanation,ts) VALUES(?,?,?,?,?,?)",
                  (tid, "fakefree", "fake/free-a", 1.0, json.dumps(["selected"]), time.time()))
    listing = client.get(f"/api/v1/tasks?run_id={rid}", headers=headers).json()
    assert listing[0]["assigned_model"] == "fake/free-a"
    routing = client.get(f"/api/v1/tasks/{tid}/routing", headers=headers).json()
    assert routing[0]["provider"] == "fakefree" and routing[0]["model"] == "fake/free-a"
    detail = client.get(f"/api/v1/tasks/{tid}", headers=headers).json()
    assert detail["task"]["assigned_model"] == "fake/free-a" and detail["routing"][0]["model"] == "fake/free-a"


def test_api_qualification_safety_background_wait_and_latest(store, monkeypatch):
    cfg = api_cfg()
    caps = fake_caps()
    sync_discovery(store, cfg, caps)
    record_qualification(store, "fakefree", "fake/free-a", "standard", "v1", True, 0.9, {"ok": True}, 1, 2)
    client, headers = api_client(store, cfg, caps)

    # Zero-paid guard: paid or unknown-priced models cannot be qualified by default.
    paid = client.post("/api/v1/models/qualify", headers=headers,
                       json={"provider": "fakefree", "model": "fake/paid"})
    assert paid.status_code == 409 and "zero-paid" in paid.json()["detail"]["error"]
    assert client.post("/api/v1/models/qualify", headers=headers,
                       json={"provider": "fakefree", "model": "missing"}).status_code == 404
    assert client.post("/api/v1/models/qualify", headers=headers,
                       json={"provider": "nope", "model": "fake/free-a"}).status_code == 404

    calls = []

    async def fake_qualify(store_arg, cfg_arg, provider, model, suite="standard"):
        calls.append((provider, model, suite))
        return {"provider": provider, "model": model, "suite": suite, "passed": True, "score": 1.0,
                "min_pass_rate": 0.75, "scenarios": [], "failure": None}

    import hybriddev.model_registry.qualification as qualification
    monkeypatch.setattr(qualification, "run_qualification", fake_qualify)

    started = client.post("/api/v1/models/qualify?wait=true", headers=headers,
                          json={"provider": "fakefree", "model": "fake/free-b", "suite": "standard"})
    assert started.status_code == 202
    body = started.json()
    assert body["status"] == "passed" and body["passed"] is True and body["model"] == "fake/free-b"
    assert calls == [("fakefree", "fake/free-b", "standard")]
    emitted = store.q("SELECT payload FROM events WHERE kind='model.qualification'")
    assert emitted and json.loads(emitted[-1]["payload"])["passed"] is True

    latest = client.get("/api/v1/models/qualifications?provider=fakefree&model=fake/free-a", headers=headers).json()
    assert latest["latest"]["passed"] is True and latest["latest"]["score"] == 0.9


def test_api_discover_uses_registered_mock_provider_only(store):
    cfg = api_cfg({"providers": {
        "fakefree": {"enabled": False},
        "mock": {"enabled": True},
    }})
    client, headers = api_client(store, cfg, {})
    discovered = client.post("/api/v1/models/discover", headers=headers)
    assert discovered.status_code == 200
    body = discovered.json()
    assert body["changed"] >= 1 and "mock" in body["providers"]
    mock = body["providers"]["mock"]
    assert mock["installed"] is True and mock["discovered"] == ["mock-model"]
    assert any(r["model"] == "mock-model" for r in mock["models"])
    assert store.one("SELECT action FROM audit WHERE action='model.discover'")["action"] == "model.discover"


def _write_cli_config():
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({
        "providers": {
            "codex": {"enabled": False}, "antigravity": {"enabled": False}, "opencode": {"enabled": False},
            "mock": {"enabled": False},
            "fakefree": {
                "enabled": True, "executable": "fake", "tier": "free", "requires_free_model": True,
                "roles": ["lead", "worker", "reviewer"], "preferred_models": ["fake/free-a", "fake/free-b"],
            },
        },
        "routing": {"preferred_lead": "fakefree", "preferred_senior": "fakefree", "preferred_worker": "fakefree"},
    }), encoding="utf-8")


def test_cli_models_listing_toggle_reset_and_qualification(monkeypatch):
    _write_cli_config()
    cfg = load_config()
    store = open_store()
    caps = fake_caps()
    sync_discovery(store, cfg, caps)
    record_qualification(store, "fakefree", "fake/free-a", "standard", "v1", True, 1.0, {"ok": True}, 1, 2)
    record_qualification(store, "fakefree", "fake/free-b", "standard", "v1", True, 1.0, {"ok": True}, 1, 2)
    mark_rate_limited(store, "fakefree", "fake/free-a", time.time() + 300)
    runner = CliRunner()

    listed = runner.invoke(cli, ["models", "--json"])
    assert listed.exit_code == 0, listed.output
    payload = json.loads(listed.output)
    assert payload["preferred_brain"] == "fakefree"
    assert payload["active_brain"]["provider"] == "fakefree"
    assert len(payload["models"]) == 3
    assert {r["model"] for r in payload["models"]} == {"fake/free-a", "fake/free-b", "fake/paid"}
    text = runner.invoke(cli, ["models"])
    assert text.exit_code == 0 and "preferred brain: fakefree" in text.output

    disabled = runner.invoke(cli, ["models", "disable", "fakefree", "fake/free-a", "--json"])
    assert disabled.exit_code == 0 and json.loads(disabled.output)["enabled"] is False
    enabled = runner.invoke(cli, ["models", "enable", "fakefree", "fake/free-a", "--json"])
    assert enabled.exit_code == 0 and json.loads(enabled.output)["enabled"] is True
    reset = runner.invoke(cli, ["models", "reset", "fakefree", "--stats", "--json"])
    assert reset.exit_code == 0 and json.loads(reset.output)["updated"] == 3
    assert all(get_model(store, "fakefree", m)["rate_limited_until"] is None for m in DETAILS)
    assert runner.invoke(cli, ["models", "disable", "nope", "x"]).exit_code != 0
    assert runner.invoke(cli, ["models", "enable", "fakefree", "missing"]).exit_code != 0

    calls = []

    async def fake_qualify(store_arg, cfg_arg, provider, model, suite="standard"):
        calls.append((provider, model, suite))
        return {"provider": provider, "model": model, "suite": suite, "passed": True, "score": 1.0,
                "min_pass_rate": 0.75, "scenarios": [], "failure": None}

    import hybriddev.model_registry.qualification as qualification
    monkeypatch.setattr(qualification, "run_qualification", fake_qualify)
    qualified = runner.invoke(cli, ["models", "qualify", "fakefree", "fake/free-b", "--suite", "standard", "--json"])
    assert qualified.exit_code == 0, qualified.output
    assert json.loads(qualified.output)["passed"] is True
    alias = runner.invoke(cli, ["qualify", "fakefree", "fake/free-b", "--json"])
    assert alias.exit_code == 0, alias.output
    assert calls == [("fakefree", "fake/free-b", "standard"), ("fakefree", "fake/free-b", "standard")]

    blocked = runner.invoke(cli, ["models", "qualify", "fakefree", "fake/paid", "--json"])
    assert blocked.exit_code != 0 and "zero-paid" in blocked.output
    missing = runner.invoke(cli, ["qualify", "fakefree", "missing", "--json"])
    assert missing.exit_code != 0 and "unknown model" in missing.output
    assert calls == [("fakefree", "fake/free-b", "standard"), ("fakefree", "fake/free-b", "standard")]


def test_cli_discover_uses_safe_mock_provider(monkeypatch):
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"providers": {
        "codex": {"enabled": False}, "antigravity": {"enabled": False}, "opencode": {"enabled": False},
        "mock": {"enabled": True},
    }}), encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(cli, ["models", "discover", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["changed"] >= 1 and "mock" in payload["providers"]
    assert "mock-model" in payload["providers"]["mock"]["models"]
