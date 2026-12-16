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

from c2 import lock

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
    return re.split(r"(?:^|[ \t]+)#", v, maxsplit=1)[0].strip()  # "KEY= # paste here" is empty, not a value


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


def _git_run(git: str, directory: str, *args: str) -> Tuple[int, bytes, str]:
    """Runs git safely in ``directory``: the exit code (-1: it didn't run), stdout as bytes, and the first line of
    stderr (or of stdout when stderr is empty) to say why it failed."""
    try:
        p = subprocess.run([git, *GIT_SAFE, *args], cwd=directory, env=git_env(), capture_output=True, stdin=subprocess.DEVNULL,
                           timeout=GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return -1, b"", "git took too long to answer"
    except (OSError, subprocess.SubprocessError) as e:
        return -1, b"", f"git couldn't run ({e.__class__.__name__})"
    first = (p.stderr.decode("utf-8", "replace").strip().splitlines() or [""])[0]
    return p.returncode, p.stdout, first or p.stdout.decode("utf-8", "replace").strip()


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
        code, _, why = _git_run(git, directory, *args)
        return code, why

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
    return f"{shown} is ignored" if g.ignored else f"{shown} is NOT ignored by git"


# ------------------------------------------------------------------------------------------------ .gitignore
#
# A key must not sit in a file git would commit. When the target is inside a repository and git neither tracks nor
# ignores it, c2 adds one anchored line for exactly that file to the repository root's .gitignore, then asks git
# again; only a file git now ignores gets a key. Anything else fails closed (NotIgnored), and a line c2 added that
# didn't help is taken out again.

GITIGNORE_SPECIAL = frozenset("\\*?[]!# ")


class NotIgnored(Exception):
    """The file can't be kept out of git. ``line`` is the line to add by hand (None when no line can express the
    path or git can't say where it goes), ``gitignore`` the .gitignore it belongs in, ``removed`` whether c2 took
    its own line out again, ``rule`` the rule git says wins."""

    def __init__(self, why: str, line: Optional[str], gitignore: Optional[str], removed: bool = False, rule: str = "",
                 bad_name: bool = False, overruled: bool = False):
        self.why = why
        self.overruled = overruled  # the line was in place and git still didn't ignore the file
        self.bad_name = bad_name  # the file's own name is the problem: another file would do
        self.line = line
        self.gitignore = gitignore
        self.removed = removed
        self.rule = rule
        super().__init__(why)


@dataclass
class Ignored:
    state: GitState
    added: bool = False
    line: Optional[str] = None
    gitignore: Optional[str] = None


def gitignore_pattern(rel: str) -> Optional[str]:
    """The .gitignore line that matches exactly ``rel`` (a '/'-separated path from the repository's root), anchored
    to the root, with every character git gives a meaning escaped. None when the path holds a character a line
    can't carry safely (a newline or another control character, bytes that aren't UTF-8) or isn't a plain path."""
    if not rel or any(ord(c) < 32 or ord(c) == 127 for c in rel):
        return None
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return "/" + "/".join("".join("\\" + c if c in GITIGNORE_SPECIAL else c for c in p) for p in parts)


def git_root(path: str) -> Tuple[str, Optional[str]]:
    """The work tree's root folder and ``path`` relative to it ('/'-separated, as git sees it; None when it can't be
    read as UTF-8). Raises NotIgnored when git can't say."""
    directory = os.path.dirname(os.path.abspath(path))
    git = shutil.which("git")
    if not git:
        raise NotIgnored("git isn't installed", None, None)
    tops: List[bytes] = []
    for arg in ("--show-toplevel", "--show-prefix"):
        code, out, why = _git_run(git, directory, "rev-parse", arg)
        if code != 0:
            raise NotIgnored(f"git couldn't name the repository's root ({why[:160] or 'no answer'})", None, None)
        tops.append(out[:-1] if out.endswith(b"\n") else out)
    try:
        top = tops[0].decode("utf-8")
    except UnicodeDecodeError:
        raise NotIgnored("the repository's folder name isn't UTF-8", None, None) from None
    if not top or "\n" in top or not os.path.isdir(top):
        raise NotIgnored("git named a repository root that isn't a folder", None, None)
    try:
        rel: Optional[str] = tops[1].decode("utf-8") + os.path.basename(path)
    except UnicodeDecodeError:
        rel = None
    return _callers_spelling(directory, top, len([p for p in tops[1].split(b"/") if p])), rel


def _callers_spelling(directory: str, top: str, depth: int) -> str:
    """The root as the caller spells it. git names it its own way: forward slashes and the long name of a short
    (8.3) folder name on Windows, symlinks resolved (/private/var for /var on macOS). Shown or compared with the
    caller's paths, that spelling turns ``.gitignore`` into a path that climbs out of the folder and back in. So: the
    folder ``depth`` levels above ``directory`` (from git's --show-prefix) when it is the same folder as git's root;
    else git's root."""
    native = os.path.normpath(top)
    candidate = directory
    for _ in range(depth):
        candidate = os.path.dirname(candidate)
    try:
        if os.path.samefile(candidate, native):
            return candidate
    except OSError:
        pass
    return native


def _read_gitignore(gi: str) -> Tuple[Optional[bytes], Optional[int]]:
    """The bytes and mode of ``gi`` (None, None when there is none). Raises NotIgnored for anything c2 won't edit:
    a symlink, a folder or another non-regular file, a file without its owner's write permission."""
    try:
        st = os.lstat(gi)
    except FileNotFoundError:
        return None, None
    if stat.S_ISLNK(st.st_mode):
        raise NotIgnored(f"{gi} is a symlink, and c2 doesn't edit a file through a symlink", None, gi)
    if not stat.S_ISREG(st.st_mode):
        raise NotIgnored(f"{gi} isn't a regular file", None, gi)
    mode = stat.S_IMODE(st.st_mode)
    if not mode & stat.S_IWUSR or not os.access(gi, os.W_OK):
        raise NotIgnored(f"{gi} isn't writable", None, gi)
    try:
        fd = os.open(gi, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            st2 = os.fstat(f.fileno())
            if not stat.S_ISREG(st2.st_mode) or (st2.st_dev, st2.st_ino) != (st.st_dev, st.st_ino):
                raise NotIgnored(f"{gi} changed while c2 read it", None, gi)
            return f.read(), mode
    except OSError as e:
        raise NotIgnored(f"c2 couldn't read {gi} ({e.strerror or e})", None, gi) from None


def _replace(gi: str, data: bytes, mode: int) -> None:
    """Writes ``gi`` atomically with ``mode``. The rename replaces a directory entry and never follows a symlink."""
    fd, tmp = tempfile.mkstemp(prefix=".gitignore.c2-", dir=os.path.dirname(gi))
    try:
        with os.fdopen(fd, "wb") as f:
            if sys.platform != "win32":
                os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            st = os.lstat(gi)
        except FileNotFoundError:
            st = None
        if st is not None and not stat.S_ISREG(st.st_mode):
            raise NotIgnored(f"{gi} isn't a regular file", None, gi)
        os.replace(tmp, gi)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _new_file_mode() -> int:
    mask = os.umask(0o022)
    os.umask(mask)
    return 0o666 & ~mask


def add_gitignore_line(gi: str, line: str) -> Tuple[Optional[bytes], Optional[bytes]]:
    """Appends ``line`` to the .gitignore ``gi`` (creating it), keeping what is there byte for byte and its mode.
    Returns (the bytes before, None when there was no file; the bytes written, None when the line was there
    already and nothing was written). Raises NotIgnored when it can't."""
    before, mode = _read_gitignore(gi)
    text = before or b""
    newline = b"\r\n" if b"\r\n" in text else b"\n"
    encoded = line.encode("utf-8")
    if encoded in [ln.rstrip(b"\r") for ln in text.split(b"\n")]:
        return before, None
    after = text + (newline if text and not text.endswith(b"\n") else b"") + encoded + newline
    try:
        _replace(gi, after, mode if mode is not None else _new_file_mode())
    except OSError as e:
        raise NotIgnored(f"c2 couldn't write {gi} ({e.strerror or e})", None, gi) from None
    return before, after


def undo_gitignore_line(gi: str, before: Optional[bytes], written: bytes) -> bool:
    """Takes c2's line out again: puts back the bytes from before (or removes a .gitignore c2 created), but only if
    the file still holds exactly what c2 wrote. True when it did."""
    try:
        now, mode = _read_gitignore(gi)
        if now != written or mode is None:
            return False
        if before is None:
            os.remove(gi)
        else:
            _replace(gi, before, mode)
        return True
    except (OSError, NotIgnored):
        return False


def ensure_ignored(path: str, wait_s: float) -> Ignored:
    """Makes sure git ignores ``path`` before a key goes into it (see above). The caller has refused a tracked file
    and a git that can't answer already. Raises NotIgnored, with nothing left behind, when the file stays visible
    to git; raises lock.Busy when another run holds the .gitignore for longer than ``wait_s``."""
    g = git_state(path)
    if g.error or g.tracked:
        raise NotIgnored(g.error or f"git tracks {os.path.basename(path)}", None, None)
    if not g.repo or g.ignored:
        return Ignored(g)
    top, rel = git_root(path)
    gi = os.path.join(top, ".gitignore")
    line = gitignore_pattern(rel) if rel is not None else None
    if line is None:
        raise NotIgnored("its name holds a character that a .gitignore line can't carry safely", None, gi, bad_name=True)
    held = lock.held(lock_path(gi), wait_s=wait_s)
    try:
        held.__enter__()
    except OSError as e:
        raise NotIgnored(f"c2 couldn't lock {gi} ({e.strerror or e})", line, gi) from None
    try:
        return _add_and_check(path, gi, line)
    finally:
        held.__exit__(None, None, None)


def _add_and_check(path: str, gi: str, line: str) -> Ignored:
    g = git_state(path)  # again, inside the lock: another run may have added a line meanwhile
    if g.error or g.tracked:
        raise NotIgnored(g.error or f"git tracks {os.path.basename(path)}", line, gi)
    if g.ignored:
        return Ignored(g)
    try:
        before, written = add_gitignore_line(gi, line)
    except NotIgnored as e:
        raise NotIgnored(e.why, line, gi) from None
    g = git_state(path)
    if g.repo and g.ignored and not g.error and not g.tracked:
        return Ignored(g, added=written is not None, line=line, gitignore=gi)
    removed = written is not None and undo_gitignore_line(gi, before, written)
    rule = ""
    git = shutil.which("git")
    if git and not g.error:
        code, out, _ = _git_run(git, os.path.dirname(os.path.abspath(path)), "check-ignore", "-v", "-n", "--", os.path.basename(path))
        if code in (0, 1):
            rule = out.decode("utf-8", "replace").split("\t")[0].strip()
            rule = "" if rule.startswith("::") else rule
    why = g.error or "git still doesn't ignore it with that line in place (another rule un-ignores it)"
    raise NotIgnored(why, line, gi, removed=removed, rule=rule, overruled=not g.error)
