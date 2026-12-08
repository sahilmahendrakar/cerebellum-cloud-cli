"""The sign-in link for a person at a terminal: open it in their browser, and make it clickable where the terminal can.

Only ``auth._poll_at_terminal`` calls this, and it runs only for a person (no agent, no CI, a terminal on stdin and
stdout, no --json). An agent or a script never opens a browser: it gets the link and exit code 3.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from typing import Any, List, Mapping, Optional
from urllib.parse import urlsplit

_OFF = ("", "0", "false", "no")


def _on(env: Mapping[str, str], var: str) -> bool:
    return env.get(var, "").strip().lower() not in _OFF


def _web_link(link: str) -> bool:
    """https (http only for this machine), printable ASCII only: nothing else is handed to a launcher or put inside
    an escape sequence."""
    if not link or any(not 33 <= ord(ch) <= 126 for ch in link):
        return False
    u = urlsplit(link)
    if u.scheme == "https" and u.hostname:
        return True
    return u.scheme == "http" and (u.hostname or "") in ("localhost", "127.0.0.1")


def opener(env: Mapping[str, str], platform: str = sys.platform) -> Optional[List[str]]:
    """The command that opens a link in this person's browser (the link is appended), or None when c2 should not try:
    C2_NO_BROWSER=1 or BROWSER=none, an SSH session (the browser would open on the far machine), or no desktop.
    ``BROWSER`` (a command, as gh and Python read it) wins over the system's own opener."""
    if _on(env, "C2_NO_BROWSER"):
        return None
    chosen = env.get("BROWSER", "").strip()
    if chosen.lower() in ("none", "false", "0", "no"):
        return None
    if any(env.get(v) for v in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return None
    if chosen:
        first = chosen.split(os.pathsep)[0] if platform != "win32" else chosen
        try:
            cmd = shlex.split(first, posix=platform != "win32")
        except ValueError:
            return None
        return cmd or None
    if platform == "darwin":
        return ["open"]
    if platform == "win32":
        return ["rundll32", "url.dll,FileProtocolHandler"]
    if env.get("WSL_DISTRO_NAME"):
        return ["wslview"] if shutil.which("wslview", path=env.get("PATH")) else None
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return None
    return ["xdg-open"] if shutil.which("xdg-open", path=env.get("PATH")) else None


def open_link(link: str, env: Mapping[str, str], platform: str = sys.platform) -> bool:
    """Start the browser on ``link``. True when a launcher started and didn't fail at once. It gets no terminal (a
    text browser can't take the screen over) and c2 never waits for the browser itself."""
    cmd = opener(env, platform)
    if not cmd or not _web_link(link):
        return False
    if any("%s" in part for part in cmd):
        cmd = [part.replace("%s", link) for part in cmd]
    else:
        cmd = [*cmd, link]
    kwargs: dict = {}
    if platform != "win32":
        kwargs["start_new_session"] = True
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=dict(env), close_fds=True, **kwargs)
    except (OSError, ValueError):
        return False
    try:
        return p.wait(timeout=2) == 0  # `open` and xdg-open hand over and exit; a failure shows here
    except subprocess.TimeoutExpired:
        return True  # still running: this launcher is the browser itself


def supports_hyperlinks(env: Mapping[str, str], stream: Any, platform: str = sys.platform) -> bool:
    """Whether this terminal draws OSC 8 hyperlinks. A list of terminals known to (the list the supports-hyperlinks
    package keeps), since one that doesn't know the sequence may print it. Inside tmux or screen: no."""
    try:
        if not stream.isatty():
            return False
    except (AttributeError, ValueError, OSError):
        return False
    term = env.get("TERM", "")
    if term == "dumb" or env.get("TMUX") or term.startswith(("screen", "tmux")):
        return False
    if env.get("WT_SESSION"):
        return True
    if platform == "win32":
        return False
    if env.get("TERM_PROGRAM", "") in ("iTerm.app", "WezTerm", "vscode", "ghostty", "zed", "WarpTerminal"):
        return True
    if term in ("alacritty", "xterm-kitty", "xterm-ghostty") or env.get("KITTY_WINDOW_ID"):
        return True
    vte = env.get("VTE_VERSION", "")
    return vte.isdigit() and int(vte) >= 5002


def hyperlink(link: str) -> str:
    """``link`` as an OSC 8 hyperlink to itself (the text stays the whole link, so copying it still works)."""
    if not _web_link(link):
        return link
    return f"\x1b]8;;{link}\x1b\\{link}\x1b]8;;\x1b\\"
