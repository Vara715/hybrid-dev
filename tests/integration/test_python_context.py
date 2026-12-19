from hybriddev.context.indexer import build_context, index_project


async def test_imports_symbols_dedup_and_incremental_context(store, project):
    package = project / "src" / "feature"
    package.mkdir(parents=True)
    entry = package / "entry.py"
    helper = package / "impl.py"
    entry.write_text("from .impl import Thing\n")
    helper.write_text("class Thing:\n    def run(self): pass\n")
    (package / "copy.py").write_text(entry.read_text())
    pid = store.add_project(project)
    await index_project(store, pid, project)
    spec = {"files": ["src/feature/entry.py", "src/feature/copy.py"], "title": "go", "description": "go"}
    ctx = build_context(store, pid, spec)
    assert ctx.count("from .impl import Thing") == 1
    assert "Symbols: Thing, Thing.run" in ctx
    helper.write_text("class Replacement: pass\n")
    await index_project(store, pid, project)
    ctx = build_context(store, pid, spec)
    assert "Symbols: Replacement" in ctx and "Thing.run" not in ctx
    helper.unlink()
    await index_project(store, pid, project)
    assert "Replacement" not in build_context(store, pid, spec)
    assert not store.one("SELECT path FROM python_files WHERE project_id=? AND path=?", (pid, "src/feature/impl.py"))


async def test_truncated_inventory_does_not_prune_cached_files(store, project, monkeypatch):
    import pytest

    pid = store.add_project(project)
    await index_project(store, pid, project)
    async def truncated(*args, **kwargs):
        return 0, "partial-name", ""
    monkeypatch.setattr("hybriddev.context.indexer.run_capture", truncated)
    with pytest.raises(ValueError, match="capture limit"):
        await index_project(store, pid, project)
    assert store.one("SELECT path FROM indexed_files WHERE project_id=? AND path='app.py'", (pid,))
