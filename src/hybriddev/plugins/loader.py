"""Plugin system (API v1). SECURITY MODEL: a plugin is arbitrary Python that runs IN-PROCESS with your privileges.
It is therefore never loaded until you explicitly trust that exact file (path + SHA-256). If the file changes, it is
refused until you re-trust it. Compatibility is checked statically (without executing the plugin) at install time."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

from hybriddev.config.settings import data_dir
from hybriddev.core.service import open_store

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


def _store():
    store = open_store()
    marker = "plugin_trust_imported_v1"
    if store.meta_get(marker):
        return store
    with store.tx() as c:
        if store.meta_get(marker):
            return store
        legacy = data_dir() / "plugins.json"
        if legacy.exists():
            try:
                records = json.loads(legacy.read_text(encoding="utf-8"))
                for name, record in records.items():
                    path, digest = record["path"], record["sha256"]
                    if not Path(path).is_absolute() or not re.fullmatch("[a-f0-9]{64}", digest):
                        raise ValueError("expected absolute plugin path and SHA-256")
                    c.execute("INSERT INTO trusted_plugins VALUES(?,?,?)", (name, path, digest))
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise PluginError("invalid legacy plugin registry") from error
            store.audit("migration", "plugin.trust_import", str(len(records)))
        store.meta_set(marker, "1")
    return store


def _read() -> dict[str, dict[str, str]]:
    return {row["name"]: {"path": row["path"], "sha256": row["sha256"]}
            for row in _store().q("SELECT * FROM trusted_plugins ORDER BY name")}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect(path: Path) -> dict[str, Any]:
    """Static metadata read (ast) - does NOT execute the plugin."""
    if path.suffix != ".py" or not path.is_file():
        raise PluginError("a plugin must be a single .py file")
    source = path.read_bytes()
    tree = ast.parse(source, filename=str(path))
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
    return {"name": meta["PLUGIN_NAME"], "description": meta.get("PLUGIN_DESCRIPTION", ""),
            "sha256": hashlib.sha256(source).hexdigest()}


def trust(path: Path, expected_digest: str | None = None) -> str:
    """Approve exactly the inspected source and record the decision atomically."""
    path = path.resolve()
    info = inspect(path)
    name, digest = info["name"], info["sha256"]
    if expected_digest is not None and expected_digest != digest:
        raise PluginError("plugin digest differs from the reviewed file")
    store = _store()
    with store.tx() as c:
        changed = c.execute(
            "INSERT INTO trusted_plugins VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET "
            "path=excluded.path,sha256=excluded.sha256 WHERE path!=excluded.path OR sha256!=excluded.sha256",
            (name, str(path), digest)).rowcount
        if changed:
            store.audit("user", "plugin.trust", json.dumps({"name": name, "path": str(path), "sha256": digest}))
    return name


def remove(name: str) -> bool:
    store = _store()
    with store.tx() as c:
        record = store.one("SELECT * FROM trusted_plugins WHERE name=?", (name,))
        if not record:
            return False
        c.execute("DELETE FROM trusted_plugins WHERE name=?", (name,))
        store.audit("user", "plugin.remove", json.dumps(dict(record)))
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
    try:
        records = _read()
    except (PluginError, OSError) as error:
        ERRORS.append(str(error))
        return loaded
    for name, rec in records.items():
        if name in _LOADED:
            continue
        p = Path(rec["path"])
        try:
            source = p.read_bytes()
            if hashlib.sha256(source).hexdigest() != rec["sha256"]:
                ERRORS.append(f"plugin {name}: file modified since it was trusted; refusing to load")
                continue
            spec = importlib.util.spec_from_file_location(f"hybriddev_plugin_{name}", p)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            exec(compile(source, str(p), "exec", dont_inherit=True), mod.__dict__)
            mod.register(PluginAPI())
            _LOADED.add(name)
            loaded.append(name)
        except Exception as e:  # a broken plugin must not take the orchestrator down
            ERRORS.append(f"plugin {name} failed to load: {e!r}")
    return loaded
