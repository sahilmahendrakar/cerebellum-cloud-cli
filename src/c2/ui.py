"""What a person sees at a terminal: color, a spinner, steps that tick off, and results laid out to read.

None of this runs for an agent, a pipe, CI or ``--json``: ``detect`` answers a plain ``Term`` there, and c2 prints
the contract in output.py byte for byte. It runs only when stdout and stderr are both terminals, no coding agent or
CI is detected, TERM isn't ``dumb`` and C2_PLAIN isn't set. NO_COLOR removes the color and keeps the layout.

Three parts:

- ``Term`` and ``Style``: what the terminal can show, and the few colors c2 uses.
- ``Live``: one line on stderr that redraws (a spinner, a step with its clock). Everything else c2 prints goes
  through ``Live.write`` so a permanent line never lands in the middle of it.
- ``render``: a finished ``Result`` as a headline, aligned facts and the commands to run next.

Text from outside (a model's answer, an API message) is cleaned in output.py and text.py before it gets here; this
module only adds c2's own escape sequences around it.
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from c2 import browser

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\]8;[^\x1b\x07]*(?:\x1b\\|\x07)")
_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_TRUE = ("1", "true", "yes", "on")

TICK_S = 0.08
MAX_TEXT_WIDTH = 100


# ------------------------------------------------------------------------------------------------ the terminal


@dataclass
class Term:
    """What the terminal can show. The default is the plain contract: nothing here is used."""

    fancy: bool = False
    colors: int = 0  # 0, 16, 256, or 1 << 24
    unicode: bool = True
    links: bool = False  # OSC 8 hyperlinks

    def width(self) -> int:
        try:
            return max(40, shutil.get_terminal_size((80, 24)).columns)
        except (ValueError, OSError):
            return 80


def _isatty(stream: Any) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def _encodes(stream: Any, sample: str) -> bool:
    try:
        sample.encode(getattr(stream, "encoding", None) or "ascii")
        return True
    except (UnicodeError, LookupError):
        return False


_WINDOWS = os.name == "nt"


def _enable_windows_vt() -> bool:
    """Windows: ask the console to read escape sequences (Windows 10 and later do). False when it can't."""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        ok = True
        for handle_id in (-11, -12):  # stdout, stderr
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                return False
            ok = bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004)) and ok  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return ok
    except Exception:  # noqa: BLE001 (any failure means: stay plain)
        return False


def detect(env: Mapping[str, str], json_mode: bool, agent: Optional[str], out: Any, err: Any) -> Term:
    if json_mode or agent is not None:
        return Term()
    if env.get("C2_PLAIN", "").lower() in _TRUE or env.get("TERM", "") == "dumb":
        return Term()
    if not (_isatty(out) and _isatty(err)):
        return Term()
    if _WINDOWS and not _enable_windows_vt():
        return Term()
    if env.get("NO_COLOR", ""):
        colors = 0
    elif env.get("COLORTERM", "").lower() in ("truecolor", "24bit") or _WINDOWS:
        colors = 1 << 24
    elif "256" in env.get("TERM", ""):
        colors = 256
    else:
        colors = 16
    uni = _encodes(out, "✓⠋━·") and _encodes(err, "✓⠋━·")
    return Term(fancy=True, colors=colors, unicode=uni, links=browser.supports_hyperlinks(env, err))


class Style:
    """c2's colors: an accent, and one each for done, warning and failed. Dim for everything secondary."""

    _CODES: ClassVar[Dict[str, Tuple[str, str, str]]] = {  # name: (24-bit, 256, 16)
        "accent": ("38;2;79;147;230", "38;5;75", "36"),
        "ok": ("38;2;47;196;142", "38;5;78", "32"),
        "warn": ("38;2;229;181;86", "38;5;179", "33"),
        "err": ("38;2;240;98;98", "38;5;203", "31"),
        "dim": ("38;2;128;134;146", "38;5;245", "2"),
    }

    def __init__(self, term: Term):
        self.term = term
        u = term.unicode
        self.ok_mark, self.fail_mark, self.warn_mark = ("✓", "✗", "!") if u else ("+", "x", "!")
        self.arrow, self.sep, self.dot, self.half, self.ring = ("→", "·", "●", "◐", "○") if u else ("->", "-", "*", "~", "o")
        self.frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if u else "|/-\\"
        self.bar_full, self.bar_tip, self.bar_empty = ("━", "╸", "━") if u else ("#", "#", "-")

    def _sgr(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.term.colors and text else text

    def _color(self, name: str, text: str) -> str:
        full, c256, c16 = self._CODES[name]
        colors = self.term.colors
        return self._sgr(full if colors > 256 else c256 if colors == 256 else c16, text)

    def accent(self, text: str) -> str:
        return self._color("accent", text)

    def ok(self, text: str) -> str:
        return self._color("ok", text)

    def warn(self, text: str) -> str:
        return self._color("warn", text)

    def err(self, text: str) -> str:
        return self._color("err", text)

    def dim(self, text: str) -> str:
        return self._color("dim", text)

    def bold(self, text: str) -> str:
        return self._sgr("1", text)

    def frame(self, now: Optional[float] = None) -> str:
        t = time.monotonic() if now is None else now
        return self.frames[int(t / TICK_S) % len(self.frames)]

    def link(self, url: str, text: Optional[str] = None) -> str:
        """An address, clickable where the terminal has OSC 8. The address itself is always the text shown, so a
        terminal without OSC 8 still finds it."""
        if text is None and self.term.links:
            return self.accent(browser.hyperlink(url))  # itself checks the address before it goes inside the sequence
        return self.accent(text or url)

    def linkify(self, text: str) -> str:
        """Every address in ``text`` made clickable."""
        return _URL_RE.sub(lambda m: self.link(_trim_url(m.group(0))) + m.group(0)[len(_trim_url(m.group(0))):], text)

    def bar(self, frac: float, width: int = 18) -> str:
        frac = min(1.0, max(0.0, frac))
        full = int(frac * width)
        tip = self.bar_tip if full < width else ""
        return self.accent(self.bar_full * full + tip) + self.dim(self.bar_empty * max(0, width - full - len(tip)))


def _trim_url(url: str) -> str:
    """An address without the sentence punctuation that follows it (a closing bracket only when none opened)."""
    while url and (url[-1] in ".,;:!?" or (url[-1] == ")" and url.count("(") < url.count(")"))):
        url = url[:-1]
    return url


def _char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def visible_len(text: str) -> int:
    return sum(_char_width(c) for c in _ANSI_RE.sub("", text))


def fit(text: str, width: int) -> str:
    """``text`` cut to ``width`` columns, its escape sequences kept whole and closed."""
    if visible_len(text) <= width:
        return text
    out: List[str] = []
    used, i = 0, 0
    while i < len(text):
        m = _ANSI_RE.match(text, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        w = _char_width(text[i])
        if used + w > max(0, width - 1):
            break
        out.append(text[i])
        used += w
        i += 1
    return "".join(out) + "…\x1b[0m\x1b]8;;\x1b\\" if "\x1b]8;" in text else "".join(out) + "…\x1b[0m"


def wrap(text: str, width: int) -> List[str]:
    """Plain text wrapped at spaces to ``width`` columns. A word longer than the line (an address) stays whole."""
    lines: List[str] = []
    for para in text.split("\n"):
        line = ""
        used = 0
        for word in para.split(" "):
            w = visible_len(word)
            if line and used + 1 + w > width:
                lines.append(line)
                line, used = word, w
            else:
                line, used = (f"{line} {word}", used + 1 + w) if line else (word, w)
        lines.append(line)
    return lines


def tilde(path: str) -> str:
    """A path with the home folder written as ``~``, the way a person reads it."""
    home = os.path.expanduser("~").rstrip("/\\")
    if home and home != "~" and (path == home or path.startswith((home + "/", home + "\\"))):
        return "~" + path[len(home):]
    return path


def short(seconds: float, precise: bool = False) -> str:
    """A duration for a person: 0.6s, 43s, 2m 05s, 1h 04m. ``precise`` keeps the tenths under ten seconds."""
    if 0 < seconds < (10 if precise else 0.95):
        return f"{max(0.1, seconds):.1f}s"
    s = max(0, round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def clock(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


# ------------------------------------------------------------------------------------------------ the live line


class Live:
    """One redrawing line on ``err``. ``set`` gives it a function that returns the line; ``write`` prints permanent
    text above it. A daemon thread redraws it every 80 ms, and every write holds the same lock."""

    def __init__(self, err: Any, term: Term, redact: Callable[[str], str] = lambda text: text):
        self.err = err
        self.term = term
        self._redact = redact  # the live line passes through it too, like every other byte c2 writes
        self._lock = threading.RLock()
        self._line: Optional[Callable[[], str]] = None
        self._show_at = 0.0
        self._drawn = False
        self._cursor_hidden = False
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        atexit.register(self.close)

    def set(self, line: Callable[[], str], delay: float = 0.0) -> None:
        with self._lock:
            if self._closed:
                return
            self._line = line
            self._show_at = time.monotonic() + delay
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="c2-live", daemon=True)
                self._thread.start()
            if not delay:
                self._draw()

    @property
    def line(self) -> Optional[Callable[[], str]]:
        return self._line

    def clear(self) -> None:
        with self._lock:
            self._line = None
            self._erase()

    def write(self, stream: Any, text: str) -> None:
        """Permanent text on ``stream`` (stdout or stderr: the same screen), above the live line."""
        with self._lock:
            self._erase()
            _put(stream, text)
            if self._line is not None and time.monotonic() >= self._show_at:
                self._draw()

    def write_or_raise(self, stream: Any, text: str) -> None:
        """Like ``write``, but a failed write raises (OSError, ValueError) instead of passing in silence."""
        with self._lock:
            self._erase()
            stream.write(text)
            stream.flush()
            if self._line is not None and time.monotonic() >= self._show_at:
                self._draw()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._line = None
            self._erase()
            if self._cursor_hidden:
                _put(self.err, "\x1b[?25h")
                self._cursor_hidden = False

    def _run(self) -> None:
        while True:
            time.sleep(TICK_S)
            with self._lock:
                if self._closed:
                    return
                if self._line is not None and time.monotonic() >= self._show_at:
                    self._draw()

    def _draw(self) -> None:
        if self._line is None:
            return
        try:
            text = self._line()
        except Exception:  # noqa: BLE001 (a drawing bug must never break the command)
            return
        hide = "" if self._cursor_hidden else "\x1b[?25l"
        self._cursor_hidden = True
        _put(self.err, hide + "\r\x1b[2K" + fit(self._redact(text), self.term.width() - 1))
        self._drawn = True

    def _erase(self) -> None:
        if self._drawn:
            _put(self.err, "\r\x1b[2K")
            self._drawn = False


def _put(stream: Any, text: str) -> None:
    try:
        stream.write(text)
        stream.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass


# ------------------------------------------------------------------------------------------------ steps


class Steps:
    """A deploy as a checklist: the step under way has a spinner and a clock, a finished one a check and its time."""

    LABEL_COL = 46

    def __init__(self, write: Callable[[str], None], gap: Callable[[], None], live: Live, style: Style):
        self._write = write  # permanent text, cleaned and redacted by the printer
        self._gap = gap  # one blank line before what comes next
        self.live = live
        self.s = style
        self.titled = False
        self.key: Optional[Tuple[Any, Any]] = None
        self.label = ""
        self.position = ""
        self.detail = ""
        self.frac: Optional[float] = None
        self.total = ""
        self.started = 0.0

    def title(self, verb: str, what: str) -> None:
        if not self.titled:
            self.titled = True
            self._gap()
            self._write(f"{self.s.bold(verb)} {self.s.accent(what)}\n\n")

    def begin(self, label: str, key: Optional[Tuple[Any, Any]] = None, position: str = "") -> None:
        """Starts a step (finishing the one before it)."""
        if self.label:
            self._finish(self.s.ok(self.s.ok_mark))
        self.key, self.label, self.position = key, label, position
        self.detail, self.frac, self.total = "", None, ""
        self.started = time.monotonic()
        self.live.set(self._line)

    def progress(self, detail: str = "", done: Optional[float] = None, total: Optional[float] = None) -> None:
        self.detail = detail
        if done is not None and total:
            self.frac = min(1.0, max(0.0, done / total))
            self.total = f"{total / 1e9:.1f} GB"
            self.detail = f"{done / 1e9:.1f} of {self.total}"

    def warn(self, text: str) -> None:
        self._write(f"  {self.s.warn(self.s.warn_mark)} {self.s.dim(text)}\n")

    def end(self, how: str) -> None:
        """``ok``: the step finished. ``failed``: it is where the deploy failed. ``left``: c2 stopped watching."""
        if not self.label:
            self.live.clear()
            return
        mark = {"ok": self.s.ok(self.s.ok_mark), "failed": self.s.err(self.s.fail_mark)}.get(how, self.s.dim(self.s.ring))
        self._finish(mark, still=how == "left")
        self.label = ""
        self.live.clear()

    def _finish(self, mark: str, still: bool = False) -> None:
        took = short(time.monotonic() - self.started)
        tail = f" {self.s.dim(self.s.sep + ' ' + self.total)}" if self.total else ""
        used = len(self.label) + (len(self.total) + 3 if self.total else 0)
        pad = " " * max(2, self.LABEL_COL - used)
        right = self.s.dim("still running" if still else took)
        self._write(f"  {mark} {self.label}{tail}{pad}{right}\n")

    def _line(self) -> str:
        s = self.s
        parts = [f"  {s.accent(s.frame())} {s.bold(self.label)}"]
        if self.frac is not None:
            parts.append(s.bar(self.frac))
        if self.detail:
            parts.append(s.dim(self.detail))
        parts.append(s.dim(clock(time.monotonic() - self.started)))
        if self.position:
            parts.append(s.dim(self.position))
        return "  ".join(parts)


# ------------------------------------------------------------------------------------------------ results

# Labels as a person reads them. Any other label: underscores become spaces and the first letter a capital.
LABELS = {
    "detected": "Model", "base_url": "Endpoint", "context_length": "Context", "cold_start": "Cold start",
    "hugging_face": "Hugging Face", "api": "API", "key_source": "Key from", "request_id": "Request",
    "gitignore": ".gitignore", "id": "ID", "expires_in": "Expires in", "retry_after": "Retry after", "by_model": "By model",
    "signed_in": "Signed in", "signed_out": "Signed out", "not_found": "Not found", "not_supported": "Not supported",
}
# What the next command does, by its first word, for the line that offers it.
NEXT_LABELS = {
    "invoke": "Try it", "env": "Add to an app", "deploy": "Deploy it", "inspect": "Inspect it", "login": "Sign in",
    "billing": "Add credits", "link": "Connect it", "guide": "Read more", "logs": "See requests", "whoami": "Check",
    "skill": "Install the skill", "keys": "Keys", "usage": "Usage", "--help": "Help", "delete": "Delete it",
}
STATUS_MARKS = {
    "ready": "ok", "failed": "err", "inspecting": "busy", "importing": "busy", "deploying": "busy", "paused": "warn",
    "requested": "wait", "waitlisted": "wait", "needs_review": "warn", "revoked": "err", "expired": "warn",
    "active": "ok",
}


def label_for(label: str) -> str:
    if label in LABELS:
        return LABELS[label]
    text = label.replace("_", " ")
    return text[:1].upper() + text[1:]


def next_label(cmd: Sequence[Any], self_cmd: Sequence[Any]) -> str:
    words = [str(t) for t in cmd]
    if words and words == [str(t) for t in self_cmd]:
        return "Run again"
    if words[:1] == ["billing"]:
        return "Add credits" if "add" in words else "See the balance"
    if words[:1] == ["status"]:
        return "Follow it" if "--wait" in words else ("Check it" if len(words) > 1 else "See models")
    if words[-1:] == ["--help"]:
        return "Help"
    if "--request-review" in words:
        return "Submit for review"
    return NEXT_LABELS.get(words[0] if words else "", "Next")


def status_cell(s: Style, text: str, always: bool = False) -> str:
    """A status word with its dot, colored: ● ready, ◐ deploying, ○ paused."""
    word = text.strip().split(" ")[0].lower()
    kind = STATUS_MARKS.get(word)
    if word.isdigit() and len(word) == 3:  # an HTTP status in a list of requests
        kind = "ok" if word[0] == "2" else "err"
    text = text.replace("_", " ") if kind else text
    if kind == "ok":
        return s.ok(f"{s.dot} ") + text
    if kind == "err":
        return s.err(f"{s.dot} ") + text
    if kind == "busy":
        return s.accent(f"{s.half} ") + text
    if kind in ("warn", "wait"):
        return s.warn(f"{s.ring} ") + text
    return (s.dim(f"{s.ring} ") + text) if always else text


def headline(s: Style, kind: str, text: str, tail: str = "") -> str:
    marks = {
        "ok": s.ok(s.ok_mark), "fail": s.err(s.fail_mark), "ask": s.accent(s.arrow), "busy": s.accent(s.half),
        "wait": s.warn(s.ring), "warn": s.warn(s.warn_mark), "info": s.dim(s.dot),
    }
    paint = {"ok": s.ok, "fail": s.err}.get(kind, lambda t: t)
    return f"{marks.get(kind, marks['info'])} {s.bold(paint(text))}" + (f" {s.dim(tail)}" if tail else "")


def render(r: Any, s: Style, next_text: str, next_cmd: Sequence[Any], self_cmd: Sequence[Any], width: int) -> str:
    """A finished Result for a person: a headline, then its lines in order (facts aligned, tables, sentences), then
    the commands to run. ``r.human`` carries what only the command knows:

    - ``headline``: (kind, text, tail) for the first line; without it an error or a step for a person makes one.
    - ``skip``: labels the headline already says.
    - ``say``: sentences worded for the person, in place of the ``note`` lines (which speak to an agent).
    - ``streamed``: the answer is already on the screen.
    - ``stats``: one dim line in place of the tokens line.
    - ``quiet``: a result that needs no next step offered (a list, an answer); errors always offer one.
    - ``text``: c2's own text to print as is (help, the guide).
    """
    human: Dict[str, Any] = getattr(r, "human", None) or {}
    width = min(width, MAX_TEXT_WIDTH)
    skip = set(human.get("skip") or ())
    lines = list(r.lines)
    sections: List[List[str]] = []

    def value_of(label: str) -> str:
        return next((ln.value for ln in lines if ln.label == label and isinstance(ln.value, str)), "")

    head, under = human.get("headline"), ""
    if head is None and r.error:
        head = ("fail", value_of("message") or str(r.error.get("message") or "Failed."), "")
        under = value_of("error") + (f" {s.sep} request {value_of('request_id')}" if value_of("request_id") else "")
        skip |= {"error", "message", "request_id", "status"}
    elif head is None and r.person:
        head = ("ask", value_of("ask") or "This step needs you.", "")
        skip |= {"ask", "status"}
    if head:
        kind, text, tail = [*head, "", ""][:3]
        first, *rest = wrap(str(text), width - 2) or [""]
        top = [headline(s, kind, first, tail if not rest else "")] + [f"  {s.bold(x)}" for x in rest]
        sections.append(top + ([f"  {s.dim(under)}"] if under else []))
    if human.get("text"):
        sections.append([str(human["text"])])
    link = value_of("link")
    if link and "link" not in skip:
        sections.append([f"  {s.link(link)}"])

    facts: List[Tuple[str, str]] = []
    says: List[str] = []
    commands: List[Tuple[str, str]] = []
    described = any(ln.label == "detected" for ln in lines)

    def flush() -> None:
        if facts:
            col = min(18, max(len(k) for k, _ in facts)) + 3
            rows: List[str] = []
            for k, v in facts:
                body = wrap(v, max(20, width - 2 - col)) if "\x1b" not in v else [v]
                rows.append(f"  {s.dim(k.ljust(col))}{s.linkify(body[0])}")
                rows += [f"  {' ' * col}{s.linkify(x)}" for x in body[1:]]
            sections.append(rows)
            facts.clear()
        if says:
            sections.append(list(says))
            says.clear()

    for ln in lines:
        label, value = ln.label, ln.value
        if label in skip or label == "link":
            continue
        if isinstance(value, list):
            if not (label == "answer" and human.get("streamed")):
                flush()
                sections.append(_block(s, ln, width))
        elif label == "tokens" and human.get("stats"):
            flush()
            sections.append([f"  {s.dim(str(human['stats']))}"])
        elif label == "test":
            commands.append(("Try it", value))
        elif label == "usage":
            commands.append(("Usage", value))
        elif label in ("warning", "blocker", "hint", "note", "ask", "again", "message"):
            if facts:
                flush()
            mark = s.warn(s.warn_mark) if label == "warning" else s.err(s.sep) if label == "blocker" else ""
            if label == "blocker" and head and value.endswith(str(head[1])):
                continue  # the headline already says it
            if label == "note" and human.get("say"):
                continue
            says.extend(_sentence(s, mark, value, width, dim=label in ("note", "again")))
        else:
            if says:
                flush()
            if label == "status":
                facts.append(("Status", status_cell(s, value)))
            elif label == "context_length" and value.isdigit():
                facts.append(("Context", f"{int(value):,} tokens"))
            elif label == "model" and described:
                facts.append(("Name", value))
            else:
                facts.append((label_for(label), value))
    says.extend(x for text in human.get("say") or () for x in _sentence(s, "", str(text), width, dim=True))
    flush()

    offer = r.exit != 0 or not human.get("quiet")
    if offer and next_text:
        commands.append((next_label(next_cmd, self_cmd), next_text))
    if commands:
        col = max(len(k) for k, _ in commands) + 3
        last = len(commands) - 1
        sections.append([f"  {s.dim(k.ljust(col))}{s.bold(s.accent(v)) if i == last and offer else s.bold(v)}"
                         for i, (k, v) in enumerate(commands)])
    return "\n\n".join("\n".join(sec) for sec in sections if sec) + "\n" if any(sections) else ""


def _sentence(s: Style, mark: str, text: str, width: int, dim: bool = False) -> List[str]:
    """A sentence under the facts, wrapped, with an optional mark in front of its first line."""
    lead = f"  {mark} " if mark else "  "
    hang = " " * (2 + (visible_len(mark) + 1 if mark else 0))
    body = wrap(text, width - len(hang))
    return [(lead if i == 0 else hang) + (s.dim(x) if dim else s.linkify(x)) for i, x in enumerate(body)]


def _block(s: Style, ln: Any, width: int) -> List[str]:
    rows = list(ln.value)
    if getattr(ln, "kind", "") == "table":
        rows = [x for x in rows if x != ""]
        cells = getattr(ln, "cells", None)
        if cells:
            return _table(s, cells, width)
        return [f"  {s.dim(rows[0])}"] + [f"  {x}" for x in rows[1:]] if rows else []
    out = [f"  {s.dim(label_for(ln.label))}"] if ln.label != "answer" else []
    for x in rows:
        out += [f"  {y}" for y in wrap(x, width - 2)]
    return out


def _table(s: Style, cells: List[List[str]], width: int) -> List[str]:
    """A table with a dim header; a STATUS column gets its colored dot. A table wider than the terminal is laid
    out as one short list per row instead, so nothing wraps."""
    head, body = cells[0], cells[1:]
    status_col = next((i for i, h in enumerate(head) if h.strip().upper() == "STATUS"), -1)
    widths = [max(len(r[i]) for r in cells) + (2 if i == status_col else 0) for i in range(len(head))]
    if 2 + sum(widths) + 3 * (len(widths) - 1) > width:
        names = [h[:1].upper() + h[1:].lower() for h in head]
        col = max(len(x) for x in names) + 3
        out: List[str] = []
        for r in body:
            out += [f"  {s.dim(names[i].ljust(col))}{status_cell(s, c, always=True) if i == status_col else c}" for i, c in enumerate(r)]
            out.append("")
        return out[:-1]
    out = ["  " + s.dim("   ".join(h.ljust(widths[i]) for i, h in enumerate(head)).rstrip())]
    for r in body:
        row = []
        for i, c in enumerate(r):
            shown = status_cell(s, c, always=True) if i == status_col else (s.bold(c) if i == 0 else c)
            row.append(shown + " " * max(0, widths[i] - visible_len(shown)))
        out.append("  " + "   ".join(row).rstrip())
    return out


def paint_help(s: Style, text: str) -> str:
    """c2's help text with its headings bold and its commands in the accent color. The words are unchanged."""
    out: List[str] = []
    section = ""
    for i, ln in enumerate(text.split("\n")):
        if i == 0 and ln.startswith("c2 "):
            name, _, rest = ln.partition(":")
            out.append(s.bold(name) + (s.dim(":" + rest) if rest else ""))
        elif ln.startswith("usage: "):
            out.append(s.dim("usage: ") + s.bold(ln[7:]))
        elif ln and not ln.startswith(" ") and ln.split(":")[0] in ("Examples", "Example", "Commands", "Options", "Environment",
                                                                   "Exit codes", "Global"):
            section, _, rest = ln.partition(":")
            out.append(s.bold(section) + ((":" + rest) if _ else ""))
        elif ln.startswith("  ") and section in ("Examples", "Example", "Commands", "Options") and ln.strip():
            m = re.match(r"^(  \S.*?)(\s{2,})(\S.*)$", ln)
            if m:
                out.append(s.accent(m.group(1)) + m.group(2) + m.group(3))
            elif section in ("Examples", "Example"):
                out.append(s.accent(ln))
            else:
                out.append(ln)
        else:
            out.append(ln)
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------ a streamed answer


class Stream:
    """A model's answer written as it arrives, wrapped at the terminal's width under a two-space indent.

    ``write`` takes text the caller has cleaned of control characters. Words are held until their end is seen, so
    the redaction in the printer always sees a whole word (a key is one word).
    """

    def __init__(self, write: Callable[[str], None], gap: Callable[[], None], width: int):
        self._write = write
        self._gap = gap
        self.width = max(20, min(width, MAX_TEXT_WIDTH) - 2)
        self._held = ""
        self._col = 0
        self._opened = False
        self.chars = 0

    def feed(self, text: str) -> None:
        self._held += text
        parts = re.split(r"(\s)", self._held)
        self._held = parts.pop() if parts else ""
        if len(self._held) > 400:  # no space for a long time: let it go rather than hold the screen back
            parts.append(self._held)
            self._held = ""
        self._emit(parts)

    def close(self) -> None:
        self._emit([self._held])
        self._held = ""
        if self._opened and self._col:
            self._write("\n")
            self._col = 0

    def _emit(self, parts: List[str]) -> None:
        out: List[str] = []
        for p in parts:
            if not p:
                continue
            if not self._opened:
                if p.isspace():
                    continue
                self._opened = True
                self._gap()
                out.append("  ")
            if p == "\n":
                out.append("\n  ")
                self._col = 0
            elif p.isspace():
                if self._col and self._col < self.width:
                    out.append(" ")
                    self._col += 1
            else:
                w = visible_len(p)
                if self._col and self._col + w > self.width:
                    out.append("\n  ")
                    self._col = 0
                out.append(p)
                self._col += w
                self.chars += len(p)
        if out:
            self._write("".join(out))
