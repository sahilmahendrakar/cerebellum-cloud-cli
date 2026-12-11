"""Change the name c2 is published under on PyPI: python scripts/set_dist_name.py NAME

The name is defined once, as ``__dist__`` in src/c2/__init__.py; the code reads it from there (``c2 --version``,
``c2 --help``, the guide's install line, the next: lines when c2 runs from uvx). The files below repeat it where a
static file can't import it: package metadata, the workflows, the README and the skill. This script rewrites every
copy that installs or runs the distribution (``pip install NAME``, ``uvx NAME``, ``pypi.org/project/NAME``, the
second console script), and tests/test_dist_name.py fails when a copy disagrees or a new file has one without being
listed here.

It leaves the skill and the Claude Code plugin alone: both are also called cerebellum-cloud, and that is their own
name. Never set ``c2``: that name on PyPI belongs to another project, and ``pip install`` or ``uvx`` would run it.
"""

from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INIT = os.path.join("src", "c2", "__init__.py")
FILES = (
    INIT,
    "pyproject.toml",
    "README.md",
    "CHANGELOG.md",
    os.path.join("skills", "cerebellum-cloud", "SKILL.md"),
    os.path.join("src", "c2", "skill", "SKILL.md"),
    os.path.join("plugins", "cerebellum-cloud", "skills", "cerebellum-cloud", "SKILL.md"),
    os.path.join("plugins", "cerebellum-cloud", "README.md"),
    os.path.join("docs", "agent-packaging.md"),
    os.path.join(".github", "workflows", "ci.yml"),
    os.path.join(".github", "workflows", "release.yml"),
)
# A PyPI project name (PEP 508), lowercase as PyPI shows it. Not c2 and nothing PyPI normalizes to it.
NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
TAKEN = {"c2"}

# Where a name is the distribution: the text before it.
CONTEXTS = (
    r"\b(?:pip3?|pipx|uv tool|uv pip) install (?:-U |--upgrade )?",  # pip install NAME
    r"\buvx (?:--from \S+ )?",  # uvx NAME ..., and uvx --from WHEEL NAME
    r"\buvx --from ",  # uvx --from NAME c2
    r"pypi\.org/project/",
    r'^__dist__ = "',  # src/c2/__init__.py
    r'^name = "',  # pyproject.toml
    r"\bnext: ",  # next: NAME guide (the workflow's checks)
    r"\bcommand `",  # the command `NAME` (the README and the changelog)
    r"^\s*",  # NAME = "c2.cli:main" (pyproject.toml) and NAME --version (the workflow)
)
AFTER = r"(?![A-Za-z0-9._@-])"  # not a longer name or a plugin id


def pattern(name: str) -> re.Pattern[str]:
    """Every place ``name`` stands for the distribution in a file: one group per context, the name."""
    n = re.escape(name)
    parts = [rf"^\s*({n})(?= = \"c2\.cli:main\"| --version)" if c == r"^\s*" else rf"(?:{c})({n}){AFTER}" for c in CONTEXTS]
    return re.compile("|".join(parts), re.M)


def find(name: str, text: str) -> list:
    """(start, end) of each copy of ``name`` that names the distribution."""
    spans = []
    for m in pattern(name).finditer(text):
        i = next(i for i, g in enumerate(m.groups(), 1) if g is not None)
        spans.append(m.span(i))
    return spans


def current() -> str:
    with open(os.path.join(ROOT, INIT), encoding="utf-8") as f:
        m = re.search(r'^__dist__ = "([^"]+)"$', f.read(), re.M)
    if not m:
        raise SystemExit(f"__dist__ not found in {INIT}")
    return m.group(1)


def valid(name: str) -> bool:
    return bool(NAME_RE.match(name)) and re.sub(r"[-_.]+", "-", name) not in TAKEN


def main(argv: list) -> int:
    if len(argv) != 1 or not valid(argv[0]):
        print("usage: python scripts/set_dist_name.py NAME (a lowercase PyPI name; not c2, which is another project)",
              file=sys.stderr)
        return 2
    old, new = current(), argv[0]
    for rel in FILES:
        path = os.path.join(ROOT, rel)
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        changed = text
        for start, end in reversed(find(old, text)):
            changed = changed[:start] + new + changed[end:]
        if changed != text:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(changed)
            print(f"updated: {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
