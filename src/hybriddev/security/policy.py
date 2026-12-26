"""Central policy: path validation, secret redaction, approval requirements.
Enforced by the orchestrator independently of anything a model says."""
from __future__ import annotations

import os
import re
import stat
from fnmatch import fnmatch
from pathlib import Path

from hybriddev.config.settings import Config

_KEYWORD_SECRET = re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd)\b\s*([:=])\s*(['\"]?)([^\s'\"]{6,})")
_TS_PRIMITIVES = {
    "string", "number", "boolean", "bigint", "symbol", "object",
    "unknown", "never", "null", "undefined", "void",
}
_TYPE_DELIMITERS = (",", ")", ";", "|", "&", "=", "<", ">", "}")

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\b(sk|pk|ghp|gho|ghs|xox[baprs])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    _KEYWORD_SECRET,
]
SENSITIVE_FILE_GLOBS = [".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", "*.p12", "*.pfx",
                        "credentials*", "*.kdbx", ".netrc", "auth.json", ".npmrc", ".pypirc"]


def _replace_keyword_secret(match: re.Match[str]) -> str:
    sep, quote, raw = match.group(2), match.group(3), match.group(4)
    if sep == ":" and not quote:
        stripped = raw.rstrip("),:;|&=<>}")
        suffix = raw[len(stripped):]
        trailing = suffix or match.string[match.end():match.end() + 4].lstrip()[:1]
        base = stripped.removesuffix("[]")
        # Ignore pure unquoted TypeScript/Python type annotations like `token: string)`,
        # `readonly password: string` at end-of-line, or `const token: WorldObject =`.
        if base in _TS_PRIMITIVES and (not trailing or trailing[:1] in _TYPE_DELIMITERS):
            return match.group(0)
        if trailing[:1] in _TYPE_DELIMITERS and len(base) >= 2 and base[0].isupper() and base.isalpha():
            return match.group(0)
    return "[REDACTED]"


def redact(text: str) -> str:
    for pat in SECRET_PATTERNS:
        text = pat.sub(_replace_keyword_secret if pat is _KEYWORD_SECRET else "[REDACTED]", text)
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


def ensure_no_symlink_inside(root: Path, path: Path) -> Path:
    """Return resolved path under root, rejecting traversal and any symlink component below root."""
    real_root = root.resolve()
    real_path = path.resolve()
    if real_path != real_root and real_root not in real_path.parents:
        raise PathViolation(f"{path} is outside the allowed directory {real_root}")
    for base in (root, real_root):
        try:
            rel = path.relative_to(base)
        except ValueError:
            continue
        cur = base
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                raise PathViolation(f"{path} traverses a symbolic link inside {real_root}")
        break
    return real_path


def read_bytes_no_follow(path: Path, max_bytes: int | None = None) -> bytes:
    """Read a regular file without following a final symlink component (POSIX O_NOFOLLOW)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PathViolation(f"{path} is not a regular file")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            return stream.read() if max_bytes is None else stream.read(max_bytes)
    finally:
        if fd >= 0:
            os.close(fd)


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
