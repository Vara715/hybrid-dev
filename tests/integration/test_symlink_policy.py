import pytest

from hybriddev.config.settings import ConfigError, load_config
from hybriddev.ingest.documents import IngestError, ingest
from hybriddev.verification.discovery import discover_checks
from hybriddev.workflows.engine import WorkflowError, list_workflows, load_workflow


def _symlink_or_skip(link, target):
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")


def test_project_config_rejects_symlink_escape_and_internal_link(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "outside.yaml"
    outside.write_text("optimization:\n  profile: speed-first\n", encoding="utf-8")
    cfg_dir = project / ".hybriddev"
    cfg_dir.mkdir()
    _symlink_or_skip(cfg_dir / "config.yaml", outside)
    with pytest.raises(ConfigError, match="symbolic link|outside"):
        load_config(project)

    (cfg_dir / "config.yaml").unlink()
    inner = project / "local.yaml"
    inner.write_text("optimization:\n  profile: speed-first\n", encoding="utf-8")
    _symlink_or_skip(cfg_dir / "config.yaml", inner)
    with pytest.raises(ConfigError, match="symbolic link"):
        load_config(project)

    (cfg_dir / "config.yaml").unlink()
    cfg_dir.rmdir()
    outside_dir = tmp_path / "ext_cfg"
    outside_dir.mkdir()
    (outside_dir / "config.yaml").write_text("version: 1\n", encoding="utf-8")
    _symlink_or_skip(cfg_dir, outside_dir)
    with pytest.raises(ConfigError, match="symbolic link|outside"):
        load_config(project)


def test_project_workflows_reject_symlink_escape_and_internal_link(tmp_path):
    project = tmp_path / "proj"
    wf_dir = project / ".hybriddev" / "workflows"
    wf_dir.mkdir(parents=True)
    wf_text = "name: linked\nstages:\n  - {id: a, title: t, description: d}\n"
    outside = tmp_path / "outside.yaml"
    outside.write_text(wf_text, encoding="utf-8")
    _symlink_or_skip(wf_dir / "linked.yaml", outside)
    assert "error" in list_workflows(project)["linked"]
    with pytest.raises(WorkflowError):
        load_workflow("linked", project)

    (wf_dir / "linked.yaml").unlink()
    inner = project / "other.yaml"
    inner.write_text(wf_text, encoding="utf-8")
    _symlink_or_skip(wf_dir / "linked.yaml", inner)
    assert "error" in list_workflows(project)["linked"]
    with pytest.raises(WorkflowError):
        load_workflow("linked", project)


def test_ingest_rejects_symlink_inside_and_outside_root(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    inner = project / "ok.txt"
    inner.write_text("inside", encoding="utf-8")
    _symlink_or_skip(project / "ext_link.txt", outside)
    _symlink_or_skip(project / "int_link.txt", inner)
    with pytest.raises(IngestError, match="outside"):
        ingest(project / "ext_link.txt", root=project)
    with pytest.raises(IngestError, match="symbolic link"):
        ingest(project / "int_link.txt", root=project)


def test_discover_checks_ignores_symlinked_markers(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    outside = tmp_path / "Cargo.toml"
    outside.write_text("[package]\nname='x'\n", encoding="utf-8")
    _symlink_or_skip(project / "Cargo.toml", outside)
    _symlink_or_skip(project / "pytest.ini", outside)
    _symlink_or_skip(project / "ruff.toml", outside)
    _symlink_or_skip(project / "mypy.ini", outside)
    assert discover_checks(project) == []
