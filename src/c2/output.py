"""The output contract: plain ``label: value`` lines ending in exactly one ``next:`` line, or one JSON object.

A command builds a ``Result``: ordered lines, the facts for ``--json``, an exit code, and the next command.
Only this module writes the ``next:`` line, and every value is cleaned before it is placed after its label,
so text from outside can never start a line. Every byte goes through ``text.redact`` on its way out.
"""

from __future__ import annotations

import json
import shlex
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Sequence, Union

from c2 import ui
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
    kind: str = ""  # "table" or "block" for a list value; only the layout for a person reads it
    cells: Optional[List[List[str]]] = None  # a table's cleaned cells, header first


@dataclass
class Result:
    status: str = "done"
    exit: int = OK
    lines: List[Line] = field(default_factory=list)
    data: Dict[str, Any] = field(default_factory=dict)
    next: Optional[Cmd] = None
    person: Optional[Dict[str, str]] = None  # {"ask": ..., "link": ...}
    error: Optional[Dict[str, Any]] = None  # {"code": ..., "message": ..., ...}
    human: Dict[str, Any] = field(default_factory=dict)  # hints for the layout a person sees (ui.render); never printed
    printed: bool = False  # already on the screen (Printer.reveal): emit prints nothing more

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
        self.lines.append(Line(label, lines or [""], kind="block"))
        return cut

    def add_table(self, label: str, rows: List[List[str]]) -> None:
        """A small table under a label, every row indented. Cells are cleaned and padded."""
        cells = [[clean(c, 60) for c in row] for row in rows]
        widths = [max(len(r[i]) for r in cells) for i in range(len(cells[0]))] if cells else []
        out = ["  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip() for r in cells]
        self.lines.append(Line(label, ["", *out], kind="table", cells=cells))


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
    """Writes Results (stdout) and progress (stderr). ``prefix`` is how next: commands start (``c2``, or uvx and the distribution).

    ``term`` says what the terminal can show. The default is plain: the contract above, for agents, pipes and CI.
    For a person at a terminal (``term.fancy``) the same Results are laid out by ui.render, and progress is a live
    line (``spin``, ``steps``) instead of printed lines.
    """

    def __init__(self, json_mode: bool, prefix: str = "c2", out: Any = None, err: Any = None, term: Optional[ui.Term] = None):
        self.json_mode = json_mode
        self.prefix = prefix
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.term = term if term is not None and not json_mode else ui.Term()
        self.hyperlinks = self.term.links  # a person's terminal that draws OSC 8 links (c2.browser.supports_hyperlinks)
        self.fancy = self.term.fancy
        self.style = ui.Style(self.term)
        self.live: Optional[ui.Live] = ui.Live(self.err, self.term, redact) if self.fancy else None
        self._steps: Optional[ui.Steps] = None
        self.self_cmd: Sequence[Any] = ()  # the command being run, so "run again" can be said in words
        self._tail = "\n"  # how what a person has on screen ends, so blank lines are never doubled

    # ---------------------------------------------------------------------------------------------- for a person

    @property
    def steps(self) -> ui.Steps:
        """The live checklist of a deploy. Only when ``fancy``."""
        if self._steps is None:
            assert self.live is not None
            self._steps = ui.Steps(lambda text: self._write(self.err, text), self.gap, self.live, self.style)
        return self._steps

    def spin(self, text: str, delay: float = 0.25) -> None:
        """A spinner with ``text`` and, after a moment, a clock, until the next ``spin``, ``unspin`` or the result."""
        if self.live is None:
            return
        self.gap()
        started, s, text = time.monotonic(), self.style, clean(text, 120)

        def line() -> str:
            waited = time.monotonic() - started
            return f"  {s.accent(s.frame())} {text}" + (f"  {s.dim(ui.clock(waited))}" if waited >= 2 else "")

        self.live.set(line, delay)

    def unspin(self) -> None:
        if self.live is not None:
            self.live.clear()

    def answer(self) -> ui.Stream:
        """Where a model's answer is written as it arrives. Only when ``fancy``."""
        return ui.Stream(lambda text: self._write(self.out, text), self.gap, self.term.width())

    def gap(self) -> None:
        """One blank line between what is on the screen and what comes next (none when one is there already)."""
        if self.fancy and not self._tail.endswith("\n\n"):
            self._write(self.err, "\n" if self._tail.endswith("\n") else "\n\n")

    @contextmanager
    def waiting(self, text: str) -> Iterator[None]:
        """A spinner for a wait in the middle of a command (a sign-in). What was on the live line before comes back
        after, with its clock started again."""
        if self.live is None:
            yield
            return
        before = self.live.line
        self.spin(text, delay=0)
        try:
            yield
        finally:
            if self._steps is not None and self._steps.label:
                self._steps.started = time.monotonic()
            if before is not None:
                self.gap()
                self.live.set(before)
            else:
                self.live.clear()

    def done(self, text: str, tail: str = "") -> None:
        """A step that finished, for a person: a check, the text, and a dim tail. Only when ``fancy``."""
        s = self.style
        head, tail = f"  {s.ok(s.ok_mark)} {clean(text, 300)}", clean(tail, 300)
        if tail:  # beside the text when it fits, under it when it does not: a wrapped path is hard to read
            fits = ui.visible_len(head) + 2 + len(tail) <= self.term.width()
            head += f"  {s.dim(tail)}" if fits else f"\n    {s.dim(tail)}"
        self._write(self.err, head + "\n")

    def title(self, text: str) -> None:
        """A bold line that says what is happening, with a blank line on both sides. Only when ``fancy``."""
        self.gap()
        self._write(self.err, self.style.bold(clean(text, 200)) + "\n\n")

    def close(self) -> None:
        """Ends the live line and gives the cursor back. Safe to call twice."""
        if self.live is not None:
            self.live.close()

    def command(self, cmd: Optional[Cmd]) -> str:
        if not cmd:
            return f"{self.prefix} guide"
        return " ".join([self.prefix] + [quote(t) for t in cmd])

    def progress(self, message: str) -> None:
        if self.json_mode:
            return
        indent = " " * min(8, len(message) - len(message.lstrip(" ")))  # c2's own indent, kept; the text is cleaned
        if self.fancy:
            self._write(self.err, "  " + indent + self.style.linkify(clean(message, 300)) + "\n")
            return
        self._write(self.err, indent + clean(message, 300) + "\n")

    def progress_link(self, link: str, indent: str = "  ") -> None:
        """A link on a progress line of its own, clickable where the terminal can (the text is the whole link)."""
        if self.json_mode:
            return
        text = clean(link, 2000)
        if self.fancy:
            self.gap()
            self._write(self.err, f"  {self.style.link(text)}\n\n")
            return
        if self.hyperlinks:
            from c2.browser import hyperlink
            text = hyperlink(text)
        self._write(self.err, indent + text + "\n")

    def note(self, message: str) -> None:
        """A one-line note on stderr, in text and JSON mode alike (it never mixes with the JSON on stdout)."""
        if self.fancy:
            self.gap()
            self._write(self.err, "\n".join(f"  {self.style.dim(x)}" for x in ui.wrap(clean(message, 400), self.term.width() - 4)) + "\n")
            return
        self._write(self.err, "note: " + clean(message, 400) + "\n")

    def debug(self, message: str) -> None:
        self._write(self.err, "debug: " + clean(message, 400) + "\n")

    def debug_lines(self, lines: Sequence[str]) -> None:
        """Debug output kept whole: each line cleaned of control characters but not cut (still redacted)."""
        self._write(self.err, "".join("debug: " + strip_controls(ln)[:20000] + "\n" for ln in lines))

    def emit(self, r: Result) -> int:
        if r.printed:
            self.close()
            return r.exit
        nxt = self.command(r.next)
        if self.fancy:
            text = self._fancy(r, nxt)
            if text:
                self.gap()
                self._write(self.out, text)
            self.close()
            return r.exit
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
        self._write(self.out, self._plain(r, nxt))
        return r.exit

    def _fancy(self, r: Result, nxt: str) -> str:
        if self._steps is not None:
            self._steps.end("failed" if r.error and r.error.get("code") != "interrupted" else "left")
        self.unspin()
        return ui.render(r, self.style, nxt, list(r.next or ["guide"]), self.self_cmd, self.term.width())

    def _plain(self, r: Result, nxt: str) -> str:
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
        return "\n".join(out) + "\n"

    def reveal(self, r: Result, secret: str, stand_in: str) -> bool:
        """The one path that prints a secret: ``r`` laid out as ``emit`` would, every byte redacted as always, then
        the one ``stand_in`` (a line of ``r``) replaced by ``secret``. Only for a person at a terminal (the caller
        checks); never in JSON. True when it all reached stdout; then ``r.printed`` is set and ``emit`` adds nothing.
        False when nothing or only part of it could be written (a closed pipe, a gone terminal)."""
        if self.json_mode or not secret or not stand_in:
            return False
        nxt = self.command(r.next)
        if self.fancy:
            text = self._fancy(r, nxt)
            self.gap()
        else:
            text = self._plain(r, nxt)
        shown = redact(text)
        if shown.count(stand_in) != 1 or secret in nxt:
            return False
        shown = shown.replace(stand_in, secret)
        try:
            if self.live is not None:
                self._tail = (self._tail + text)[-2:]
                self.live.write_or_raise(self.out, shown)
            else:
                self.out.write(shown)
                self.out.flush()
        except (OSError, ValueError):
            return False
        r.printed = True
        return True

    def _write(self, stream: Any, text: str) -> None:
        if self.live is not None:
            self._tail = (self._tail + text)[-2:]
            self.live.write(stream, redact(text))
            return
        try:
            stream.write(redact(text))
            stream.flush()
        except (BrokenPipeError, OSError):
            pass
