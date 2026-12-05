"""Cleaning text from outside and redacting secrets from everything c2 prints.

Two separate jobs:

- ``clean`` / ``clean_block`` make text that came from outside (a model's answer, an engine error, an API
  message) safe to place after a label: no ANSI escapes, no control or bidi characters, one line (or lines
  that the caller indents), cut at a sane length.
- ``redact`` is the last pass over every byte c2 writes to stdout or stderr. It removes anything shaped like
  a Cerebellum key, Authorization headers, and every secret value c2 has seen in this process (device codes,
  the query strings of signed download links), whatever their shape.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Set

# A Cerebellum key: cb_sk_ (inference), cb_mk_ (management) and any future two-letter kind.
KEY_RE = re.compile(r"cb_[a-z]{2}_[A-Za-z0-9_-]+")
AUTH_RE = re.compile(r"(?i)\b(authorization|x-api-key)(\s*[:=]\s*)(bearer\s+)?[^\s,;\"']+")
BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")

# ESC-introduced sequences (CSI, OSC, and two-byte escapes), then any C0/C1 control and the Unicode
# characters that reorder or hide text on a terminal (bidi overrides and isolates, zero-width marks).
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏ -‮⁠-⁩﻿]")

_secrets: Set[str] = set()


def add_secret(value: str | None) -> None:
    """Remember a secret so that ``redact`` removes it wherever it appears."""
    if value and len(value) >= 6:
        _secrets.add(value)


def redact(text: str) -> str:
    # key-shaped tokens first, whole: a saved key that is a prefix of a longer token must not leave its tail behind
    text = KEY_RE.sub(lambda m: m.group(0)[:6] + "[redacted]", text)
    for s in sorted(_secrets, key=len, reverse=True):
        if s in text:
            text = text.replace(s, "[redacted]")
    text = AUTH_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    return BEARER_RE.sub("Bearer [redacted]", text)


def strip_controls(text: str) -> str:
    text = _ANSI_RE.sub("", text)
    return _CONTROL_RE.sub("", text.replace("\t", " "))


def clean(value: object, limit: int = 300) -> str:
    """Outside text as one line: controls stripped, whitespace collapsed, cut at ``limit`` characters."""
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = " ".join(strip_controls(text).split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def clean_block(value: object, max_lines: int = 20, max_chars: int = 2000) -> tuple[List[str], int]:
    """Outside text as lines to indent under a label. Returns the lines and how many characters were cut."""
    text = strip_controls(str(value or "").replace("\r\n", "\n").replace("\r", "\n")).strip("\n")
    cut = 0
    if len(text) > max_chars:
        cut = len(text) - max_chars
        text = text[:max_chars]
    lines = [ln.rstrip() for ln in text.split("\n")]
    if len(lines) > max_lines:
        cut += sum(len(ln) + 1 for ln in lines[max_lines:])
        lines = lines[:max_lines]
    return lines, cut


_CODE_RE = re.compile(r"[A-Za-z0-9_.-]{1,60}")


def safe_code(value: object, fallback: str = "unknown_error") -> str:
    """An error code from outside: its leading run of code characters, so it can't carry a second line or a command."""
    m = _CODE_RE.match(str(value or "").strip())
    return m.group(0) if m else fallback


def one_of(values: Iterable[object], sep: str = ", ") -> str:
    return sep.join(clean(v, 80) for v in values if v not in (None, ""))
