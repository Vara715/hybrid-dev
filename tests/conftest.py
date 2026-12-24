import subprocess
from pathlib import Path

import pytest

from hybriddev.config.settings import load_config
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.providers.mock import MockProvider
from hybriddev.providers.registry import Registry
from hybriddev.storage.db import Store


def sh(cwd, *a):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HYBRIDDEV_HOME", str(tmp_path / "home"))
    MockProvider.calls.clear()


@pytest.fixture
def project(tmp_path) -> Path:
    p = tmp_path / "proj"
    p.mkdir()
    sh(p, "git", "init", "-q", "-b", "main")
    (p / "README.md").write_text("hello\n")
    (p / "app.py").write_text("def add(a, b):\n    return a + b\n")
    sh(p, "git", "add", "-A")
    sh(p, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return p


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "t.db")


def make(store, cfg_over=None):
    base = {"providers": {"codex": {"enabled": False}, "antigravity": {"enabled": False},
                          "opencode": {"enabled": False}, "mock": {"enabled": True}}}
    if cfg_over:
        from hybriddev.config.settings import _merge
        base = _merge(base, cfg_over)
    cfg = load_config(overrides=base)
    reg = Registry(cfg)
    return cfg, Orchestrator(store, cfg, reg)
