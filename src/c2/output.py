"""The output contract: plain ``label: value`` lines ending in exactly one ``next:`` line, or one JSON object.

A command builds a ``Result``: ordered lines, the facts for ``--json``, an exit code, and the next command.
Only this module writes the ``next:`` line, and every value is cleaned before it is placed after its label,
so text from outside can never start a line. Every byte goes through ``text.redact`` on its way out.
"""

from __future__ import annotations

import json
import shlex
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Union

from c2.text import clean, clean_block, redact, strip_controls

# Exit codes (README "Exit codes").
OK, FAILED, USAGE, NEEDS_PERSON, NOT_FINISHED = 0, 1, 2, 3, 4

# Labels that steer an agent. Only c2 writes lines that start with them.
RESERVED = ("next:", "link:", "ask:", "error:")


class Raw(str):
    """A command-line token shown as is (a placeholder such as ``<new-name>``), never quoted."""


Cmd = Sequence[Union[str, Raw]]


def quote(token: str) -> str:
    if isinstance(token, Raw):
        return str(token)
    token = strip_controls(token.replace("\r", " ").replace("\n", " "))  # a command is always one line
    if token and all(c.isalnum() or c in "-_./:@=,+%" for c in token):
        return token
    if not any(c in token for c in '"$`\\!\n'):
        return f'"{token}"'
    return shlex.quote(token)


@dataclass
class Line:
    label: str
    value: Union[str, List[str]]  # a list: a block, its first line after the label, the rest indented
    raw: bool = False  # a value c2 composed itself (a command, a table row): placed as is


@dataclass
class Result:
    status: str = "done"
    exit: int = OK
    lines: List[Line] = field(default_factory=list)
    data: Dict[str, Any] = field(default_factory=dict)
    next: Optional[Cmd] = None
    person: Optional[Dict[str, str]] = None  # {"ask": ..., "link": ...}
    error: Optional[Dict[str, Any]] = None  # {"code": ..., "message": ..., ...}

    def add(self, label: str, value: object, limit: int = 300) -> Result:
        text = clean(value, limit)
        if text:
            self.lines.append(Line(label, text))
        return self

    def add_raw(self, label: str, value: str) -> Result:
        self.lines.append(Line(label, value, raw=True))
        return self

    def add_block(self, label: str, value: object, max_lines: int = 20, max_chars: int = 2000) -> int:
        lines, cut = clean_block(value, max_lines, max_chars)
        self.lines.append(Line(label, lines or [""]))
        return cut

    def add_table(self, label: str, rows: List[List[str]]) -> None:
        """A small table under a label, every row indented. Cells are cleaned and padded."""
        cells = [[clean(c, 60) for c in row] for row in rows]
        widths = [max(len(r[i]) for r in cells) for i in range(len(cells[0]))] if cells else []
        out = ["  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip() for r in cells]
        self.lines.append(Line(label, ["", *out]))


class Exit(Exception):
    """Raised with a finished Result: a failure, or a step only a person can take."""

    def __init__(self, result: Result):
        super().__init__(result.status)
        self.result = result


def fail(code: str, message: str, *, exit: int = FAILED, next: Optional[Cmd] = None, hint: str = "",
         status: str = "error", lines: Optional[List[Line]] = None, **extra: Any) -> Exit:
    r = Result(status=status, exit=exit, next=next, lines=list(lines or []))
    r.error = {"code": code, "message": message, **{k: v for k, v in extra.items() if v is not None}}
    r.add("error", code, 80).add("message", message, 500)
    if hint:
        r.add("hint", hint, 400)
    return Exit(r)


class Printer:
    """Writes Results (stdout) and progress (stderr). ``prefix`` is how next: commands start (``c2``, or uvx and the distribution)."""

    def __init__(self, json_mode: bool, prefix: str = "c2", out: Any = None, err: Any = None):
        self.json_mode = json_mode
        self.prefix = prefix
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.hyperlinks = False  # set for a person's terminal that draws OSC 8 links (c2.browser.supports_hyperlinks)

    def command(self, cmd: Optional[Cmd]) -> str:
        if not cmd:
            return f"{self.prefix} guide"
        return " ".join([self.prefix] + [quote(t) for t in cmd])

    def progress(self, message: str) -> None:
        if self.json_mode:
            return
        indent = " " * min(8, len(message) - len(message.lstrip(" ")))  # c2's own indent, kept; the text is cleaned
        self._write(self.err, indent + clean(message, 300) + "\n")

    def progress_link(self, link: str, indent: str = "  ") -> None:
        """A link on a progress line of its own, clickable where the terminal can (the text is the whole link)."""
        if self.json_mode:
            return
        text = clean(link, 2000)
        if self.hyperlinks:
            from c2.browser import hyperlink
            text = hyperlink(text)
        self._write(self.err, indent + text + "\n")

    def note(self, message: str) -> None:
        """A one-line note on stderr, in text and JSON mode alike (it never mixes with the JSON on stdout)."""
        self._write(self.err, "note: " + clean(message, 400) + "\n")

    def debug(self, message: str) -> None:
        self._write(self.err, "debug: " + clean(message, 400) + "\n")

    def debug_lines(self, lines: Sequence[str]) -> None:
        """Debug output kept whole: each line cleaned of control characters but not cut (still redacted)."""
        self._write(self.err, "".join("debug: " + strip_controls(ln)[:20000] + "\n" for ln in lines))

    def emit(self, r: Result) -> int:
        nxt = self.command(r.next)
        if self.json_mode:
            obj: Dict[str, Any] = {"ok": r.exit == OK, "status": r.status}
            obj.update(r.data)
            step: Dict[str, Any] = {"run": nxt}
            if r.person:
                step["person"] = r.person
            obj["next"] = step
            if r.error:
                obj["error"] = r.error
            self._write(self.out, json.dumps(obj, ensure_ascii=True, indent=2, default=str) + "\n")
            return r.exit
        out: List[str] = []
        for ln in r.lines:
            if isinstance(ln.value, list):
                first, rest = (ln.value[0] if ln.value else ""), ln.value[1:]
                out.append(f"{ln.label}: {first}".rstrip())
                out.extend(("  " + x).rstrip() if x else "" for x in rest)
            else:
                value = ln.value if ln.raw else clean(ln.value, 600)
                out.append(f"{ln.label}: {value}".rstrip())
        out.append(f"next: {nxt}")
        self._write(self.out, "\n".join(out) + "\n")
        return r.exit

    def _write(self, stream: Any, text: str) -> None:
        try:
            stream.write(redact(text))
            stream.flush()
        except (BrokenPipeError, OSError):
            pass
