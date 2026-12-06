"""c2 skill: the cerebellum-cloud Agent Skill that ships inside c2, written where coding agents look for skills.

``install`` writes ``<skills folder>/cerebellum-cloud/SKILL.md`` for each agent found on this machine (or named
with --agent), in the home folder or, with --project, in the current project. Agents that read the same folder
share one copy. It never writes through a symlink, writes atomically, and replaces only a file that is an older
version of this skill (told by ``metadata.c2-version``); any other file is left as it is and reported.

Only agents whose skill folders are documented are supported. Sources (checked December 2026):
- Claude Code: ~/.claude/skills, .claude/skills (https://code.claude.com/docs/en/skills)
- Codex: ~/.agents/skills, .agents/skills (https://developers.openai.com/codex/skills)
- Cursor: ~/.agents/skills, .agents/skills (https://cursor.com/docs/skills)
- Gemini CLI: ~/.agents/skills, .agents/skills, the documented alias of .gemini/skills (https://geminicli.com/docs/cli/skills/)
- OpenCode: ~/.agents/skills, .agents/skills (https://opencode.ai/docs/skills/)
- GitHub Copilot: ~/.agents/skills, .agents/skills
  (https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills)
- Amp: ~/.agents/skills, .agents/skills (https://ampcode.com/docs/customize/skills)
- Cline: ~/.cline/skills, .cline/skills (https://docs.cline.bot/features/skills)
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from importlib import resources
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from c2 import __version__
from c2.agent import detect_agent
from c2.output import FAILED, Result

NAME = "cerebellum-cloud"
MAX_READ = 1 << 20  # an existing SKILL.md bigger than this isn't ours


@dataclass(frozen=True)
class Agent:
    id: str
    title: str
    folder: str  # the skills folder, relative to the home folder (user) or the project root (--project)
    marks: Tuple[str, ...]  # folders in the home folder that show the agent is installed
    commands: Tuple[str, ...]  # or its command on the PATH


AGENTS: Tuple[Agent, ...] = (
    Agent("claude-code", "Claude Code", ".claude/skills", (".claude",), ("claude",)),
    Agent("codex", "Codex", ".agents/skills", (".codex",), ("codex",)),
    Agent("cursor", "Cursor", ".agents/skills", (".cursor",), ("cursor", "cursor-agent")),
    Agent("gemini-cli", "Gemini CLI", ".agents/skills", (".gemini",), ("gemini",)),
    Agent("opencode", "OpenCode", ".agents/skills", (".config/opencode",), ("opencode",)),
    Agent("github-copilot", "GitHub Copilot", ".agents/skills", (".copilot",), ("copilot",)),
    Agent("amp", "Amp", ".agents/skills", (".config/amp",), ("amp",)),
    Agent("cline", "Cline", ".cline/skills", (".cline",), ("cline",)),
)
ALIASES = {"claude": "claude-code", "gemini": "gemini-cli", "copilot": "github-copilot", "copilot-cli": "github-copilot"}
# Agents c2 recognizes (c2.agent) whose skill folder no documentation c2 checked confirms.
NOT_SUPPORTED: Dict[str, str] = {"aider": "Aider", "augment": "Augment", "replit": "Replit"}


class NoAgent(Exception):
    """No supported agent was found and none was named."""


class UnknownAgent(Exception):
    pass


def text() -> str:
    return resources.files("c2").joinpath("skill", "SKILL.md").read_text(encoding="utf-8")


def ids() -> List[str]:
    return [a.id for a in AGENTS]


def resolve(names: Sequence[str]) -> List[Agent]:
    """The agents named with --agent, in table order. Raises UnknownAgent for a name c2 doesn't support."""
    wanted = set()
    for raw in names:
        for n in raw.split(","):
            n = n.strip().lower()
            if not n:
                continue
            n = ALIASES.get(n, n)
            if n in NOT_SUPPORTED:
                raise UnknownAgent(f"{NOT_SUPPORTED[n]} isn't supported: c2 found no documented skill folder for it. "
                                   f"Supported: {', '.join(ids())}.")
            if n not in ids():
                raise UnknownAgent(f"Unknown agent {n[:40]!r}. Supported: {', '.join(ids())}.")
            wanted.add(n)
    return [a for a in AGENTS if a.id in wanted]


def home() -> str:
    return os.path.expanduser("~")  # HOME, or USERPROFILE on Windows


def _config_home(env: Mapping[str, str], h: str) -> str:
    x = env.get("XDG_CONFIG_HOME", "")
    return x if os.path.isabs(x) else os.path.join(h, ".config")


def found(env: Mapping[str, str], h: str) -> List[Agent]:
    """The supported agents on this machine: the one running c2, any with its folder in the home folder, and any
    with its command on the PATH."""
    running = detect_agent(env)
    running = ALIASES.get(running or "", running)
    out = []
    for a in AGENTS:
        marks = [os.path.join(_config_home(env, h), m[len(".config/"):]) if m.startswith(".config/") else os.path.join(h, m)
                 for m in a.marks]
        if a.id == "codex" and env.get("CODEX_HOME"):
            marks.append(env["CODEX_HOME"])
        if a.id == running or any(os.path.isdir(m) for m in marks) or any(_on_path(c, env) for c in a.commands):
            out.append(a)
    return out


def _on_path(command: str, env: Mapping[str, str]) -> bool:
    """Whether ``command`` is in a folder of PATH (never the current folder, which which() may search)."""
    return any(os.path.isabs(d) and shutil.which(command, path=d) for d in env.get("PATH", "").split(os.pathsep))


def project_root(cwd: str) -> str:
    """The top of the git repository that holds ``cwd`` (agents read project skills from there), else ``cwd``."""
    d = os.path.abspath(cwd)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return os.path.abspath(cwd)
        d = parent


def _version(s: str) -> Optional[Tuple[int, ...]]:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", s)
    return tuple(int(x) for x in m.groups()) if m else None


def installed_version(content: str) -> Optional[str]:
    """The c2 version that wrote this SKILL.md, or None when c2 didn't write it (another skill, or no marker)."""
    m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n", content, re.S)
    if not m:
        return None
    front = m.group(1)
    if not re.search(rf"(?m)^name: {re.escape(NAME)}\r?$", front):
        return None
    v = re.search(r'(?m)^metadata:\r?\n(?:  .*\r?\n)*?  c2-version: "([^"]+)"\r?$', front + "\n")
    return v.group(1) if v else None


def _lstat(path: str) -> Optional[os.stat_result]:
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _read(path: str) -> str:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        data = f.read(MAX_READ + 1)
    return data.decode("utf-8", errors="replace") if len(data) <= MAX_READ else ""


def write_one(base: str, content: str) -> Tuple[str, str]:
    """Install SKILL.md under ``base`` (a skills folder). Returns (result, reason): created, updated, unchanged,
    kept (a file c2 leaves alone), skipped (a symlink or not a regular file) or failed."""
    folder = os.path.join(base, NAME)
    path = os.path.join(folder, "SKILL.md")
    try:
        for p, kind in ((folder, "folder"), (path, "file")):
            st = _lstat(p)
            if st is None:
                continue
            if stat.S_ISLNK(st.st_mode):
                return "skipped", "a symlink: c2 doesn't write through symlinks (another installer may manage it)"
            if kind == "folder" and not stat.S_ISDIR(st.st_mode):
                return "skipped", "not a folder"
            if kind == "file" and not stat.S_ISREG(st.st_mode):
                return "skipped", "not a regular file"
        result = "created"
        if _lstat(path) is not None:
            old = _read(path)
            if old.replace("\r\n", "\n") == content:
                return "unchanged", ""
            theirs = installed_version(old)
            if theirs is None:
                return "kept", "c2 didn't write this file, so it leaves it as it is"
            mine, other = _version(__version__), _version(theirs)
            if other is None or mine is None or other > mine:
                return "kept", f"written by a newer c2 ({theirs[:20]})"
            if other == mine:
                return "kept", "changed by hand, so c2 leaves it (delete it to reinstall)"
            result = "updated"
        os.makedirs(folder, exist_ok=True)
        st = os.lstat(folder)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return "skipped", "a symlink: c2 doesn't write through symlinks (another installer may manage it)"
        _write_atomic(folder, path, content)
        return result, ""
    except OSError as e:
        return "failed", e.strerror or type(e).__name__


def _write_atomic(folder: str, path: str, content: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".SKILL.md.", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        if sys.platform != "win32":
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)  # replaces a name: never follows a symlink put there since the check
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _shown(path: str, h: str, root: Optional[str]) -> str:
    if root is not None:
        return os.path.relpath(path, root).replace(os.sep, "/")
    if path == h or path.startswith(h.rstrip(os.sep) + os.sep):
        return "~/" + os.path.relpath(path, h).replace(os.sep, "/")
    return path


def install(env: Mapping[str, str], cwd: str, project: bool, names: Sequence[str]) -> Result:
    h = home()
    chosen = resolve(names) if names else found(env, h)
    if not chosen:
        raise NoAgent("No coding agent found on this machine (c2 looks for each one's folder in your home folder "
                      f"and its command on the PATH). Name one with --agent: {', '.join(ids())}.")
    root = project_root(cwd) if project else None
    base_dir = root if root is not None else h
    groups: Dict[str, List[Agent]] = {}
    for a in chosen:
        groups.setdefault(os.path.join(base_dir, *a.folder.split("/")), []).append(a)
    content = text()
    r = Result(status="done", next=["guide"])
    r.add("skill", f"{NAME} {__version__}")
    if root is not None:
        r.add("project", root, 400)
    targets = []
    failed = []
    for base, agents in groups.items():
        result, reason = write_one(base, content)
        path = os.path.join(base, NAME, "SKILL.md")
        shown = _shown(path, h, root)
        value = f"{shown} ({', '.join(a.title for a in agents)})" + (f": {reason}" if reason else "")
        r.add(result, value, 400)
        target = {"path": path, "agents": [a.id for a in agents], "result": result}
        if reason:
            target["reason"] = reason
        targets.append(target)
        if result == "failed":
            failed.append(f"{shown}: {reason}")
    missing = [a for a in AGENTS if a not in chosen] if not names else []
    if missing:
        r.add("not_found", ", ".join(a.title for a in missing) + " (add one with --agent)", 400)
    r.add("not_supported", ", ".join(NOT_SUPPORTED.values()) + " (no documented skill folder)")
    r.data = {"skill": NAME, "version": __version__, "scope": "project" if root is not None else "user", "targets": targets,
              "not_found": [a.id for a in missing], "not_supported": list(NOT_SUPPORTED)}
    if root is not None:
        r.data["project"] = root
    if failed:
        r.status, r.exit = "error", FAILED
        r.error = {"code": "file_error", "message": "Couldn't write " + "; ".join(failed)}
        r.add("error", "file_error").add("message", r.error["message"], 400)
        r.next = ["skill", "install"] + (["--project"] if project else []) + [x for n in names for x in ("--agent", n)]
    return r
