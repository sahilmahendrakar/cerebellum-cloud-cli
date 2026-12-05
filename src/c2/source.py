"""SOURCE on the command line: a Hugging Face repo, or one or more signed https download links.

The API parses and validates the source itself (``POST /v1/models``); c2 only decides between a repo string and
a list of links, refuses a local folder (not supported yet), and keeps signed links out of everything it prints.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import List, Optional, Union
from urllib.parse import urlsplit

from c2.text import add_secret

HF_RE = re.compile(r"^(hf:)?[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+(@[^\s@]+)?$", re.I)
HF_URL_RE = re.compile(r"^https?://(www\.)?huggingface\.co/", re.I)
MODEL_FILES = (".safetensors", ".gguf", ".bin", "config.json", "adapter_config.json")


class SourceError(Exception):
    """A SOURCE c2 can't send."""


@dataclass
class Source:
    value: Union[str, List[str]]  # what goes in the request's "source"
    links: bool  # signed download links (never printed)

    @property
    def shown(self) -> str:
        """The source as c2 prints it in a command: a repo as is, signed links as a placeholder."""
        return "<the same download links>" if self.links else str(self.value)


def _looks_local(arg: str) -> bool:
    if arg.startswith(("./", "../", "/", "~", ".\\", "..\\", "\\")) or arg in (".", ".."):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", arg):
        return True
    if HF_RE.match(arg) or "://" in arg:
        # a repo id that is also a folder here counts as local only when it holds model files
        if os.path.isdir(arg):
            try:
                return any(f.endswith(MODEL_FILES) for f in os.listdir(arg))
            except OSError:
                return False
        return False
    return os.path.exists(arg)


def parse(args: List[str]) -> Source:
    args = [a.strip() for a in args if a.strip()]
    if not args:
        raise SourceError("Give a Hugging Face repo (such as acme/receipts-9b) or download links.")
    for a in args:
        if _looks_local(a):
            raise SourceError(f"{a} looks like a local path. Deploying from a local folder isn't supported yet: "
                              "push it to a Hugging Face repo or give download links.")
    if len(args) == 1 and (HF_URL_RE.match(args[0]) or not args[0].lower().startswith(("http://", "https://"))):
        if "://" not in args[0] and not HF_RE.match(args[0]):
            raise SourceError(f"{args[0]} isn't a Hugging Face repo id (owner/name, optionally @revision) or a download link.")
        return Source(args[0], links=False)
    for a in args:
        u = urlsplit(a)
        if u.scheme != "https" or not u.hostname:
            raise SourceError("Download links must be https links (with more than one SOURCE, each must be one).")
        if HF_URL_RE.match(a):
            raise SourceError("Give one Hugging Face repo, or download links, not both.")
        if u.query:
            add_secret(u.query)
        add_secret(a)
    return Source(args, links=True)


def default_name_needed(src: Source, name: Optional[str]) -> bool:
    return src.links and not name
