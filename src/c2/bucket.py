"""``s3://`` and ``gs://`` paths: c2 turns one into presigned https links on this machine.

The API takes download links, not bucket paths, and c2 holds no cloud credentials. So the person's own tool does
the work with the sign-in it already has: the AWS CLI (``aws``) lists and presigns S3 objects, ``gcloud`` lists
and signs Cloud Storage objects. c2 runs the tool, reads the links from its output, and sends them to the API
exactly like links typed by hand. It never reads, prints or stores a credential, and it never prints a link: each
one is registered as a secret before anything else can see it. The links are read-only, cover only the files
they name, and stop working after ``HOURS`` hours.

A path names one file (an archive, or a single weights file) or a folder. For a folder c2 takes the files
directly in it, the way a Hugging Face repo holds its files side by side; the API's own limits then apply.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from c2.text import add_secret, clean

HOURS = 12  # how long the links work: the import must start within it (a deploy run again makes fresh ones)
MAX_FILES = 64  # the API's limit on links in one source
LIST_LIMIT = 1000
PATH_RE = re.compile(r"^(s3|gs)://([a-z0-9][a-z0-9._-]{1,220}[a-z0-9])(?:/(.*))?$", re.I | re.S)
ARCHIVE_RE = re.compile(r"\.(tar|tar\.gz|tgz|zip)$", re.I)
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,61}[a-z0-9])?$")
TOOLS = {"s3": ("aws", "the AWS CLI"), "gs": ("gcloud", "the gcloud CLI")}

BATCH_UNSAFE = re.compile(r'["%&|<>^!\r\n]')

Runner = Callable[..., Any]


def _is_batch(tool: str) -> bool:
    return os.name == "nt" and tool.lower().endswith((".cmd", ".bat"))


class BucketError(Exception):
    """A path c2 couldn't turn into links. ``reason`` is a fixed word; ``message`` and ``hint`` are for the person."""

    def __init__(self, reason: str, message: str, hint: str = ""):
        super().__init__(message)
        self.reason, self.message, self.hint = reason, message, hint


@dataclass(frozen=True)
class BucketPath:
    scheme: str  # "s3" or "gs"
    bucket: str
    key: str  # "" for the bucket's root; a file's key, or a folder's prefix with or without the last "/"

    @property
    def shown(self) -> str:
        return f"{self.scheme}://{self.bucket}" + (f"/{self.key}" if self.key else "")

    @property
    def store(self) -> str:
        return "S3" if self.scheme == "s3" else "Cloud Storage"


def looks_like(arg: str) -> bool:
    return arg[:5].lower() in ("s3://", "gs://")


def parse(arg: str) -> BucketPath:
    """``s3://bucket/key`` or ``gs://bucket/key``. Raises ValueError with a sentence for the person."""
    m = PATH_RE.match(arg)
    if not m:
        raise ValueError(f"{clean(arg, 80)} isn't a bucket path: write s3://bucket/folder or gs://bucket/folder.")
    key = m.group(3) or ""
    if len(key) > 900 or any(ord(c) < 32 or ord(c) == 127 for c in key):
        raise ValueError("That bucket path is too long or holds a control character.")
    if "?" in key or "#" in key:
        raise ValueError("A bucket path can't hold ? or #. For a link that is already signed, give the whole https link.")
    scheme = m.group(1).lower()
    if scheme == "gs" and re.search(r"[*\[\]]", key):
        raise ValueError("A gs:// path can't hold *, [ or ]: gcloud reads them as wildcards.")
    return BucketPath(scheme, m.group(2), key)


def default_name(p: BucketPath) -> Optional[str]:
    """A model name from the path's last part (``s3://b/models/receipts-9b/`` gives receipts-9b), or None."""
    last = p.key.rstrip("/").rsplit("/", 1)[-1]
    last = ARCHIVE_RE.sub("", last)
    last = re.sub(r"\.(safetensors|gguf)$", "", last, flags=re.I).lower()
    return last if SLUG_RE.match(last) else None


# ------------------------------------------------------------------------------------------------ running the tool


def _tool_env(env: Mapping[str, str]) -> Dict[str, str]:
    """The tool's environment: the person's own (its sign-in lives there), with paging and prompts off."""
    out = dict(env)
    out.update({"AWS_PAGER": "", "CLOUDSDK_CORE_DISABLE_PROMPTS": "1", "CLOUDSDK_PAGER": ""})
    return out


def _why(text: str) -> str:
    """The tool's own reason from its stderr, cleaned: gcloud's ERROR: line, else the last line (no sign-in,
    no access, no such bucket)."""
    lines = [ln.strip() for ln in str(text or "").replace("\r", "\n").split("\n") if ln.strip()]
    for ln in lines:
        if ln.startswith("ERROR:"):
            return clean(ln, 300)
    return clean(lines[-1], 300) if lines else ""


def _run(run: Runner, argv: Sequence[str], env: Mapping[str, str], timeout: float) -> Tuple[int, str, str]:
    """(exit code, stdout, stderr). Never through a shell; stdin closed; the output is only ever read here."""
    if _is_batch(argv[0]) and any(BATCH_UNSAFE.search(a) for a in argv[1:]):
        # Windows runs a .cmd or .bat tool (gcloud.cmd) through cmd.exe, which reads these characters as syntax
        # even inside an argument. A bucket or file name that holds one is refused, never passed on.
        raise BucketError("odd_name", "A bucket or file name holds a character (one of \" % & | < > ^ !) that can't be passed "
                          f"to {os.path.basename(argv[0])} safely on Windows.",
                          "Rename the file, or make the links yourself and give c2 the https links.")
    try:
        p = run(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_tool_env(env),
                timeout=max(1.0, timeout), check=False)
    except subprocess.TimeoutExpired:
        return 124, "", f"{os.path.basename(argv[0])} did not answer within {int(timeout)} seconds"
    except OSError as e:
        return 127, "", f"{os.path.basename(argv[0])} could not be run: {e.strerror or e}"
    dec = lambda b: b.decode("utf-8", "replace") if isinstance(b, (bytes, bytearray)) else str(b or "")  # noqa: E731
    return int(p.returncode), dec(p.stdout), dec(p.stderr)


def _json(text: str) -> Any:
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        return None


def _pick(p: BucketPath, objects: List[Tuple[str, int]]) -> Tuple[List[str], int]:
    """The keys to sign from a listing under the path's key, and how many nested files were left out.

    The object named exactly by the path, if there is one. Otherwise the files directly in the folder: folder
    markers (size 0, or a key ending in "/") are skipped, and files in sub-folders are counted, not taken.
    """
    if p.key and not p.key.endswith("/") and any(k == p.key for k, _ in objects):
        return [p.key], 0
    prefix = p.key if (not p.key or p.key.endswith("/")) else p.key + "/"
    keys: List[str] = []
    nested = 0
    for k, size in objects:
        if not k.startswith(prefix):
            continue
        rest = k[len(prefix):]
        if not rest or rest.endswith("/"):
            continue
        if "/" in rest:
            nested += 1
        elif size != 0:
            keys.append(k)
    return sorted(keys), nested


def _check_link(link: str, p: BucketPath) -> str:
    link = link.strip()
    u = urlsplit(link)
    if u.scheme != "https" or not u.hostname or not u.query or any(c.isspace() for c in link) or len(link) > 4096:
        raise BucketError("cannot_sign", f"{TOOLS[p.scheme][1]} answered with something that isn't a signed https link.")
    add_secret(u.query)
    add_secret(link)
    return link


# ------------------------------------------------------------------------------------------------ S3


def _s3_list(p: BucketPath, aws: str, env: Mapping[str, str], run: Runner, timeout: float) -> List[Tuple[str, int]]:
    argv = [aws, "s3api", "list-objects-v2", "--bucket", p.bucket, f"--prefix={p.key}", "--max-items", str(LIST_LIMIT),
            "--output", "json"]
    code, out, err = _run(run, argv, env, timeout)
    if code != 0:
        raise BucketError("tool_failed", f"The AWS CLI couldn't list {p.shown}: {_why(err) or f'exit {code}'}",
                          "Check that `aws` is signed in on this machine and may read the bucket (aws sts get-caller-identity).")
    body = _json(out)
    rows = body.get("Contents") if isinstance(body, dict) else None
    return [(str(o.get("Key")), int(o.get("Size") or 0)) for o in (rows or []) if isinstance(o, dict) and isinstance(o.get("Key"), str)]


def _s3_region(p: BucketPath, aws: str, env: Mapping[str, str], run: Runner, timeout: float) -> Optional[str]:
    """The bucket's region, so the links are signed for it. None when the tool may not say: its default is used."""
    code, out, _ = _run(run, [aws, "s3api", "get-bucket-location", "--bucket", p.bucket, "--output", "json"], env, timeout)
    body = _json(out) if code == 0 else None
    if not isinstance(body, dict) or "LocationConstraint" not in body:
        return None
    loc = body["LocationConstraint"]
    if loc in (None, ""):
        return "us-east-1"
    if loc == "EU":
        return "eu-west-1"
    return loc if isinstance(loc, str) and re.fullmatch(r"[a-z0-9-]{4,30}", loc) else None


def _s3_links(p: BucketPath, keys: List[str], aws: str, env: Mapping[str, str], run: Runner, timeout: float) -> List[str]:
    region = _s3_region(p, aws, env, run, min(timeout, 15))

    def sign(key: str) -> str:
        argv = [aws, "s3", "presign", f"s3://{p.bucket}/{key}", "--expires-in", str(HOURS * 3600)]
        code, out, err = _run(run, argv + (["--region", region] if region else []), env, timeout)
        if code != 0:
            raise BucketError("cannot_sign", f"The AWS CLI couldn't make a link for a file in {p.shown}: {_why(err) or f'exit {code}'}",
                              "Check the sign-in with aws sts get-caller-identity.")
        return _check_link(out, p)

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(sign, keys))


# ------------------------------------------------------------------------------------------------ Cloud Storage


def _gs_list(p: BucketPath, gcloud: str, env: Mapping[str, str], run: Runner, timeout: float) -> List[Tuple[str, int]]:
    argv = [gcloud, "storage", "objects", "list", f"gs://{p.bucket}/{p.key}**", "--format=json(name,size)", f"--limit={LIST_LIMIT}"]
    code, out, err = _run(run, argv, env, timeout)
    if code != 0:
        if re.search(r"matched no objects", err, re.I):
            return []  # gcloud's way to say the folder is empty; a missing bucket or no access reads differently
        raise BucketError("tool_failed", f"gcloud couldn't list {p.shown}: {_why(err) or f'exit {code}'}",
                          "Check that `gcloud` is signed in on this machine and may read the bucket (gcloud auth list).")
    rows = _json(out)
    out_rows: List[Tuple[str, int]] = []
    for o in rows if isinstance(rows, list) else []:
        if isinstance(o, dict) and isinstance(o.get("name"), str):
            try:
                size = int(o.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            out_rows.append((o["name"], size))
    return out_rows


def _gs_links(p: BucketPath, keys: List[str], gcloud: str, env: Mapping[str, str], run: Runner, timeout: float) -> List[str]:
    argv = [gcloud, "storage", "sign-url", *[f"gs://{p.bucket}/{k}" for k in keys], f"--duration={HOURS}h", "--http-verb=GET",
            "--format=json(signed_url)"]
    code, out, err = _run(run, argv, env, timeout)
    rows = _json(out) if code == 0 else None
    links = [r.get("signed_url") for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    if code != 0 or len(links) != len(keys) or not all(isinstance(x, str) for x in links):
        raise BucketError(
            "cannot_sign", f"gcloud couldn't sign links for {p.shown}: {_why(err) or 'it gave no links'}",
            "Signing needs a service account. Sign in as one, or set CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT to one "
            "you may act as (it needs to read the bucket), then run the same command again.")
    return [_check_link(str(x), p) for x in links]


# ------------------------------------------------------------------------------------------------ the one entry


@dataclass
class Resolved:
    links: List[str]
    files: int
    nested: int  # files in sub-folders that were left out
    tool: str  # "aws" or "gcloud"


def resolve(p: BucketPath, env: Mapping[str, str], budget_s: float = 40.0, run: Runner = subprocess.run,
            which: Callable[..., Optional[str]] = shutil.which) -> Resolved:
    """Lists the path and signs each file with the person's own tool. Raises BucketError."""
    name, label = TOOLS[p.scheme]
    tool = which(name, path=env.get("PATH"))
    if not tool:
        # Both tools sign one file per link, and gcloud refuses a folder. aws s3 presign's links last 1 hour unless told.
        one = bool(ARCHIVE_RE.search(p.key) or re.search(r"\.(safetensors|gguf|bin)$", p.key, re.I))
        url = p.shown if one else p.shown.rstrip("/") + "/FILE"
        make = (f"aws s3 presign {url} --expires-in 7200" if p.scheme == "s3" else f"gcloud storage sign-url {url} --duration=2h")
        raise BucketError(
            "tool_missing", f"{p.scheme}:// paths need {label} (`{name}`) on this machine, and it isn't on the PATH.",
            f"Install it and sign in, or make {'the link' if one else 'a link for each file in the folder'} yourself ({make}) "
            "and give c2 the https links.")
    each = max(5.0, min(30.0, budget_s / 2))
    objects = (_s3_list if p.scheme == "s3" else _gs_list)(p, tool, env, run, each)
    keys, nested = _pick(p, objects)
    if not keys:
        extra = f" ({nested} files are in sub-folders, which aren't read.)" if nested else ""
        raise BucketError("no_files", f"No files at {p.shown}.{extra}",
                          "Give the folder that holds the model's files (config.json, the weights, the tokenizer), or one archive.")
    if len(keys) > MAX_FILES:
        raise BucketError("too_many_files", f"{p.shown} holds {len(keys)} files; a deploy takes at most {MAX_FILES} links.",
                          "Pack the folder into one .tar archive, upload it, and give its path.")
    links = (_s3_links if p.scheme == "s3" else _gs_links)(p, keys, tool, env, run, each)
    return Resolved(links, len(keys), nested, name)
