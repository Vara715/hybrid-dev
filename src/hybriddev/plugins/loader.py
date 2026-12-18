"""Plugin system (API v1). SECURITY MODEL: a plugin is arbitrary Python that runs IN-PROCESS with your privileges.
It is therefore never loaded until you explicitly trust that exact file (path + SHA-256). If the file changes, it is
refused until you re-trust it. Compatibility is checked statically (without executing the plugin) at install time."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Callable

from hybriddev.config.settings import data_dir

PLUGIN_API_VERSION = 1

VERIFIERS: dict[str, Callable[[Path], tuple[bool, str]]] = {}
NOTIFIERS: dict[str, Callable[[str, str, str | None], None]] = {}
_LOADED: set[str] = set()
ERRORS: list[str] = []


class PluginError(Exception):
    pass


class PluginAPI:
    """The only surface handed to plugins. Extension points: providers and verification tools."""
    api_version = PLUGIN_API_VERSION

    def register_provider(self, name: str, factory: Callable[..., Any]) -> None:
        from hybriddev.providers.registry import register_provider
        register_provider(name, factory)

    def register_verifier(self, name: str, fn: Callable[[Path], tuple[bool, str]]) -> None:
        """fn(workspace) -> (passed, message). Referenced from a task as verify: [["plugin:<name>"]]."""
        VERIFIERS[name] = fn


    def register_notifier(self, name: str, fn: Callable[[str, str, str | None], None]) -> None:
        """fn(kind, title, body). By default body is None and the title is generic (no project details leave the machine)."""
        NOTIFIERS[name] = fn


def _store_path() -> Path:
    return data_dir() / "plugins.json"


def _read() -> dict[str, dict[str, str]]:
    p = _store_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _write(d: dict[str, dict[str, str]]) -> None:
    _store_path().write_text(json.dumps(d, indent=2), encoding="utf-8")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect(path: Path) -> dict[str, Any]:
    """Static metadata read (ast) - does NOT execute the plugin."""
    if path.suffix != ".py" or not path.is_file():
        raise PluginError("a plugin must be a single .py file")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    meta: dict[str, Any] = {}
    has_register = False
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("PLUGIN_NAME", "PLUGIN_API", "PLUGIN_DESCRIPTION") and isinstance(node.value, ast.Constant):
                meta[node.targets[0].id] = node.value.value
        if isinstance(node, ast.FunctionDef) and node.name == "register":
            has_register = True
    if not has_register:
        raise PluginError("plugin must define register(api)")
    if meta.get("PLUGIN_API") != PLUGIN_API_VERSION:
        raise PluginError(f"incompatible plugin API {meta.get('PLUGIN_API')!r}; this HybridDev provides {PLUGIN_API_VERSION}")
    if not isinstance(meta.get("PLUGIN_NAME"), str) or not meta["PLUGIN_NAME"].replace("-", "").replace("_", "").isalnum():
        raise PluginError("PLUGIN_NAME must be a simple string constant")
    return {"name": meta["PLUGIN_NAME"], "description": meta.get("PLUGIN_DESCRIPTION", "")}


def trust(path: Path) -> str:
    """Record explicit user trust for this exact file. Call only after the user confirmed."""
    path = path.resolve()
    info = inspect(path)
    d = _read()
    d[info["name"]] = {"path": str(path), "sha256": sha256(path)}
    _write(d)
    return info["name"]


def remove(name: str) -> bool:
    d = _read()
    if name not in d:
        return False
    del d[name]
    _write(d)
    return True


def listing() -> dict[str, dict[str, str]]:
    out = {}
    for name, rec in _read().items():
        p = Path(rec["path"])
        status = "trusted" if p.is_file() and sha256(p) == rec["sha256"] else "MODIFIED-or-missing (refused)"
        out[name] = {**rec, "status": status}
    return out


def load_trusted() -> list[str]:
    """Load every trusted, unmodified plugin. Failures are recorded in ERRORS and never crash the host."""
    loaded = []
    for name, rec in _read().items():
        if name in _LOADED:
            continue
        p = Path(rec["path"])
        if not p.is_file() or sha256(p) != rec["sha256"]:
            ERRORS.append(f"plugin {name}: file missing or modified since it was trusted; refusing to load")
            continue
        try:
            spec = importlib.util.spec_from_file_location(f"hybriddev_plugin_{name}", p)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            mod.register(PluginAPI())
            _LOADED.add(name)
            loaded.append(name)
        except Exception as e:  # a broken plugin must not take the orchestrator down
            ERRORS.append(f"plugin {name} failed to load: {e!r}")
    return loaded
