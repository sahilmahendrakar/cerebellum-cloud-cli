"""Turning the API's ``next`` (``{call, person, hint}``) into the one ``next:`` command c2 prints.

Order: a step only a person can take (exit 3; then the user runs their own command again), else the API call
mapped to the c2 command that makes it, else the hint with a fallback command. The table below maps calls to
commands; a call it doesn't know maps to nothing, never to a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from c2.output import Cmd
from c2.text import clean

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,61}[a-z0-9])?$")
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def valid_name(value: object) -> Optional[str]:
    """A model name from the API, only if it is one (so it can go into a command line)."""
    return value if isinstance(value, str) and SLUG_RE.match(value) else None


def valid_source(value: object) -> Optional[str]:
    """A repo id or https link from the API, only if it is one (never an option, a path or two lines)."""
    return _source(value)


def deploy_cmd(source: str, name: Optional[str], review: bool = False, default: Optional[str] = None) -> List[str]:
    """``c2 deploy SOURCE [--name NAME] [--request-review]``.

    ``--name`` is left out only when ``default`` says the API itself gives that name to the source (its
    ``suggested_name``). c2 keeps no copy of the API's naming rule: when it can't tell, it names the model.
    """
    cmd = ["deploy", source]
    if name and name != default:
        cmd += ["--name", name]
    if review:
        cmd.append("--request-review")
    return cmd


_SOURCE_RE = re.compile(r"^(hf:)?[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+(@[A-Za-z0-9._/-]+)?$|^https://[^\s]+$")


def _source(value: object) -> Optional[str]:
    """A source from the API's next call, only if it is a repo id or an https link (never an option or a path)."""
    return value if isinstance(value, str) and len(value) <= 500 and _SOURCE_RE.match(value) else None


def _model_from(path: str, prefix: str) -> Optional[str]:
    rest = path[len(prefix):]
    name = unquote(rest.split("/")[0]) if rest else ""
    return name if SLUG_RE.match(name) else None


def command_for_call(call: Dict[str, Any]) -> Optional[Cmd]:
    """The c2 command that makes an API call, from a small fixed table. None when there is no such command."""
    method = str(call.get("method") or "").upper()
    target = urlsplit(str(call.get("path") or ""))
    path = target.path.rstrip("/")
    query = parse_qs(target.query)
    body = call.get("body") if isinstance(call.get("body"), dict) else {}
    if path.startswith("/v1/models/") and method == "GET":
        name = _model_from(path, "/v1/models/")
        if name:
            return ["status", name, "--wait"] if "wait" in query else ["status", name]
    if path == "/v1/models" and method == "GET":
        return ["status"]
    if path == "/v1/models" and method == "POST":
        source = _source(body.get("source"))
        if source:
            name = body.get("name") if isinstance(body.get("name"), str) and SLUG_RE.match(body["name"]) else None
            return deploy_cmd(source, name, body.get("request_review") is True)
        return None
    # Never a destructive or irreversible step (delete, revoke, sign out, checkout): those are the person's call,
    # made by typing them. A call like that maps to nothing, and the caller's fallback (a read) is printed instead.
    if path.startswith("/v1/models/") and method == "DELETE":
        return None
    if path == "/v1/inspect" and method == "POST":
        source = _source(body.get("source"))
        return ["inspect", source] if source else None
    if path == "/v1/chat/completions" and method == "POST":
        model = body.get("model")
        return ["invoke", model, "Say hello"] if isinstance(model, str) and SLUG_RE.match(model) else None
    if path == "/v1/billing/checkout" and method == "POST":
        return ["billing"]
    if path == "/v1/auth/device" and method == "POST":
        return ["login"]
    if path == "/v1/account" and method == "GET":
        return ["whoami"]
    if path == "/v1/keys" and method == "GET":
        return ["keys", "list"]
    if path == "/v1/keys/current" and method == "DELETE":
        return None
    if path == "/v1/usage" and method == "GET":
        return ["usage"]
    if path == "/v1/requests" and method == "GET":
        model = (query.get("model") or [None])[0]
        return ["logs", model] if model and SLUG_RE.match(model) else None
    return None


def safe_link(link: object) -> Optional[str]:
    """A link fit to show a person: https (http only for this machine) or mailto, one line, no spaces."""
    text = clean(link, 2000)
    if not text or " " in text:
        return None
    u = urlsplit(text)
    if u.scheme == "https" and u.hostname:
        return text
    if u.scheme == "mailto" and "@" in u.path:
        return text
    if u.scheme == "http" and (u.hostname or "") in ("localhost", "127.0.0.1"):
        return text
    return None


@dataclass
class Step:
    kind: str  # "person", "run" or "hint"
    cmd: Optional[Cmd] = None
    ask: Optional[str] = None
    link: Optional[str] = None
    hint: Optional[str] = None
    contact: Optional[str] = None  # a mailto person step: shown, but not a blocking human step


def resolve(nxt: Any, self_cmd: Cmd, fallback: Optional[Cmd] = None,
            adjust: Optional[Callable[[Cmd], Optional[Cmd]]] = None) -> Step:
    """One step from the API's ``next``. ``self_cmd``: the command the user ran (run again after a person acts)."""
    nxt = nxt if isinstance(nxt, dict) else {}
    hint = clean(nxt.get("hint"), 400) or None
    person = nxt.get("person") if isinstance(nxt.get("person"), dict) else None
    contact = None
    if person:
        link = safe_link(person.get("link"))
        ask = clean(person.get("ask"), 300)
        if link and link.startswith("mailto:"):
            contact = link[len("mailto:"):]
        elif link and ask:
            return Step("person", cmd=self_cmd, ask=ask, link=link, hint=hint)
    call = nxt.get("call") if isinstance(nxt.get("call"), dict) else None
    if call:
        cmd = command_for_call(call)
        if cmd and adjust:
            cmd = adjust(cmd)
        if cmd:
            return Step("run", cmd=cmd, hint=hint, contact=contact)
    return Step("hint", cmd=fallback or ["guide", "errors"], hint=hint, contact=contact)


# Fallback commands for error codes whose API answer carries only a hint (or nothing c2 can map).
def other_name(name: str) -> str:
    """A concrete name to try when ``name`` is taken: NAME-2 (NAME-3 after NAME-2, and so on). The API decides."""
    m = re.match(r"^(.*)-(\d{1,6})$", name)
    stem, n = (m.group(1), int(m.group(2)) + 1) if m else (name, 2)
    suffix = f"-{n}"
    return stem[: 63 - len(suffix)].rstrip("-._") + suffix


_TAKEN_RE = re.compile(r"\bcalled ([a-z0-9](?:[a-z0-9._-]{0,61}[a-z0-9])?)\b")


def taken_name(model: Optional[str], message: str) -> Optional[str]:
    """The name a name_taken answer is about: --name when the user gave one, else the one its message names
    (the answer has no field for it), only if it is a valid name."""
    if model and SLUG_RE.match(model):
        return model
    m = _TAKEN_RE.search(message or "")
    return m.group(1) if m else None


def fallback_for(code: str, self_cmd: Cmd, model: Optional[str] = None, source: Optional[str] = None, message: str = "") -> Cmd:
    if code == "name_taken":
        name = taken_name(model, message)
        return ["deploy", source, "--name", other_name(name)] if source and name else ["status"]
    if code in ("model_not_found",):
        return ["status"]
    if code in ("not_deployable", "deploy_failed", "capacity", "server_error", "busy", "rate_limit_exceeded",
                "network_error", "timeout", "bad_response", "management_api_off", "model_unavailable", "stream_interrupted",
                "upstream_unreachable", "upstream_empty", "upstream_bad_json") or code.startswith("upstream_"):
        return list(self_cmd)
    if code in ("repo_not_found",) and source:
        return list(self_cmd)
    if code in ("key_not_found",):
        return ["keys", "list"]
    if code in ("invalid_api_key", "not_signed_in", "key_scope"):
        return ["guide", "auth"]
    if code == "tls_error":
        return ["guide", "errors"]
    return ["guide", "errors"]


def pairs(step: Step) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    if step.hint:
        out.append(("hint", step.hint))
    if step.kind == "person":
        out += [("ask", step.ask or ""), ("link", step.link or "")]
    if step.contact:
        out.append(("contact", step.contact))
    return out
