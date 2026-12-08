"""env and keys: write the endpoint and an inference key into a dotenv file (POST /v1/keys), list and revoke keys."""

from __future__ import annotations

import os
import secrets
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

from c2 import dotenv, fmt, lock
from c2.auth import TOKEN_RE
from c2.config import is_local
from c2.context import Ctx, why_not_a_person
from c2.fmt import lst, s
from c2.http import ApiError, NetError
from c2.nextstep import UUID_RE, valid_name
from c2.output import USAGE, Result, fail
from c2.text import add_secret, clean

KEY_VAR, URL_VAR, MODEL_VAR = "CEREBELLUM_API_KEY", "CEREBELLUM_BASE_URL", "CEREBELLUM_MODEL"


def _safe_url(url: str) -> bool:
    """https anywhere, http only to this machine: the app will send the key to this URL."""
    parts = urlsplit(url)
    if parts.username or parts.password or not parts.hostname:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and is_local(parts.hostname))


def _load(path: str) -> dotenv.Dotenv:
    try:
        return dotenv.load(path)
    except dotenv.DotenvError as e:
        raise fail(e.code, e.message, next=["guide", "call"]) from None
    except OSError as e:
        raise fail("file_error", f"Couldn't read {path}: {e.strerror or e}", next=["guide", "call"]) from None


def _safe_target(ctx: Ctx, path: str, other: List[Any]) -> None:
    """Before the lock: the file is one c2 will edit, and git can answer for it and doesn't track it."""
    _load(path)
    g = dotenv.git_state(path)
    if g.error:
        raise fail("file_error", f"{g.error}. No key was made.",
                   hint="Fix git for this folder (git status shows the problem), then run the same command again.",
                   next=list(ctx.self_cmd))
    if g.tracked:
        raise fail("file_tracked", f"{path} is tracked by git, so a key written there could be committed.",
                   hint=f"Untrack it (git rm --cached {path}) and add it to .gitignore, or write to another file.",
                   next=other)


def _preflight(ctx: Ctx, path: str) -> None:
    """Before any key is made: the file can be written (its folder exists and takes a new file)."""
    try:
        dotenv.writable(path)
    except dotenv.DotenvError as e:
        raise fail(e.code, f"{e.message} No key was made.", next=list(ctx.self_cmd)) from None


def _keep_out_of_git(ctx: Ctx, path: str, other: List[Any]) -> dotenv.Ignored:
    """Inside the file's lock, before any key is made: git ignores the file, or c2 makes it ignore it, or nothing
    happens (file_not_ignored). Outside a repository nothing changes."""
    _safe_target(ctx, path, other)  # again, inside the lock
    try:
        return dotenv.ensure_ignored(path, wait_s=max(1.0, min(20.0, ctx.budget.remaining() - 10)))
    except lock.Busy:
        raise fail("file_busy", f"Another c2 run is editing .gitignore for {path}. No key was made.",
                   hint="Wait for it to finish, then run the same command again.", next=list(ctx.self_cmd)) from None
    except dotenv.NotIgnored as e:
        gi = _shown(e.gitignore) if e.gitignore else ".gitignore"
        if e.bad_name:
            raise fail("file_not_ignored", f"{path} isn't ignored by git, and c2 can't add it to {gi}: {e.why}. No key was made.",
                       hint="Write to a file with a plain name, such as .env.local.", next=other) from None
        if e.line is None:
            raise fail("file_not_ignored", f"{path} isn't ignored by git, and c2 can't add it to .gitignore: {e.why}. "
                       "No key was made.", hint="Fix git for this folder (git status shows the problem), then run the same "
                       "command again.", next=list(ctx.self_cmd)) from None
        undone = " c2 took its line out again." if e.removed else ""
        rule = f" The rule that wins: {e.rule}." if e.rule else ""
        raise fail("file_not_ignored", f"{path} isn't ignored by git and c2 couldn't make it so: {e.why}.{undone}{rule} "
                   "No key was made.",
                   hint=f"Add the line {e.line} to {gi} and remove the rule that un-ignores the file (git check-ignore -v -n "
                   f"{path} names it), then run the same command again." if e.overruled else
                   f"Add the line {e.line} to {gi} by hand, then run the same command again.",
                   next=list(ctx.self_cmd), gitignore_line=e.line) from None


def _shown(path: str) -> str:
    try:
        return os.path.relpath(path)
    except ValueError:  # another drive on Windows
        return path


def _gitignore(path: str, ig: dotenv.Ignored) -> str:
    if ig.added and ig.gitignore:
        return f"added {ig.line} to {_shown(ig.gitignore)}"
    return dotenv.gitignore_line(path, ig.state)


def _gitignore_data(ig: dotenv.Ignored) -> Dict[str, Any]:
    return {"repo": ig.state.repo, "ignored": ig.state.ignored, "added": ig.added}


@contextmanager
def _locked(ctx: Ctx, path: str) -> Iterator[None]:
    """One run at a time makes a key for this file: a second run waits, then finds the key the first one wrote."""
    try:
        with lock.held(dotenv.lock_path(path), wait_s=max(1.0, min(20.0, ctx.budget.remaining() - 10))):
            yield
    except lock.Busy:
        raise fail("file_busy", f"Another c2 run is writing {path}. No key was made.",
                   hint="Wait for it to finish, then run the same command again.", next=list(ctx.self_cmd)) from None
    except OSError as e:
        raise fail("file_error", f"Couldn't lock {path}: {e.strerror or e}. No key was made.", next=list(ctx.self_cmd)) from None


def _new_key(ctx: Ctx, name: str) -> Dict[str, Any]:
    try:
        body = ctx.call("POST", "/keys", body={"name": name[:60]}, timeout=20, idempotent=True).body
    except ApiError as e:
        raise ctx.api_failure(e) from None
    body = body if isinstance(body, dict) else {}
    key = body.get("key")
    if not isinstance(key, str) or not TOKEN_RE.match(key) or not dotenv.VALUE_RE.match(key):
        kid = body.get("id") if isinstance(body.get("id"), str) else None
        revoked = _revoke_quietly(ctx, kid)
        why = "The API made a key but its answer held no usable secret." + (" That key was revoked." if revoked else "")
        raise fail("bad_response", why, next=["keys", "list"])
    add_secret(key)
    return body


def _revoke_quietly(ctx: Ctx, kid: Optional[str]) -> bool:
    """Best effort: revoke a key this run made but couldn't use. True when the API confirmed it."""
    if not kid or not UUID_RE.fullmatch(kid):
        return False
    try:
        ctx.call("DELETE", f"/keys/{kid}", timeout=15)
        return True
    except (ApiError, NetError):
        return False


def _write(ctx: Ctx, f: dotenv.Dotenv, values: Dict[str, str], made: Optional[Dict[str, Any]]) -> bool:
    try:
        return dotenv.write(f, values, tighten=KEY_VAR in values)
    except (OSError, dotenv.DotenvError) as e:
        msg = getattr(e, "message", None) or getattr(e, "strerror", None) or str(e)
        if made:
            kid = s(made, "id")
            if _revoke_quietly(ctx, kid):
                raise fail("file_error", f"A new key was made but couldn't be written to {f.path}: {msg} The key was revoked, "
                           "so nothing is left behind.", hint="Fix the file, then run the same command again.",
                           next=list(ctx.self_cmd), key_id=kid) from None
            raise fail("file_error", f"A new key was made but couldn't be written to {f.path}: {msg} It couldn't be revoked "
                       f"either: revoke key {kid or '(unknown id)'} on the Keys page or with c2 keys revoke.",
                       hint="The key was never shown, so it can't leak from here.", next=["keys", "list"], key_id=kid) from None
        raise fail("file_error", f"Couldn't write {f.path}: {msg}", next=list(ctx.self_cmd)) from None


def env(ctx: Ctx, name: str, path: Optional[str], new_key: bool) -> Result:
    try:
        m = ctx.call("GET", f"/models/{name}").body
    except ApiError as e:
        raise ctx.api_failure(e) from None
    m = m if isinstance(m, dict) else {}
    model = valid_name(m.get("name")) or name
    base_url = s(m, "base_url") or ctx.api
    status = s(m, "status") or "unknown"
    if not path:
        r = Result(status="shown", data={"base_url": base_url, "model": model, "model_status": status})
        r.add("base_url", base_url).add("model", model)
        if status != "ready":
            r.add("status", status)
        r.next = ["env", name, "--write", ".env"]
        return r

    other = ["env", name, "--write", ".env.local"]
    _safe_target(ctx, path, other)
    values = {URL_VAR: base_url, MODEL_VAR: model}
    for k, v in values.items():
        if not dotenv.VALUE_RE.match(v) or (k == URL_VAR and not _safe_url(v)):
            raise fail("bad_response", f"The API's value for {k} isn't safe to write into a dotenv file.",
                       next=["status", name])
    made = None
    with _locked(ctx, path):
        f = _load(path)  # again, inside the lock: a run that held it before may have written a key meanwhile
        ig = _keep_out_of_git(ctx, path, other)
        existing = f.get(KEY_VAR)
        if not (existing and not new_key):
            _preflight(ctx, path)
        if existing and not new_key:
            key_line = "kept the existing key (--new-key makes a new one)"
        else:
            made = _new_key(ctx, f"{model}-app")
            values[KEY_VAR] = made["key"]
            key_line = f'created "{s(made, "name") or model + "-app"}", inference only, not shown'
            if existing:
                key_line += "; the old key stays active until revoked (c2 keys list)"
        names = [k for k in (KEY_VAR, URL_VAR, MODEL_VAR) if k in values]
        changed = f.render(values) != f.text or not f.exists
        tightened = _write(ctx, f, values, made) if changed else False
    r = Result(status="written", next=["guide", "call"])
    r.add("wrote", f"{path} ({', '.join(names)})" if changed else f"{path} (already up to date)")
    r.add("key", key_line)
    if tightened:
        r.add("mode", f"{path} was readable by others; it is now 0600")
    r.add("gitignore", _gitignore(path, ig))
    if status != "ready":
        r.add("status", f"{model} is {status}")
        r.next = ["status", name, "--wait"]
    r.data = {"file": os.path.abspath(path), "variables": names, "changed": changed,
              "key": {"created": made is not None, "id": s(made, "id") if made else None, "name": s(made, "name") if made else None},
              "gitignore": _gitignore_data(ig), "model_status": status}
    return r


def keys_list(ctx: Ctx) -> Result:
    try:
        body = ctx.call("GET", "/keys").body
    except ApiError as e:
        raise ctx.api_failure(e) from None
    keys = [k for k in lst(body, "data") if isinstance(k, dict)]
    fields = ("id", "name", "kind", "status", "current", "created_at", "last_used_at", "expires_at", "last4")
    shown = [{k: x.get(k) for k in fields} for x in keys]
    r = Result(status="listed", data={"keys": shown}, next=["status"])
    if not keys:
        r.add("keys", "none")
        return r
    rows = [["ID", "NAME", "KIND", "STATUS", "CREATED", "LAST USED", "EXPIRES"]]
    for k in keys[:20]:
        status = (s(k, "status") or "?") + (" (this one)" if k.get("current") is True else "")
        rows.append([s(k, "id") or "?", clean(s(k, "name"), 40) or "-", s(k, "kind") or "?", status, fmt.date(k.get("created_at")),
                     fmt.date(k.get("last_used_at")), fmt.date(k.get("expires_at")) if k.get("expires_at") else "never"])
    r.add_table("keys", rows)
    if len(keys) > 20:
        r.add("more", f"{len(keys) - 20} more keys (c2 keys list --json lists all)")
    return r


def keys_create(ctx: Ctx, name: str, path: str) -> Result:
    other = ["keys", "create", name, "--write", ".env.local"]
    _safe_target(ctx, path, other)
    with _locked(ctx, path):
        f = _load(path)
        ig = _keep_out_of_git(ctx, path, other)
        if f.get(KEY_VAR):
            r = Result(status="kept", next=["keys", "list"])
            r.add("key", f"kept: {path} already has {KEY_VAR}, so no key was made")
            r.add("gitignore", _gitignore(path, ig))
            r.data = {"file": os.path.abspath(path), "key": {"created": False}, "gitignore": _gitignore_data(ig)}
            return r
        _preflight(ctx, path)
        made = _new_key(ctx, name)
        tightened = _write(ctx, f, {KEY_VAR: made["key"]}, made)
    r = Result(status="written", next=["keys", "list"])
    r.add("wrote", f"{path} ({KEY_VAR})")
    r.add("key", f'created "{s(made, "name") or name}", inference only, not shown')
    if tightened:
        r.add("mode", f"{path} was readable by others; it is now 0600")
    r.add("gitignore", _gitignore(path, ig))
    r.data = {"file": os.path.abspath(path), "key": {"created": True, "id": s(made, "id"), "name": s(made, "name")},
              "gitignore": _gitignore_data(ig)}
    return r


def keys_show(ctx: Ctx, name: str) -> Result:
    """c2 keys create NAME --show: a new key printed once, to a person at a terminal (cli checks that before any
    call). The key is on one line of stdout and nowhere else: not in --json, a file, next: or debug output."""
    why = why_not_a_person(ctx.env, ctx.printer.json_mode)
    if why:  # cli checked this already; checked again here, so no path can print a key to anyone else
        raise fail("usage", f"--show prints a key only to a person at a terminal, and {why}. No key was made.",
                   exit=USAGE, next=["keys", "create", name, "--write", ".env"])
    made = _new_key(ctx, name)
    key, kid = made["key"], s(made, "id")
    shown_name = s(made, "name") or name
    stand_in = _stand_in(key)
    revoke = ["keys", "revoke", kid] if kid and UUID_RE.fullmatch(kid) else ["keys", "list"]
    r = Result(status="shown", next=["keys", "list"])
    r.add_raw("key", stand_in)
    r.add("id", kid or "unknown")
    r.add("name", shown_name)
    r.add("revoke", ctx.printer.command(revoke))
    r.add("note", "Shown only this time: c2 can't show it again.")
    r.data = {"key": {"created": True, "id": kid, "name": shown_name}}
    r.human = {"headline": ("ok", f'Created the key "{clean(shown_name, 60)}"', ""), "skip": ["name"], "quiet": True}
    if ctx.printer.reveal(r, key, stand_in):
        return r
    revoked = _revoke_quietly(ctx, kid)
    message = ("A new key was made but couldn't be printed. " +
               ("It was revoked, so nothing is left behind." if revoked else
                f"It couldn't be revoked either: revoke key {kid or '(unknown id)'} with c2 keys revoke or on the Keys page."))
    ctx.printer.note(message)  # stdout may be gone: say it where the person can still see it
    raise fail("file_error", message, next=list(ctx.self_cmd) if revoked else ["keys", "list"], key_id=kid)


def _stand_in(key: str) -> str:
    """A placeholder at least as long as the key, laid out in its place; nothing else on the screen can hold it."""
    return ("C2SHOWN" + secrets.token_hex(max(16, len(key))))[:max(len(key), 24)]


def keys_revoke(ctx: Ctx, key_id: str) -> Result:
    try:
        ctx.call("DELETE", f"/keys/{key_id}")
    except ApiError as e:
        raise ctx.api_failure(e) from None
    r = Result(status="revoked", data={"id": key_id, "revoked": True}, next=["keys", "list"])
    r.add("revoked", key_id)
    return r

