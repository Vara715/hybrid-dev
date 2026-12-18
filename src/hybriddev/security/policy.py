"""Central policy: path validation, secret redaction, approval requirements.
Enforced by the orchestrator independently of anything a model says."""
from __future__ import annotations

import re
from fnmatch import fnmatch
from pathlib import Path

from hybriddev.config.settings import Config

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\b(sk|pk|ghp|gho|ghs|xox[baprs])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd)\b\s*[:=]\s*['\"]?[^\s'\"]{6,}"),
]
SENSITIVE_FILE_GLOBS = [".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", "*.p12", "*.pfx",
                        "credentials*", "*.kdbx", ".netrc", "auth.json", ".npmrc", ".pypirc"]


def redact(text: str) -> str:
    for pat in SECRET_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text


def is_sensitive_file(rel: str) -> bool:
    parts = rel.replace("\\", "/").lower().split("/")
    return bool(set(parts) & {".ssh", ".gnupg", ".aws", ".codex", ".gemini"}) or any(
        fnmatch(parts[-1], g) for g in SENSITIVE_FILE_GLOBS)


class PathViolation(Exception):
    pass


def resolve_inside(root: Path, rel: str) -> Path:
    """Resolve rel under root; reject traversal and symlink escapes."""
    root = root.resolve()
    p = (root / rel).resolve()
    if p != root and root not in p.parents:
        raise PathViolation(f"{rel!r} escapes workspace {root}")
    return p


def in_scope(rel: str, patterns: list[str]) -> bool:
    rel = rel.replace("\\", "/")
    for pat in patterns:
        if pat in ("**", "*") or fnmatch(rel, pat) or fnmatch(rel, pat.rstrip("/") + "/*") or rel.startswith(pat.rstrip("/*") + "/"):
            return True
    return False


def scopes_overlap(a: list[str], b: list[str]) -> bool:
    """Conservative overlap test between two sets of write-scope globs."""
    for x in a:
        for y in b:
            if "**" in (x, y) or x == y:
                return True
            px, py = x.rstrip("*/"), y.rstrip("*/")
            if px.startswith(py) or py.startswith(px) or fnmatch(x, y) or fnmatch(y, x):
                return True
    return False


class Policy:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def requires_approval(self, action: str) -> bool:
        s = self.cfg.security
        table = {"merge": s.approve_merge, "remote_push": s.approve_remote_push,
                 "system_install": s.approve_system_install, "external_deployment": s.approve_external_deployment}
        # Unknown actions that touch external state default to requiring approval.
        return table.get(action, True)
