"""Change the GitHub repository c2 is published from: python scripts/set_repo_slug.py OWNER/NAME

The slug is defined once, as ``__repo__`` in src/c2/__init__.py. The files below repeat it where a static file
can't import it (JSON manifests, the README, package metadata); this script rewrites every copy, and
tests/test_plugin.py fails when a copy disagrees or a new file mentions the slug without being listed here.
"""

from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INIT = os.path.join("src", "c2", "__init__.py")
FILES = (
    INIT,
    "README.md",
    "pyproject.toml",
    os.path.join("plugins", "cerebellum-cloud", ".claude-plugin", "plugin.json"),
    os.path.join("plugins", "cerebellum-cloud", "README.md"),
    os.path.join(".codex-plugin", "plugin.json"),
    os.path.join("docs", "agent-packaging.md"),
)
SLUG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")


def current() -> str:
    with open(os.path.join(ROOT, INIT), encoding="utf-8") as f:
        m = re.search(r'^__repo__ = "([^"]+)"$', f.read(), re.M)
    if not m:
        raise SystemExit(f"__repo__ not found in {INIT}")
    return m.group(1)


def main(argv: list) -> int:
    if len(argv) != 1 or not SLUG_RE.match(argv[0]):
        print("usage: python scripts/set_repo_slug.py OWNER/NAME", file=sys.stderr)
        return 2
    old, new = current(), argv[0]
    for rel in FILES:
        path = os.path.join(ROOT, rel)
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        changed = re.sub(rf"(?<![A-Za-z0-9._-]){re.escape(old)}(?![A-Za-z0-9_-])", new, text)
        if changed != text:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(changed)
            print(f"updated: {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
