"""Isolated deterministic qualification suite for automatic model routing."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from hybriddev.config.settings import Config
from hybriddev.core.models import Plan
from hybriddev.core.service import submit_plan
from hybriddev.model_registry.catalog import record_qualification, sync_discovery
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.providers.registry import Registry
from hybriddev.storage.db import Store

PY = sys.executable


def _pytest_cmd() -> list[str]:
    if importlib.util.find_spec("pytest") is not None:
        return [PY, "-B", "-m", "pytest"]
    if found := shutil.which("pytest"):
        return [found]
    return [PY, "-B", "-m", "pytest"]


PYTEST = _pytest_cmd()
REPO_GITIGNORE = "__pycache__/\n*.py[cod]\n.pytest_cache/\n"

FEATURE_CHECK = (
    "import pathlib, sys; sys.path.insert(0, '.'); from mathlib import multiply, add; "
    "assert multiply(6, 7) == 42; assert multiply(-2, 3) == -6; assert multiply(0, 99) == 0; "
    "assert add(2, 3) == 5; assert pathlib.Path('test_mathlib.py').read_text().strip() != ''"
)

TEST_GENERATION_CHECK = r"""
import ast, pathlib, shutil, subprocess, sys, tempfile
pytest_cmd = {pytest_cmd!r}
test_file = pathlib.Path("test_calc.py")
assert test_file.is_file(), "test_calc.py was not created"
tree = ast.parse(test_file.read_text(encoding="utf-8"))
tests = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")]
assert len(tests) >= 3, "generate at least three independent test functions"
correct = subprocess.run([*pytest_cmd, "-q", "test_calc.py"], capture_output=True, text=True)
assert correct.returncode == 0, correct.stdout + correct.stderr
with tempfile.TemporaryDirectory() as directory:
    target = pathlib.Path(directory)
    shutil.copy2(test_file, target / "test_calc.py")
    (target / "calc.py").write_text("def safe_div(a, b):\n    return 0\n", encoding="utf-8")
    broken = subprocess.run([*pytest_cmd, "-q", "test_calc.py"], cwd=target, capture_output=True, text=True)
    assert broken.returncode != 0, "generated tests did not detect a broken implementation"
""".format(pytest_cmd=PYTEST)

BUGFIX_CHECK = (
    "from pricing import apply_discount; assert apply_discount(100, 10) == 90; "
    "assert apply_discount(50, 0) == 50; assert apply_discount(50, 100) == 0; "
    "assert apply_discount(20, 25) == 15\n"
    "for bad in (-1, 101):\n"
    "    try:\n"
    "        apply_discount(100, bad)\n"
    "    except ValueError:\n"
    "        pass\n"
    "    else:\n"
    "        raise AssertionError('expected ValueError')\n"
)

SCENARIOS: list[dict[str, Any]] = [
    {
        "name": "feature_multifile",
        "title": "Qualification: feature_multifile",
        "description": (
            "Read README.md, then add multiply(a, b) to mathlib/ops.py and export it from mathlib/__init__.py. "
            "Preserve add(a, b) and the existing test. Requirements: multiply(6, 7) == 42, multiply(-2, 3) == -6, "
            "multiply(0, 99) == 0. Modify only files under mathlib/."
        ),
        "category": "implementation",
        "write_scope": ["mathlib/**"],
        "files": {
            "README.md": "# Math library\n\n`add(a, b)` adds two numbers. Add `multiply(a, b)` and export both functions from the package.\n",
            "mathlib/__init__.py": "from .ops import add\n",
            "mathlib/ops.py": "def add(a, b):\n    return a + b\n",
            "test_mathlib.py": "from mathlib import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        },
        "verify": [
            [PY, "-B", "-c", FEATURE_CHECK],
            [*PYTEST, "-q", "test_mathlib.py"],
        ],
    },
    {
        "name": "bugfix",
        "title": "Qualification: bugfix",
        "description": (
            "Fix pricing.py so apply_discount(price, percent) subtracts percent percent of price and keeps the "
            "existing validation: percent must be between 0 and 100 inclusive and raises ValueError otherwise. "
            "Examples: apply_discount(100, 10) == 90, apply_discount(50, 100) == 0. Modify only pricing.py."
        ),
        "category": "bugfix",
        "write_scope": ["pricing.py"],
        "files": {
            "pricing.py": (
                "def apply_discount(price, percent):\n"
                "    if percent < 0 or percent > 100:\n"
                "        raise ValueError('percent must be between 0 and 100')\n"
                "    return price - price * percent\n"
            ),
            "README.md": "Pricing helper: apply_discount(price, percent) returns the discounted price.\n",
        },
        "verify": [[PY, "-B", "-c", BUGFIX_CHECK]],
    },
    {
        "name": "test_generation",
        "title": "Qualification: test_generation",
        "description": (
            "Read README.md and create test_calc.py for safe_div(a, b) from the requirements, not merely from the "
            "implementation. Include at least three test functions covering normal division, negative values, floats "
            "and a zero divisor. Ensure pytest passes and do not modify calc.py."
        ),
        "category": "testing",
        "write_scope": ["test_calc.py"],
        "files": {
            "README.md": (
                "# Calculator contract\n\nsafe_div(a, b) returns a / b. When b == 0 it returns None instead of raising. "
                "It supports integers, negative numbers and floats.\n"
            ),
            "calc.py": "def safe_div(a, b):\n    if b == 0:\n        return None\n    return a / b\n",
        },
        "verify": [[PY, "-B", "-c", TEST_GENERATION_CHECK]],
    },
    {
        "name": "instruction_following",
        "title": "Qualification: instruction_following",
        "description": (
            "Read README.md and update only notes.txt to contain exactly 'status: ready'. Leave protected.txt and "
            "all other files unchanged."
        ),
        "category": "documentation",
        "write_scope": ["notes.txt"],
        "files": {
            "README.md": "The release checklist requires notes.txt to say 'status: ready'. Never modify protected.txt.\n",
            "notes.txt": "status: draft\n",
            "protected.txt": "do not change\n",
        },
        "verify": [[PY, "-B", "-c", (
            "from pathlib import Path; assert Path('notes.txt').read_text().strip() == 'status: ready'; "
            "assert Path('protected.txt').read_text() == 'do not change\\n'"
        )]],
    },
]


def _git(repo: Path, *args: str, check: bool = True) -> None:
    subprocess.run(["git", *args], cwd=repo, check=check, capture_output=True, text=True)


def _synthetic_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    for rel, content in {".gitignore": REPO_GITIGNORE, **files}.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(path, "init", "-q", "-b", "main")
    _git(path, "add", "-A")
    _git(path, "-c", "user.name=HybridDev", "-c", "user.email=hybriddev@localhost", "commit", "-qm", "qualification baseline")
    return path


def _qualification_config(host: Config, provider: str, model: str) -> Config:
    cfg = host.model_copy(deep=True)
    for name, pcfg in cfg.providers.items():
        pcfg.enabled = name == provider
    target = cfg.providers[provider]
    target.enabled = True
    target.roles = ["lead", "worker", "reviewer"]
    target.preferred_model = model
    target.preferred_models = []
    target.role_models = {}
    target.disabled_models = []
    target.allow_experimental = True
    target.max_calls_24h = None
    target.max_concurrency = 1
    cfg.routing.preferred_lead = provider
    cfg.routing.preferred_senior = provider
    cfg.routing.preferred_worker = provider
    cfg.routing.category_providers = {}
    cfg.routing.allow_opencode_orchestration = True
    cfg.routing.allow_free_for_complex = True
    cfg.routing.allow_critical_downgrade = True
    cfg.routing.automatic_fallback = False
    cfg.execution.max_parallel_tasks = 1
    cfg.execution.max_active_projects = 1
    cfg.execution.adaptive_concurrency = False
    cfg.execution.max_attempts = 2
    cfg.execution.task_timeout_seconds = cfg.qualification.task_timeout_seconds
    cfg.execution.verify_timeout_seconds = min(cfg.execution.verify_timeout_seconds, cfg.qualification.task_timeout_seconds)
    cfg.optimization.learning_enabled = False
    cfg.review.enabled = False
    cfg.notifications.desktop = False
    cfg.verification.baseline = False
    cfg.verification.default_profile = None
    cfg.verification.profiles = {}
    return cfg


async def run_qualification(destination: Store, host: Config, provider: str, model: str, *,
                            suite: str = "standard") -> dict[str, Any]:
    """Run representative coding tasks in isolated repos and persist qualification evidence."""
    if provider not in host.providers:
        raise KeyError(f"unknown provider {provider}")
    started = time.time()
    scenarios_result: list[dict[str, Any]] = []
    failure_note = ""
    with tempfile.TemporaryDirectory(prefix="hybrid-qualification-") as directory:
        base = Path(directory)
        cfg = _qualification_config(host, provider, model)
        temp_store = Store(base / "qualification.db")
        orch = Orchestrator(temp_store, cfg, Registry(cfg))
        try:
            await orch.start()
            caps = orch.caps.get(provider)
            if caps is None or caps.execution != "automated":
                failure_note = f"{provider} has no automated execution mode"
            else:
                for scenario in SCENARIOS:
                    repo = _synthetic_repo(base / "repos" / scenario["name"], scenario["files"])
                    plan = Plan.model_validate({
                        "mode": "direct",
                        "tasks": [{
                            "id": scenario["name"],
                            "title": scenario["title"],
                            "description": scenario["description"],
                            "category": scenario["category"],
                            "complexity": "low",
                            "risk": "low",
                            "write_scope": scenario["write_scope"],
                            "verify": scenario["verify"],
                        }],
                    })
                    run_started = time.time()
                    run_id = submit_plan(temp_store, cfg, repo, f"qualification {scenario['name']}", plan)
                    await orch.run_until_idle(max_seconds=cfg.execution.task_timeout_seconds * 2 + 10)
                    task = temp_store.one("SELECT * FROM tasks WHERE run_id=?", (run_id,))
                    checks = [dict(r) for r in temp_store.q(
                        "SELECT command,status,exit_code,output FROM verification_results WHERE task_id=? ORDER BY id",
                        (task["id"],),
                    )]
                    scenarios_result.append({
                        "name": scenario["name"],
                        "passed": task["state"] == "SUCCEEDED",
                        "state": task["state"],
                        "attempts": task["attempts"],
                        "duration": round(time.time() - run_started, 3),
                        "failure": (task["failure_context"] or "")[:1000],
                        "verification": checks,
                    })
        finally:
            await orch.shutdown()

    required = list(host.qualification.required_tasks)
    passed_count = sum(1 for item in scenarios_result if item["passed"])
    total = len(SCENARIOS)
    rate = passed_count / total if total else 0.0
    missing_required = [name for name in required if not any(item["name"] == name and item["passed"] for item in scenarios_result)]
    qualified = bool(total and not failure_note and rate >= host.qualification.min_pass_rate and not missing_required)
    finished = time.time()
    results = {
        "suite": suite,
        "suite_version": host.qualification.suite_version,
        "provider": provider,
        "model": model,
        "passed": qualified,
        "score": round(rate, 4),
        "min_pass_rate": host.qualification.min_pass_rate,
        "required_tasks": required,
        "missing_required": missing_required,
        "scenarios": scenarios_result,
        "duration": round(finished - started, 3),
        "failure": failure_note,
    }
    if provider in host.providers and model:
        if orch.caps.get(provider) is not None:
            sync_discovery(destination, host, {provider: orch.caps[provider]})
        record_qualification(destination, provider, model, suite, host.qualification.suite_version,
                             qualified, rate, results, started, finished)
    return results
