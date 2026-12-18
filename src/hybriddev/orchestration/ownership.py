"""One active local scheduler per database. Process exit releases the OS lock."""
from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
from typing import BinaryIO


class SchedulerLock:
    def __init__(self, database: Path, suffix: str = "scheduler"):
        self.path = database.resolve().with_suffix(database.suffix + f".{suffix}.lock")
        self.file: BinaryIO | None = None

    def acquire(self) -> bool:
        if self.file is not None:
            return True
        stream = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            stream.close()
            if error.errno in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                return False
            raise
        self.file = stream
        return True

    def release(self) -> None:
        if self.file is not None:
            self.file.close()
            self.file = None


def provider_slot(database: Path, provider: str, limit: int) -> SchedulerLock | None:
    key = hashlib.sha256(provider.encode()).hexdigest()[:24]
    for slot in range(limit):
        lock = SchedulerLock(database, f"provider-{key}-{slot}")
        if lock.acquire():
            return lock
    return None
