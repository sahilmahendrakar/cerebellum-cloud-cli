"""Writing keys into an app's dotenv file without showing them, and asking git whether that file is safe.

The file is edited in place: the lines for the variables c2 sets are replaced (every copy, keeping an
``export`` prefix), missing ones are appended, and every other line stays byte for byte, line endings included.
A new file is created 0600. Writes are atomic, a symlink is refused, and so is a file git tracks.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

# What c2 will write as a value: no space, quote, '#', '$', backslash or control character, so a value can't
# end its line, start another variable, or be expanded by a dotenv loader.
VALUE_RE = re.compile(r"^[A-Za-z0-9._~:/?&=%+@,-]{1,2048}$")
LINE_RE = re.compile(r"^(?P<lead>[ \t]*)(?P<export>export[ \t]+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=(?P<value>.*)$")


class DotenvError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _value(raw: str) -> str:
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return re.split(r"[ \t]+#", v, maxsplit=1)[0].strip()


@dataclass
class Dotenv:
    path: str
    exists: bool
    text: str
    newline: str
    mode: Optional[int]

    def get(self, name: str) -> Optional[str]:
        """The last non-empty value of ``name`` (None when absent or empty everywhere)."""
        found = None
        for line in self.text.splitlines():
            m = LINE_RE.match(line)
            if m and m.group("name") == name and _value(m.group("value")):
                found = _value(m.group("value"))
        return found

    def render(self, values: Dict[str, str]) -> str:
        for k, v in values.items():
            if not VALUE_RE.match(v):
                raise DotenvError("bad_response", f"The value for {k} holds characters c2 won't write into a dotenv file.")
        lines = self.text.splitlines(keepends=True)
        done = set()
        out: List[str] = []
        for line in lines:
            body = line.rstrip("\r\n")
            ending = line[len(body):]
            m = LINE_RE.match(body)
            if m and m.group("name") in values:
                name = m.group("name")
                out.append(f"{m.group('lead')}{m.group('export') or ''}{name}={values[name]}{ending}")
                done.add(name)
            else:
                out.append(line)
        missing = [k for k in values if k not in done]
        if missing:
            if out and not out[-1].endswith(("\n", "\r")):
                out[-1] += self.newline
            out.extend(f"{k}={values[k]}{self.newline}" for k in missing)
        return "".join(out)


def load(path: str) -> Dotenv:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return Dotenv(path, False, "", "\n", None)
    if stat.S_ISLNK(st.st_mode):
        raise DotenvError("unsafe_file", f"{path} is a symlink. c2 writes keys only into a regular file; give the real path.")
    if not stat.S_ISREG(st.st_mode):
        raise DotenvError("unsafe_file", f"{path} isn't a regular file.")
    with open(path, "rb") as f:
        raw = f.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise DotenvError("unsafe_file", f"{path} isn't UTF-8 text, so c2 won't edit it.") from None
    newline = "\r\n" if "\r\n" in text else "\n"
    return Dotenv(path, True, text, newline, stat.S_IMODE(st.st_mode))


def lock_path(path: str) -> str:
    """The lock file next to ``path``, so two runs don't each make a key for it."""
    directory = os.path.dirname(os.path.abspath(path))
    return os.path.join(directory, f".{os.path.basename(path)}.c2-lock")


def writable(path: str) -> None:
    """Raises DotenvError unless ``path`` can be written as c2 writes it: a regular file or none (load checks that),
    in an existing folder that takes a new file (the temp file that replaces it). Nothing is left behind."""
    load(path)
    directory = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(directory):
        raise DotenvError("file_error", f"The folder for {path} doesn't exist. Create it, or write to another file.")
    try:
        fd, tmp = tempfile.mkstemp(prefix=".c2-check-", dir=directory)
    except OSError as e:
        raise DotenvError("file_error", f"Can't write in the folder of {path} ({e.strerror or e}).") from None
    os.close(fd)
    os.remove(tmp)


def write(env: Dotenv, values: Dict[str, str], tighten: bool) -> bool:
    """Writes the file atomically. Returns True when its mode was tightened to 0600."""
    text = env.render(values)
    directory = os.path.dirname(os.path.abspath(env.path)) or "."
    if env.exists:
        load(env.path)  # it is still a regular file, not a symlink planted since
    fd, tmp = tempfile.mkstemp(prefix=".c2-", dir=directory)
    tightened = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            if sys.platform != "win32":
                mode = 0o600
                if env.exists and env.mode is not None:
                    mode = env.mode
                    if tighten and mode & 0o077:
                        mode, tightened = 0o600, True
                os.fchmod(f.fileno(), mode)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, env.path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return tightened


# ------------------------------------------------------------------------------------------------ git


@dataclass
class GitState:
    repo: bool
    ignored: bool
    tracked: bool
    git: bool = True
    error: Optional[str] = None  # git couldn't answer for a file inside a repository: c2 writes no key there


# A repository's own config must not run code when c2 asks git about a file: no fsmonitor hook (ls-files would run
# it), no hooks, no pager, no optional locks. Aliases can't shadow the built-in commands c2 runs (rev-parse,
# ls-files, check-ignore), and every path comes after "--".
GIT_SAFE = ["-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "core.pager=cat", "--no-optional-locks"]
GIT_TIMEOUT_S = 10
# What git sees of the environment: enough to find itself and the user's own ignore rules, nothing that redirects it
# (GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, GIT_CONFIG_PARAMETERS ...) or prompts.
_GIT_ENV_KEEP = ("PATH", "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "TMPDIR",
                 "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "COMSPEC", "PATHEXT", "WINDIR")


def git_env() -> Dict[str, str]:
    env = {k: os.environ[k] for k in _GIT_ENV_KEEP if k in os.environ}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "PAGER": "cat",
                "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"})
    return env


def inside_repo(directory: str) -> Optional[str]:
    """The nearest folder at or above ``directory`` that holds a ``.git`` entry (a folder or a worktree's file)."""
    d = os.path.abspath(directory)
    while True:
        if os.path.lexists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def git_state(path: str) -> GitState:
    """Asks git whether ``path`` is tracked and ignored.

    "Not a repository" is told apart from git failing: when a ``.git`` entry exists here or in a parent folder and
    git can't answer (not installed, dubious ownership, a corrupt repository, a timeout), ``error`` says why, and
    the caller writes no key: a key must never land in a tracked file because git failed.
    """
    directory = os.path.dirname(os.path.abspath(path))
    name = os.path.basename(path)
    top = inside_repo(directory)
    git = shutil.which("git")
    if not git:
        if top:
            return GitState(repo=True, ignored=False, tracked=False, git=False,
                            error=f"{top} is a git repository, but git isn't installed, so c2 can't check that {name} isn't tracked")
        return GitState(repo=False, ignored=False, tracked=False, git=False)

    def run(*args: str) -> Tuple[int, str]:
        try:
            p = subprocess.run([git, *GIT_SAFE, *args], cwd=directory, env=git_env(), capture_output=True, stdin=subprocess.DEVNULL,
                               timeout=GIT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return -1, "git took too long to answer"
        except (OSError, subprocess.SubprocessError) as e:
            return -1, f"git couldn't run ({e.__class__.__name__})"
        first = (p.stderr.decode("utf-8", "replace").strip().splitlines() or [""])[0]
        return p.returncode, first or p.stdout.decode("utf-8", "replace").strip()

    def failed(why: str) -> GitState:
        cause = why[len("fatal: "):] if why.startswith("fatal: ") else why
        return GitState(repo=True, ignored=False, tracked=False,
                        error=f"git couldn't say whether {name} is tracked ({cause[:160] or 'no answer'})")

    code, out = run("rev-parse", "--is-inside-work-tree")
    if code != 0 or out != "true":
        if top:
            return failed(out)
        return GitState(repo=False, ignored=False, tracked=False)
    code, out = run("ls-files", "--error-unmatch", "--", name)
    if code not in (0, 1):
        return failed(out)
    tracked = code == 0
    code, out = run("check-ignore", "-q", "--", name)
    if code not in (0, 1):
        return failed(out)
    return GitState(repo=True, ignored=code == 0, tracked=tracked)


def gitignore_line(path: str, g: GitState) -> str:
    shown = os.path.relpath(path) if not os.path.isabs(path) else path
    if not g.git:
        return f"unknown (git isn't installed); keep {shown} out of version control"
    if not g.repo:
        return "not in a git repository"
    return f"{shown} is ignored" if g.ignored else f"{shown} is NOT ignored by git; add it to .gitignore before committing"
