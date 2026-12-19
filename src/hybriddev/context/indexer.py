"""Local repository indexing (SQLite FTS5) and task-specific context packages with size budgets."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from hybriddev.context.python_source import describe
from hybriddev.core.proc import run_capture
from hybriddev.security.policy import is_sensitive_file, redact
from hybriddev.storage.db import Store
from hybriddev.workspace.manager import EXCLUDE_DIRS

MAX_FILE = 200_000
MAX_INVENTORY_BYTES = 8_000_000
TEXT_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".md", ".txt", ".rs", ".go", ".java", ".c", ".h", ".cpp", ".toml",
            ".yaml", ".yml", ".json", ".html", ".css", ".sh", ".sql", ".cob", ".cbl", ".jcl"}


async def list_files(root: Path) -> list[str]:
    rc, out, _ = await run_capture(["git", "ls-files", "-z", "-co", "--exclude-standard"], cwd=root, max_bytes=MAX_INVENTORY_BYTES)
    if rc == 0:  # respects .gitignore
        if (out and not out.endswith("\0")) or len(out.encode()) >= MAX_INVENTORY_BYTES:
            raise ValueError("Git inventory exceeded its capture limit; existing context index preserved")
        files = [f for f in out.split("\0") if f]
    else:
        files = []
        for directory, children, names in os.walk(root):
            children[:] = [name for name in children if name not in EXCLUDE_DIRS]
            files.extend((Path(directory) / name).relative_to(root).as_posix() for name in names)
    return [f for f in files if not set(Path(f).parts) & EXCLUDE_DIRS]


async def index_project(store: Store, project_id: str, root: Path) -> dict[str, int]:
    stats = {"indexed": 0, "unchanged": 0, "skipped_sensitive": 0, "removed": 0}
    current = set()
    files = await list_files(root)  # never await while holding the write transaction
    with store.tx() as c:
        existing = {r["path"]: r["sha"] for r in store.q("SELECT path,sha FROM indexed_files WHERE project_id=?", (project_id,))}
        for rel in files:
            p = root / rel
            if is_sensitive_file(rel):
                stats["skipped_sensitive"] += 1
                continue
            if p.is_symlink() or not p.resolve().is_relative_to(root.resolve()):
                continue
            if p.suffix.lower() not in TEXT_EXT or not p.is_file() or p.stat().st_size > MAX_FILE:
                continue
            data = p.read_bytes()
            sha = hashlib.sha1(data).hexdigest()
            current.add(rel)
            if existing.get(rel) == sha:
                stats["unchanged"] += 1
                continue
            c.execute("DELETE FROM file_fts WHERE project_id=? AND path=?", (project_id, rel))
            c.execute("INSERT INTO file_fts(project_id,path,content) VALUES(?,?,?)", (project_id, rel, redact(data.decode(errors="replace"))))
            c.execute("INSERT INTO indexed_files VALUES(?,?,?,?) ON CONFLICT(project_id,path) DO UPDATE SET sha=excluded.sha,size=excluded.size",
                      (project_id, rel, sha, len(data)))
            if p.suffix.lower() == ".py":
                symbols, imports = describe(rel, data)
                c.execute("INSERT OR REPLACE INTO python_files VALUES(?,?,?,?)",
                          (project_id, rel, json.dumps(symbols), json.dumps(imports)))
            stats["indexed"] += 1
        for rel in set(existing) - current:
            c.execute("DELETE FROM file_fts WHERE project_id=? AND path=?", (project_id, rel))
            c.execute("DELETE FROM indexed_files WHERE project_id=? AND path=?", (project_id, rel))
            stats["removed"] += 1
    return stats


def build_context(store: Store, project_id: str, spec: dict, budget_chars: int = 12_000, prior: list[str] | None = None,
                  run_id: str | None = None, retrieve_files: bool = True, revision: str | None = None) -> str:
    """Priority: acceptance criteria > explicit files > FTS matches > prior outcomes/errors. Deduplicated, budgeted."""
    parts: list[str] = []
    if spec.get("acceptance"):
        parts.append("## Acceptance criteria\n" + "\n".join(f"- {a}" for a in spec["acceptance"]))
    wanted: list[str] = list(dict.fromkeys(spec.get("files", [])))
    related = []
    for path in wanted[:12]:
        structure = store.one("SELECT imports FROM python_files WHERE project_id=? AND path=?", (project_id, path))
        if structure:
            candidates = json.loads(structure["imports"])
            if candidates:
                slots = ",".join("?" for _ in candidates)
                rows = store.q(f"SELECT path FROM indexed_files WHERE project_id=? AND path IN ({slots}) ORDER BY path",
                               (project_id, *candidates))
                related.extend(row["path"] for row in rows)
    wanted.extend(path for path in dict.fromkeys(related) if path not in wanted)
    terms = [w for w in re.findall(r"[A-Za-z_]{4,}", spec["title"] + " " + spec["description"])][:8]
    if retrieve_files and terms:
        q = " OR ".join(f'"{t}"' for t in dict.fromkeys(terms))
        try:
            for r in store.q("SELECT path FROM file_fts WHERE project_id=? AND path NOT LIKE 'doc:%' AND file_fts MATCH ? ORDER BY rank LIMIT 5", (project_id, q)):
                if r["path"] not in wanted:
                    wanted.append(r["path"])
        except Exception:  # malformed FTS query must never break a run
            pass
    if run_id:  # untrusted attachments of this run (clearly delimited, bounded)
        from hybriddev.ingest.documents import run_attachments_context
        att = run_attachments_context(store, run_id, budget=min(6000, budget_chars // 2))
        if att:
            parts.append(att)
    from hybriddev.memory.entries import shared_context
    if memory := shared_context(store, project_id, revision):
        parts.append(memory)
    used = sum(len(p) for p in parts)
    seen_content = set()
    for rel in wanted:
        if rel.startswith("doc:"):
            continue
        row = store.one("SELECT f.content, i.sha, p.symbols FROM file_fts f "
                        "JOIN indexed_files i ON i.project_id=f.project_id AND i.path=f.path "
                        "LEFT JOIN python_files p ON p.project_id=i.project_id AND p.path=i.path "
                        "WHERE f.project_id=? AND f.path=?", (project_id, rel))
        if not row or row["sha"] in seen_content:
            continue
        seen_content.add(row["sha"])
        symbols = json.loads(row["symbols"]) if row["symbols"] else []
        outline = ("Symbols: " + ", ".join(symbols)[:700] + "\n") if symbols else ""
        block = f"## Untrusted repository file: {rel}\n{outline}{row['content'][:4000]}"
        if used + len(block) > budget_chars:
            break
        parts.append(block)
        used += len(block)
    for note in prior or []:
        if used + len(note) > budget_chars:
            break
        parts.append(note)
        used += len(note)
    return "\n\n".join(parts)[:budget_chars]
