"""A lock file, so two c2 runs at once don't both do a step that must happen once (make a key, start a sign-in).

``os.open(O_CREAT | O_EXCL)`` works the same on POSIX and Windows. A lock older than ``stale_s`` is taken to be
left behind by a run that died, and is broken.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from typing import Iterator


class Busy(Exception):
    """Another run held the lock for longer than this one could wait."""


@contextmanager
def held(path: str, wait_s: float = 20.0, stale_s: float = 60.0) -> Iterator[None]:
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            try:
                age = time.time() - os.lstat(path).st_mtime
            except FileNotFoundError:
                continue
            if age > stale_s:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise Busy(path) from None
            time.sleep(0.1)
    try:
        os.write(fd, f"{os.getpid()}\n".encode())
        os.close(fd)
        yield
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
