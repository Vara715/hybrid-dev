"""Safe subprocess helpers: argument arrays only, timeouts, bounded output, cancellation-safe.

Children run in worker threads (subprocess.Popen) instead of asyncio's subprocess transport. Reasons: cancelling
asyncio.create_subprocess_exec halfway can wedge the event loop on CPython 3.12, and thread-based children behave the same
on Linux, macOS and Windows (no Proactor-loop requirement). On cancellation the child is killed."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import AsyncIterator


class _Handle:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.cancelled = False
        self.lock = threading.Lock()

    def attach(self, p: subprocess.Popen) -> None:
        with self.lock:
            self.proc = p
            if self.cancelled:
                self._terminate(p)

    @staticmethod
    def _terminate(p: subprocess.Popen) -> None:
        try:
            if os.name == "posix":
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except ProcessLookupError:
            pass

    def kill(self) -> None:
        with self.lock:
            self.cancelled = True
            if self.proc and self.proc.poll() is None:
                try:
                    self._terminate(self.proc)
                except OSError:
                    pass


async def run_capture(argv: list[str], cwd: Path | None = None, timeout: float = 30.0, max_bytes: int = 200_000) -> tuple[int, str, str]:
    """Run argv (never a shell string). Returns (returncode, stdout, stderr). rc=-1 on timeout, 127 if not found."""
    h = _Handle()

    def work() -> tuple[int, str, str]:
        try:
            env = dict(os.environ, PWD=str(cwd)) if cwd and os.name == "posix" else None
            p = subprocess.Popen(argv, cwd=str(cwd) if cwd else None, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=os.name == "posix")
        except (FileNotFoundError, PermissionError, NotADirectoryError) as e:
            return 127, "", str(e)
        h.attach(p)

        def drain(pipe, buf: bytearray) -> None:
            with pipe:
                while chunk := pipe.read(65536):
                    room = max_bytes - len(buf)
                    if room > 0:
                        buf.extend(chunk[:room])

        out, err = bytearray(), bytearray()
        readers = [threading.Thread(target=drain, args=(pipe, buf), daemon=True)
                   for pipe, buf in ((p.stdout, out), (p.stderr, err))]
        deadline = time.monotonic() + timeout
        for reader in readers:
            reader.start()
        try:
            p.wait(timeout=timeout)
            for reader in readers:
                reader.join(max(0, deadline - time.monotonic()))
            if any(reader.is_alive() for reader in readers):
                raise subprocess.TimeoutExpired(argv[0], timeout)
        except subprocess.TimeoutExpired:
            h._terminate(p)
            p.wait()
            return -1, "", f"timed out after {timeout}s"
        return p.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")

    fut = asyncio.get_running_loop().run_in_executor(None, work)
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        h.kill()
        raise


async def stream_lines(argv: list[str], cwd: Path | None = None, *, input_text: str | None = None) -> AsyncIterator[tuple[str, str]]:
    """Yield ("out", line) for each stdout line, then ("exit", "<rc>") and ("err", stderr_text) at the end.
    Cancelling/closing the iterator kills the child."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    h = _Handle()
    err_buf: list[str] = []
    slots = threading.BoundedSemaphore(64)
    closed = threading.Event()

    def put(item: tuple[str, str]) -> None:
        while not closed.is_set():
            if slots.acquire(timeout=0.1):
                if not closed.is_set():
                    loop.call_soon_threadsafe(q.put_nowait, item)
                return

    def work() -> None:
        # A private temporary input file avoids a pipe deadlock on large prompts.
        source = tempfile.TemporaryFile() if input_text is not None else None
        try:
            if source is not None:
                source.write(input_text.encode("utf-8"))
                source.seek(0)
            env = dict(os.environ, PWD=str(cwd)) if cwd and os.name == "posix" else None
            p = subprocess.Popen(argv, cwd=str(cwd) if cwd else None, env=env, stdin=source or subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=os.name == "posix")
        except (FileNotFoundError, PermissionError, NotADirectoryError) as e:
            put(("err", str(e)))
            put(("exit", "127"))
            return
        finally:
            if source is not None:
                source.close()
        h.attach(p)

        def read_err() -> None:
            assert p.stderr
            tail = bytearray()
            while chunk := p.stderr.read(8192):
                tail.extend(chunk)
                del tail[:-20000]
            err_buf.append(tail.decode(errors="replace"))
        t = threading.Thread(target=read_err, daemon=True)
        t.start()
        assert p.stdout
        for raw in iter(lambda: p.stdout.readline(65536), b""):
            put(("out", raw.decode(errors="replace").rstrip("\r\n")))
        rc = p.wait()
        t.join(5)
        put(("err", "".join(err_buf)[-20000:]))
        put(("exit", str(rc)))

    loop.run_in_executor(None, work)
    try:
        while True:
            kind, val = await q.get()
            slots.release()
            yield kind, val
            if kind == "exit":
                return
    finally:
        closed.set()
        h.kill()
