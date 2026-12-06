"""The files that hold secrets: ``credentials.json`` (saved keys) and ``pending.json`` (sign-ins in progress).

Both map an API URL to its entry, so a key is only ever read back for the API it came from. The directory is
0700 and the files 0600 (on Windows the per-user profile folder protects them). Writes are atomic (a temp file
in the same directory, then ``os.replace``). A file that is a symlink is never read or written through, and a
file that isn't valid JSON counts as empty.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from typing import Any, Callable, Dict, Optional

CREDENTIALS = "credentials.json"
PENDING = "pending.json"


class UnsafeFile(Exception):
    """A secrets file c2 refuses to use (a symlink, or not a regular file)."""


class UnsafeDir(Exception):
    """A config folder c2 refuses to keep keys in: another user's, or open to others and impossible to tighten."""


def _posix() -> bool:
    return sys.platform != "win32"


def ensure_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    check_dir(path)


def check_dir(path: str) -> None:
    """On POSIX: the folder must be this user's, and private (tightened to 0700 when it isn't). Raises UnsafeDir.

    Nothing is skipped quietly: a folder another user owns could be swapped or read by them, so c2 refuses it.
    """
    if not _posix():
        return
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        raise UnsafeDir(f"{path} isn't a folder.")
    if st.st_uid != os.getuid():
        raise UnsafeDir(f"{path} belongs to another user, so c2 won't keep keys there. Set C2_CONFIG_DIR to a folder of your own.")
    if stat.S_IMODE(st.st_mode) & 0o077:
        try:
            os.chmod(path, 0o700)
        except OSError as e:
            raise UnsafeDir(f"{path} is open to other users and couldn't be made private ({e.strerror or e}). "
                            "Fix its permissions (chmod 700) or set C2_CONFIG_DIR.") from None


def _check(path: str) -> bool:
    """True when ``path`` exists as a regular file. Raises UnsafeFile for a symlink or anything else."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        raise UnsafeFile(f"{path} is a symlink; c2 doesn't follow symlinks for files that hold keys.")
    if not stat.S_ISREG(st.st_mode):
        raise UnsafeFile(f"{path} isn't a regular file.")
    return True


class Store:
    """One JSON file of ``{"version": 1, "entries": {api_url: {...}}}``."""

    def __init__(self, directory: str, name: str, warn: Callable[[str], None]):
        self.dir = directory
        self.path = os.path.join(directory, name)
        self.warn = warn

    def _load(self) -> Dict[str, Any]:
        check_dir(self.dir)
        if not _check(self.path):
            return {}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.path, flags)
        try:
            if _posix():
                st = os.fstat(fd)
                if stat.S_IMODE(st.st_mode) & 0o077 and st.st_uid == os.getuid():
                    os.fchmod(fd, 0o600)
            with os.fdopen(fd, "r", encoding="utf-8") as f:
                fd = -1
                raw = f.read()
        finally:
            if fd >= 0:
                os.close(fd)
        try:
            data = json.loads(raw)
            entries = data.get("entries") if isinstance(data, dict) else None
            if not isinstance(entries, dict):
                raise ValueError
            return {k: v for k, v in entries.items() if isinstance(k, str) and isinstance(v, dict)}
        except ValueError:
            self.warn(f"{self.path} isn't valid; treating it as empty.")
            return {}

    def get(self, api: str) -> Optional[Dict[str, Any]]:
        try:
            return self._load().get(api)
        except UnsafeFile as e:
            self.warn(str(e) + " Treating it as empty.")
            return None
        except OSError as e:
            self.warn(f"Couldn't read {self.path} ({e.strerror or e}).")
            return None

    def put(self, api: str, entry: Optional[Dict[str, Any]]) -> None:
        """Sets (or with None removes) the entry for ``api``. Raises UnsafeFile or OSError."""
        ensure_dir(self.dir)
        try:
            entries = self._load()
        except UnsafeFile:
            raise
        if entry is None:
            if api not in entries:
                return
            entries.pop(api)
        else:
            entries[api] = entry
        if not entries:
            if _check(self.path):
                os.remove(self.path)
            return
        _check(self.path)
        body = json.dumps({"version": 1, "entries": entries}, indent=2, sort_keys=True) + "\n"
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=self.dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                if _posix():
                    os.fchmod(f.fileno(), 0o600)
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
