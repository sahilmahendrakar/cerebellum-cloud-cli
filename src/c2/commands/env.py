"""env and keys: write the endpoint and an inference key into a dotenv file (POST /v1/keys), list and revoke keys."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

from c2 import dotenv, fmt, lock
from c2.auth import TOKEN_RE
from c2.config import is_local
from c2.context import Ctx
from c2.fmt import lst, s
from c2.http import ApiError, NetError
from c2.nextstep import UUID_RE, valid_name
from c2.output import Raw, Result, fail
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


def _safe_target(ctx: Ctx, path: str, other: List[Any]) -> tuple[dotenv.Dotenv, dotenv.GitState]:
    f = _load(path)
    g = dotenv.git_state(path)
    if g.error:
        raise fail("file_error", f"{g.error}. No key was made.",
                   hint="Fix git for this folder (git status shows the problem), then run the same command again.",
                   next=list(ctx.self_cmd))
    if g.tracked:
        raise fail("file_tracked", f"{path} is tracked by git, so a key written there could be committed.",
                   hint=f"Untrack it (git rm --cached {path}) and add it to .gitignore, or write to another file.",
                   next=other)
    return f, g


def _preflight(ctx: Ctx, path: str) -> None:
    """Before any key is made: the file can be written (its folder exists and takes a new file)."""
    try:
        dotenv.writable(path)
    except dotenv.DotenvError as e:
        raise fail(e.code, f"{e.message} No key was made.", next=list(ctx.self_cmd)) from None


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

    f, g = _safe_target(ctx, path, ["env", name, "--write", ".env.local"])
    values = {URL_VAR: base_url, MODEL_VAR: model}
    for k, v in values.items():
        if not dotenv.VALUE_RE.match(v) or (k == URL_VAR and not _safe_url(v)):
            raise fail("bad_response", f"The API's value for {k} isn't safe to write into a dotenv file.",
                       next=["status", name])
    made = None
    with _locked(ctx, path):
        f = _load(path)  # again, inside the lock: a run that held it before may have written a key meanwhile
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
    r.add("gitignore", dotenv.gitignore_line(path, g))
    if status != "ready":
        r.add("status", f"{model} is {status}")
        r.next = ["status", name, "--wait"]
    r.data = {"file": os.path.abspath(path), "variables": names, "changed": changed,
              "key": {"created": made is not None, "id": s(made, "id") if made else None, "name": s(made, "name") if made else None},
              "gitignore": {"repo": g.repo, "ignored": g.ignored}, "model_status": status}
    return r


def keys_list(ctx: Ctx) -> Result:
    try:
        body = ctx.call("GET", "/keys").body
    except ApiError as e:
        raise ctx.api_failure(e) from None
    keys = [k for k in lst(body, "data") if isinstance(k, dict)]
    fields = ("id", "name", "kind", "status", "current", "created_at", "last_used_at", "expires_at", "last4")
    shown = [{k: x.get(k) for k in fields} for x in keys]
    r = Result(status="listed", data={"keys": shown}, next=["keys", "create", "NAME", "--write", ".env"])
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
    r.next = ["keys", "revoke", Raw("<ID>")]
    return r


def keys_create(ctx: Ctx, name: str, path: str) -> Result:
    f, g = _safe_target(ctx, path, ["keys", "create", name, "--write", ".env.local"])
    with _locked(ctx, path):
        f = _load(path)
        if f.get(KEY_VAR):
            r = Result(status="kept", next=["keys", "list"])
            r.add("key", f"kept: {path} already has {KEY_VAR}, so no key was made")
            r.add("gitignore", dotenv.gitignore_line(path, g))
            r.data = {"file": os.path.abspath(path), "key": {"created": False}}
            return r
        _preflight(ctx, path)
        made = _new_key(ctx, name)
        tightened = _write(ctx, f, {KEY_VAR: made["key"]}, made)
    r = Result(status="written", next=["keys", "list"])
    r.add("wrote", f"{path} ({KEY_VAR})")
    r.add("key", f'created "{s(made, "name") or name}", inference only, not shown')
    if tightened:
        r.add("mode", f"{path} was readable by others; it is now 0600")
    r.add("gitignore", dotenv.gitignore_line(path, g))
    r.data = {"file": os.path.abspath(path), "key": {"created": True, "id": s(made, "id"), "name": s(made, "name")},
              "gitignore": {"repo": g.repo, "ignored": g.ignored}}
    return r


def keys_revoke(ctx: Ctx, key_id: str) -> Result:
    try:
        ctx.call("DELETE", f"/keys/{key_id}")
    except ApiError as e:
        raise ctx.api_failure(e) from None
    r = Result(status="revoked", data={"id": key_id, "revoked": True}, next=["keys", "list"])
    r.add("revoked", key_id)
    return r

