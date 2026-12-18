"""Suggest checks from local project manifests without loading or executing project code."""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path


def _manifest(path: Path, parser) -> dict:
    if path.is_symlink() or not path.is_file():
        return {}
    with path.open("rb") as source:
        data = source.read(512_001)
    if len(data) > 512_000:
        return {}
    try:
        parsed = parser(data.decode("utf-8"))
    except (UnicodeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def discover_checks(root: Path) -> list[list[str]]:
    """Return argv candidates. Only explicit user review authorizes their execution."""
    checks = []
    pyproject = _manifest(root / "pyproject.toml", tomllib.loads)
    tools = pyproject.get("tool", {})
    if isinstance(tools, dict):
        if "pytest" in tools or (root / "pytest.ini").is_file() or (pyproject and (root / "tests").is_dir()):
            checks.append([sys.executable, "-m", "pytest", "-q"])
        if "ruff" in tools or (root / "ruff.toml").is_file():
            checks.append([sys.executable, "-m", "ruff", "check", "."])
        if "mypy" in tools or (root / "mypy.ini").is_file():
            checks.append([sys.executable, "-m", "mypy", "."])
    for folder in (root, root / "frontend"):
        if folder.is_symlink():
            continue
        package = _manifest(folder / "package.json", json.loads)
        scripts = package.get("scripts")
        manager = package.get("packageManager", "")
        if not isinstance(scripts, dict) or not isinstance(manager, str):
            continue
        if manager and not manager.startswith("npm@"):
            continue
        if not manager and any((folder / lock).exists() for lock in ("pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb")):
            continue
        prefix = ["npm"] if folder == root else ["npm", "--prefix", "frontend"]
        if (folder / "package-lock.json").is_file():
            checks.append([*prefix, "ls", "--all"])
        for name in ("test", "lint", "typecheck", "build"):
            if isinstance(scripts.get(name), str) and scripts[name].strip():
                checks.append([*prefix, "run", name])
    if (root / "Cargo.toml").is_file():
        checks.extend([["cargo", "check", "--offline"], ["cargo", "test", "--offline"]])
    return checks
