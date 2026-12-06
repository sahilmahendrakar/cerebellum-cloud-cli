"""Who is running c2: the coding agent (if any), the User-Agent, and how c2 was started (installed, or with uvx)."""

from __future__ import annotations

import os
import re
import shutil
import socket
import sys
import unicodedata
from typing import Mapping, Optional

from c2 import __dist__, __version__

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
    ("COPILOT_MODEL", None, "copilot"),
    ("COPILOT_ALLOW_ALL", None, "copilot"),
    ("COPILOT_GITHUB_TOKEN", None, "copilot"),
    ("AUGMENT_AGENT", None, "augment"),
    ("REPL_ID", None, "replit"),
)

# The agents the API knows, by the slug it takes in POST /v1/auth/device (``agent``) and reads from the User-Agent: the
# list in the API's OpenAPI document (DeviceSignInRequest.agent). The API shows a known agent under its own display
# name and drops anything else, so c2 sends only these. tests/agent_slugs.txt is the copy a test compares with.
AGENT_SLUGS = ("claude-code", "codex", "cursor", "gemini-cli", "opencode", "copilot", "aider", "amp", "cline", "windsurf",
               "augment", "replit", "goose", "ci")
# Other spellings of the same agents (the API reads them the same way).
_SLUG_ALIASES = {"copilot-cli": "copilot", "github-copilot": "copilot", "gemini": "gemini-cli", "claude": "claude-code",
                 "codex-cli": "codex", "augment-agent": "augment"}

_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _name(raw: str) -> Optional[str]:
    n = _NAME_RE.sub("-", raw.strip().lower()).strip("-.")[:40]
    return n or None


def known_agent(name: Optional[str]) -> Optional[str]:
    """The API's slug for an agent name (``Claude Code``, ``copilot-cli`` -> ``claude-code``, ``copilot``), or None
    when the API doesn't know it. What c2 sends as ``agent`` and in the User-Agent."""
    if not name:
        return None
    k = re.sub(r"[\s_]+", "-", unicodedata.normalize("NFKC", name).strip().lower())[:40]
    k = _SLUG_ALIASES.get(k, k)
    return k if k in AGENT_SLUGS else None


def detect_agent(env: Mapping[str, str]) -> Optional[str]:
    """The agent's slug (``known_agent``), a tidied name for one the API doesn't know (``AI_AGENT=My Agent`` ->
    ``my-agent``), ``ci`` in CI, or None for a person at a terminal. Any agent means no prompts and no waiting."""
    for var, value, name in _RULES:
        v = env.get(var, "")
        if v and v not in ("0", "false") and (value is None or v == value):
            return name
    for var in ("AI_AGENT", "AGENT"):
        v = env.get(var, "")
        if v and v not in ("0", "false"):
            return known_agent(v) or _name(v) or "agent"
    if env.get("CI", "").lower() in ("1", "true", "yes"):
        return "ci"
    return None


def os_name() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform.rstrip("0123456789") or "unknown")


def user_agent(agent: Optional[str]) -> str:
    """``c2-cli/0.1.0 (python 3.13; linux; agent: claude-code)``. The server reads the name after ``agent:``; only a
    slug it knows is sent."""
    py = f"{sys.version_info[0]}.{sys.version_info[1]}"
    slug = known_agent(agent)
    tail = f"; agent: {slug}" if slug else ""
    return f"c2-cli/{__version__} (python {py}; {os_name()}{tail})"


def device_token(raw: str) -> Optional[str]:
    """A name reduced as the API reduces ``device_name``: NFKC, then only letters, digits and ``. _ -`` (anything else
    dropped), at most 40, no ``. _ -`` at either end. Sent already in that form, so the approve page shows what c2
    sent."""
    t = re.sub(r"[^A-Za-z0-9._-]", "", unicodedata.normalize("NFKC", raw))[:40]
    return re.sub(r"^[._-]+|[._-]+$", "", t) or None


def device_name() -> Optional[str]:
    """This machine's name for the approve page (``sahils-mbp.local``)."""
    try:
        return device_token(socket.gethostname())
    except OSError:
        return None


def _in_uv_cache(path: str) -> bool:
    p = os.path.normcase(os.path.realpath(path))
    if os.environ.get("UV_CACHE_DIR"):
        root = os.path.normcase(os.path.realpath(os.environ["UV_CACHE_DIR"]))
        if p.startswith(root + os.sep):
            return True
    parts = p.replace("\\", "/").split("/")
    # uvx runs tools from uv's cache: .../uv/archive-v0/<hash>/... (or builds-v0 for --from a local path)
    return "uv" in parts and any(x.startswith(("archive-v", "builds-v")) for x in parts)


def _invoked_as(argv0: str) -> str:
    """The command name this process was started as: ``c2``, the distribution's name or, for ``python -m c2``,
    ``__main__.py``. Windows launchers may add ``.exe`` (or name a ``-script.py``)."""
    name = re.split(r"[\\/]", argv0 or "")[-1].lower()  # either separator: a Windows path reads the same everywhere
    for suffix in (".exe", "-script.py", "-script.pyw"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def _on_path(env: Mapping[str, str], name: str, here: str) -> Optional[str]:
    """The first ``name`` on PATH that is installed: not this uvx environment's own copy, not in uv's cache."""
    for d in env.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        found = shutil.which(name, path=d)
        if found and not os.path.normcase(os.path.realpath(found)).startswith(here) and not _in_uv_cache(found):
            return found
    return None


def launcher(env: Mapping[str, str], argv0: Optional[str] = None) -> str:
    """How next: lines start, so an agent can run them as they are.

    Installed: the command it was started as, ``c2`` or the distribution's name (``__dist__``, the same program);
    ``python -m c2`` says ``c2``. Run from uvx's cache, under either name: uvx and the distribution's name. Never
    uvx with ``c2``: on PyPI, c2 is another project, and uvx would fetch and run it. When the tool is installed as
    well, the installed command: ``c2`` only when the first ``c2`` on the PATH sits beside the installed
    ``__dist__`` command (so it is this tool and not another program called c2), else ``__dist__``."""
    if not _in_uv_cache(sys.prefix):
        return __dist__ if _invoked_as(sys.argv[0] if argv0 is None else argv0) == __dist__ else "c2"
    here = os.path.normcase(os.path.realpath(sys.prefix))
    ours = _on_path(env, __dist__, here)
    if ours:
        c2 = _on_path(env, "c2", here)
        same = c2 and os.path.normcase(os.path.dirname(os.path.realpath(c2))) == os.path.normcase(os.path.dirname(os.path.realpath(ours)))
        return "c2" if same else __dist__
    return f"uvx {__dist__}"
