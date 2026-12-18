import subprocess

from hybriddev.context.indexer import build_context
from hybriddev.memory.entries import save


async def test_selected_memory_is_scoped_redacted_and_revision_aware(store, project, tmp_path):
    pid = store.add_project(project)
    other = store.add_project(tmp_path)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=project, text=True).strip()
    spec = {"title": "work", "description": "do task"}
    shared = await save(store, "convention", "use a factory", "project", pid, "test", True)
    await save(store, "local", "private scratchpad", "project", pid, "test", False)
    await save(store, "language", "Python", "global", None, "test", True)
    first = build_context(store, pid, spec, revision=head)
    assert "use a factory" in first and "language: Python" in first and "scratchpad" not in first
    assert "use a factory" not in build_context(store, other, spec, revision=head)
    assert "use a factory" not in build_context(store, pid, spec, revision="changed")
    await save(store, "convention", "password=example-secret", "project", pid, "test", True, shared)
    assert "[REDACTED]" in build_context(store, pid, spec, revision=head)
