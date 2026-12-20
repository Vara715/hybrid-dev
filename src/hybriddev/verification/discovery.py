"""Suggest checks from local project manifests without loading or executing project code."""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path


def _manifest(path: Path, parser) -> dict:
    from hybriddev.security.policy import PathViolation, read_bytes_no_follow

    try:
        data = read_bytes_no_follow(path, 512_001)
    except (OSError, PathViolation):
        return {}
    if len(data) > 512_000:
        return {}
    try:
        parsed = parser(data.decode("utf-8"))
    except (UnicodeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_regular_no_link(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def discover_checks(root: Path) -> list[list[str]]:
    """Return argv candidates. Only explicit user review authorizes their execution."""
    checks = []
    pyproject = _manifest(root / "pyproject.toml", tomllib.loads)
    tools = pyproject.get("tool", {})
    if isinstance(tools, dict):
        if "pytest" in tools or _is_regular_no_link(root / "pytest.ini") or (
            pyproject and not (root / "tests").is_symlink() and (root / "tests").is_dir()
        ):
            checks.append([sys.executable, "-m", "pytest", "-q"])
        if "ruff" in tools or _is_regular_no_link(root / "ruff.toml"):
            checks.append([sys.executable, "-m", "ruff", "check", "."])
        if "mypy" in tools or _is_regular_no_link(root / "mypy.ini"):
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
        if not manager and any(
            not (folder / lock).is_symlink() and (folder / lock).exists()
            for lock in ("pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb")
        ):
            continue
        prefix = ["npm"] if folder == root else ["npm", "--prefix", "frontend"]
        if _is_regular_no_link(folder / "package-lock.json"):
            checks.append([*prefix, "ls", "--all"])
        for name in ("test", "lint", "typecheck", "build"):
            if isinstance(scripts.get(name), str) and scripts[name].strip():
                checks.append([*prefix, "run", name])
    if _is_regular_no_link(root / "Cargo.toml"):
        checks.extend([["cargo", "check", "--offline"], ["cargo", "test", "--offline"]])
    return checks
