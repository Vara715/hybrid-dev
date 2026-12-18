"""Construct a Linux verifier process with a private mount and network namespace."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def isolated_command(argv: list[str], workspace: Path) -> list[str]:
    if sys.platform != "linux":
        raise ValueError("required Bubblewrap verification is supported on Linux only")
    executable = shutil.which("bwrap", path=os.defpath)
    if not executable:
        raise ValueError("required Bubblewrap executable is unavailable")
    if argv[0].startswith("plugin:"):
        raise ValueError("in-process plugin verifiers cannot run under required Bubblewrap isolation")
    root = workspace.resolve(strict=True)
    if root == Path("/"):
        raise ValueError("cannot authorize the host root as a verifier workspace")
    command = [executable, "--die-with-parent", "--new-session", "--unshare-all", "--cap-drop", "ALL",
               "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp",
               "--ro-bind", "/usr", "/usr"]
    for name in ("/bin", "/lib", "/lib64", "/sbin"):
        path = Path(name)
        if path.is_symlink():
            command.extend(["--symlink", os.readlink(path), name])
        elif path.is_dir():
            command.extend(["--ro-bind", name, name])
    return [*command, "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--bind", str(root), "/workspace", "--chdir", "/workspace", "--", *argv]
