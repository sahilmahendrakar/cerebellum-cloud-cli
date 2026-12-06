"""Lookups in the guide that ships with c2, so a command can point at the exact entry for an error code."""

from __future__ import annotations

import re
from importlib import resources
from typing import List, Optional, Tuple

_CODE = r"[a-z][a-z0-9_]*(?:<[a-z]+>)?"
_CODES_RE = re.compile(rf"^  ({_CODE}(?:, {_CODE})*)(,?)(?:\s{{2,}}(\S.*))?$")


def _entries() -> List[Tuple[str, List[str], str]]:
    """(section, codes, what to do) for each entry of ``c2 guide errors``."""
    text = resources.files("c2").joinpath("guide", "errors.txt").read_text(encoding="utf-8")
    out: List[Tuple[str, List[str], str]] = []
    section = ""
    open_codes = False  # the previous line's codes ended with a comma: this line has more codes
    for line in text.splitlines():
        if line and not line.startswith(" "):
            section = line.split(" (")[0].strip()
            open_codes = False
            continue
        m = _CODES_RE.match(line)
        if m:
            codes = m.group(1).split(", ")
            if open_codes and out:
                out[-1][1].extend(codes)
            else:
                out.append((section, codes, ""))
            open_codes = m.group(2) == "," and not m.group(3)
            if m.group(3):
                s, c, _ = out[-1]
                out[-1] = (s, c, m.group(3).strip())
            continue
        if line.startswith("    ") and out:  # the entry's text goes on
            s, c, t = out[-1]
            out[-1] = (s, c, f"{t} {line.strip()}".strip())
            open_codes = False
    return [e for e in out if e[2]]


def error_entry(code: str) -> Optional[Tuple[str, str]]:
    """The section of ``c2 guide errors`` and the text of the entry that lists ``code`` (``upstream_502`` matches
    ``upstream_<status>``), or None when the guide doesn't list it."""
    for section, codes, what in _entries():
        for c in codes:
            if c == code or (c.endswith(">") and re.fullmatch(re.escape(c[: c.index("<")]) + r"[0-9]+", code)):
                return section, what
    return None
