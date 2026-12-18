from hybriddev.verification import isolation
from hybriddev.verification.runner import run_verification


async def test_required_backend_unavailable_never_executes_host_command(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation.shutil, "which", lambda *args, **kwargs: None)
    marker = tmp_path / "unexpected"
    checks = await run_verification([["touch", str(marker)]], tmp_path, 5, "bubblewrap")
    assert checks[0].status == "unavailable"
    assert not marker.exists()


async def test_required_backend_passes_only_runtime_and_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation.sys, "platform", "linux")
    monkeypatch.setattr(isolation.shutil, "which", lambda *args, **kwargs: "/usr/bin/bwrap")
    seen = []

    async def capture(argv, cwd, timeout):
        seen.append(argv)
        return 1, "", "namespace unavailable"

    monkeypatch.setattr("hybriddev.verification.runner.run_capture", capture)
    checks = await run_verification([["tool", "two words"], ["plugin:example"]], tmp_path, 5, "bubblewrap")
    assert [r.status for r in checks] == ["failed", "unavailable"]
    assert len(seen) == 1
    argv = seen[0]
    assert argv[:1] == ["/usr/bin/bwrap"] and "--clearenv" in argv and "--unshare-all" in argv
    assert argv[argv.index("--bind"):] == ["--bind", str(tmp_path.resolve()), "/workspace", "--chdir", "/workspace",
                                         "--", "tool", "two words"]


async def test_real_bubblewrap_verifier_when_namespaces_are_available(tmp_path):
    import pytest

    results = await run_verification([["/usr/bin/touch", "verified"]], tmp_path, 5, "bubblewrap")
    result = results[0]
    if result.status == "unavailable" or ("bwrap:" in result.output and
                                          any(text in result.output.lower() for text in
                                              ("operation not permitted", "permission denied", "no permissions", "user namespaces"))):
        assert not (tmp_path / "verified").exists()
        pytest.skip(result.output.strip())
    assert result.status == "passed", result.output
    assert (tmp_path / "verified").is_file()
