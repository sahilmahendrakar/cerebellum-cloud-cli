"""Who is running c2: the coding agent (if any), the User-Agent, and how c2 was started (``c2`` or ``uvx c2``)."""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import sys
from typing import Mapping, Optional

from c2 import __version__

# Environment variables coding agents set for the commands they run, first match wins. Sources:
# - Claude Code: CLAUDECODE=1 (https://docs.anthropic.com/en/docs/claude-code/settings, "Environment variables").
# - The rest follow Vercel's @vercel/detect-agent, which tracks what each agent documents or sets
#   (https://github.com/vercel/vercel/blob/main/packages/detect-agent/src/index.ts): Cursor (CURSOR_AGENT,
#   CURSOR_TRACE_ID), Gemini CLI (GEMINI_CLI), Codex CLI (CODEX_SANDBOX, CODEX_CI, CODEX_THREAD_ID), OpenCode
#   (OPENCODE=1, OPENCODE_CLIENT), GitHub Copilot CLI (COPILOT_MODEL, COPILOT_ALLOW_ALL, COPILOT_GITHUB_TOKEN),
#   Augment (AUGMENT_AGENT), Replit (REPL_ID), and the generic AI_AGENT=<name>.
# - Generic: AGENT=<name> (a convention some agents, such as Amp and Goose, follow), then CI=true.
# Aider, Amp and Cline document no variable of their own; they are recognized through AI_AGENT / AGENT.
_RULES = (
    ("CLAUDECODE", None, "claude-code"),
    ("CLAUDE_CODE", None, "claude-code"),
    ("CURSOR_AGENT", None, "cursor"),
    ("CURSOR_TRACE_ID", None, "cursor"),
    ("GEMINI_CLI", None, "gemini-cli"),
    ("CODEX_SANDBOX", None, "codex"),
    ("CODEX_CI", None, "codex"),
    ("CODEX_THREAD_ID", None, "codex"),
    ("OPENCODE", "1", "opencode"),
    ("OPENCODE_CLIENT", None, "opencode"),
    ("COPILOT_MODEL", None, "copilot-cli"),
    ("COPILOT_ALLOW_ALL", None, "copilot-cli"),
    ("COPILOT_GITHUB_TOKEN", None, "copilot-cli"),
    ("AUGMENT_AGENT", None, "augment"),
    ("REPL_ID", None, "replit"),
)

_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _name(raw: str) -> Optional[str]:
    n = _NAME_RE.sub("-", raw.strip().lower()).strip("-.")[:40]
    return n or None


def detect_agent(env: Mapping[str, str]) -> Optional[str]:
    """The agent's short name, ``ci`` in CI, or None for a person at a terminal."""
    for var, value, name in _RULES:
        v = env.get(var, "")
        if v and v not in ("0", "false") and (value is None or v == value):
            return name
    for var in ("AI_AGENT", "AGENT"):
        v = env.get(var, "")
        if v and v not in ("0", "false"):
            return _name(v) or "agent"
    if env.get("CI", "").lower() in ("1", "true", "yes"):
        return "ci"
    return None


def os_name() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform.rstrip("0123456789") or "unknown")


def user_agent(agent: Optional[str]) -> str:
    """``c2-cli/0.1.0 (python 3.13; linux; agent: claude-code)``. The server reads the name after ``agent:``."""
    py = f"{sys.version_info[0]}.{sys.version_info[1]}"
    tail = f"; agent: {agent}" if agent else ""
    return f"c2-cli/{__version__} (python {py}; {os_name()}{tail})"


def device_name() -> Optional[str]:
    """This machine's name for the approve page: printable, at most 64 characters (the server cleans it again)."""
    try:
        raw = socket.gethostname()
    except OSError:
        return None
    n = re.sub(r"[^A-Za-z0-9._ -]+", "", raw).strip()[:64]
    return n or None


def _in_uv_cache(path: str) -> bool:
    p = os.path.normcase(os.path.realpath(path))
    if os.environ.get("UV_CACHE_DIR"):
        root = os.path.normcase(os.path.realpath(os.environ["UV_CACHE_DIR"]))
        if p.startswith(root + os.sep):
            return True
    parts = p.replace("\\", "/").split("/")
    # uvx runs tools from uv's cache: .../uv/archive-v0/<hash>/... (or builds-v0 for --from a local path)
    return "uv" in parts and any(x.startswith(("archive-v", "builds-v")) for x in parts)


def launcher(env: Mapping[str, str]) -> str:
    """How next: lines start: ``uvx c2`` when this process runs from uvx's cache and no ``c2`` is installed."""
    if not _in_uv_cache(sys.prefix):
        return "c2"
    here = os.path.normcase(os.path.realpath(sys.prefix))
    for d in env.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        found = shutil.which("c2", path=d)
        if found and not os.path.normcase(os.path.realpath(found)).startswith(here) and not _in_uv_cache(found):
            return "c2"
    return "uvx c2"
