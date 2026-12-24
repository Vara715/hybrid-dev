import sys

import pytest

from hybriddev.config.settings import load_config
from hybriddev.model_registry import qualification
from hybriddev.model_registry.catalog import latest_qualification, list_models


def _host_cfg():
    return load_config(overrides={"providers": {
        "codex": {"enabled": False}, "antigravity": {"enabled": False}, "opencode": {"enabled": False},
        "mock": {"enabled": True, "roles": ["lead", "worker", "reviewer"]},
    }})


def _scenario(name="smoke", description="[mock:write:answer.txt=42]", verify=None):
    return {
        "name": name,
        "title": f"Qualification: {name}",
        "description": description,
        "category": "implementation",
        "write_scope": ["answer.txt"],
        "files": {"README.md": "Write answer.txt with 42.\n"},
        "verify": verify or [[sys.executable, "-c",
                              "from pathlib import Path; assert Path('answer.txt').read_text().strip() == '42'"]],
    }


async def test_qualification_pass_records_evidence(store, monkeypatch):
    cfg = _host_cfg()
    cfg.qualification.required_tasks = ["smoke"]
    monkeypatch.setattr(qualification, "SCENARIOS", [_scenario()])
    result = await qualification.run_qualification(store, cfg, "mock", "mock-model")
    assert result["passed"] is True and result["score"] == 1.0
    assert result["missing_required"] == [] and result["failure"] == ""
    assert [s["name"] for s in result["scenarios"]] == ["smoke"]
    assert result["scenarios"][0]["passed"] is True and result["scenarios"][0]["state"] == "SUCCEEDED"
    row = latest_qualification(store, "mock", "mock-model")
    assert row is not None and row["passed"] is True and row["suite"] == "standard"
    assert row["results"]["scenarios"][0]["verification"]
    # Discovery metadata was merged without inventing pricing for the mock catalogue.
    record = next(r for r in list_models(store, "mock") if r["model"] == "mock-model")
    assert record["qualified"] is True and record["catalogued"] is True


async def test_qualification_failure_respects_required_tasks_and_threshold(store, monkeypatch):
    cfg = _host_cfg()
    cfg.qualification.required_tasks = ["feature_multifile"]
    monkeypatch.setattr(qualification, "SCENARIOS", [_scenario(
        description="noop",
        verify=[[sys.executable, "-c", "raise SystemExit(1)"]],
    )])
    result = await qualification.run_qualification(store, cfg, "mock", "mock-model")
    assert result["passed"] is False and result["score"] == 0.0
    assert result["missing_required"] == ["feature_multifile"]
    assert result["scenarios"][0]["passed"] is False
    row = latest_qualification(store, "mock", "mock-model")
    assert row is not None and row["passed"] is False


async def test_qualification_requires_known_provider_and_records_unavailable_execution(store, monkeypatch):
    cfg = _host_cfg()
    with pytest.raises(KeyError, match="unknown provider"):
        await qualification.run_qualification(store, cfg, "nope", "x")

    from hybriddev.providers.base import Capabilities, EventKind, Provider, ProviderEvent

    class ManualProvider(Provider):
        async def discover(self):
            return Capabilities(installed=True, execution="manual_handoff", authenticated=True)

        async def execute(self, req):  # pragma: no cover - never reached without automated execution
            yield ProviderEvent(kind=EventKind.COMPLETED)

    from hybriddev.providers.registry import register_provider

    register_provider("manualfake", ManualProvider)
    cfg = load_config(overrides={"providers": {
        "codex": {"enabled": False}, "antigravity": {"enabled": False}, "opencode": {"enabled": False},
        "mock": {"enabled": False},
        "manualfake": {"enabled": True, "executable": "manual", "roles": ["lead", "worker", "reviewer"]},
    }})
    monkeypatch.setattr(qualification, "SCENARIOS", [_scenario()])
    result = await qualification.run_qualification(store, cfg, "manualfake", "manual-model")
    assert result["passed"] is False
    assert "no automated execution mode" in result["failure"]
    row = latest_qualification(store, "manualfake", "manual-model")
    assert row is not None and row["passed"] is False
