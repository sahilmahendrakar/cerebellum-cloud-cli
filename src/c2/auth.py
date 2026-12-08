"""Sign-in: which key a command uses, and link sign-in (the OAuth device flow, RFC 8628) when there is none.

Key order: ``C2_API_KEY`` (used as is, never saved), then the key saved for this exact API URL. Without one:

- an agent, CI, or no terminal: c2 asks the API for a code (``POST /v1/auth/device``), keeps it in
  ``pending.json`` and exits 3 with the link. The next run of any command collects the key
  (``POST /v1/auth/token``) and carries on in the same run.
- a person at a terminal: c2 shows the link and polls until the person approves, then carries on.

A saved key the API calls invalid is dropped and sign-in starts again, once per run.
"""

from __future__ import annotations

import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, Iterator, Optional
from urllib.parse import urlsplit

from c2 import __version__, browser, lock, ui
from c2.agent import device_name, known_agent
from c2.credentials import UnsafeFile, ensure_dir
from c2.fmt import minutes, parse_time
from c2.http import ApiError, NetError
from c2.nextstep import safe_link
from c2.output import NEEDS_PERSON, Exit, Result, fail
from c2.text import add_secret, clean

if TYPE_CHECKING:
    from c2.context import Ctx

# One sentence an agent passes on as is. The code is in it as well as on its own line: from another network than the
# one c2 runs on (an agent in the cloud, a phone), the approve page asks the person to type it.
ASK = "Open the link and press Approve. If the page asks for a code, it is {code}. New here? Sign up on the same page."
ASK_NO_CODE = "Open the link and press Approve. New here? Sign up on the same page."
USER_CODE_RE = re.compile(r"^[A-Z]{4}-[A-Z]{4}$")
OFF_HINT = "Sign-in by link is off. A management key in C2_API_KEY works without it (c2 guide auth)."
DENIED_ASK = "The sign-in was denied in the browser. Ask the person whether to try again."
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,512}$")
SIGN_IN_CODES = ("invalid_api_key", "not_signed_in")


def env_key(ctx: Ctx) -> Optional[str]:
    raw = ctx.env.get("C2_API_KEY")
    if raw is None or raw.strip() == "":
        return None
    key = raw.strip()
    if not TOKEN_RE.match(key):
        raise fail("invalid_api_key", "C2_API_KEY isn't a key: it should look like cb_mk_ followed by letters and digits.",
                   next=["guide", "auth"])
    add_secret(key)
    return key


def saved(ctx: Ctx) -> Optional[Dict[str, Any]]:
    entry = ctx.credentials.get(ctx.api)
    key = entry.get("api_key") if entry else None
    if not isinstance(key, str) or not TOKEN_RE.match(key):
        return None
    add_secret(key)
    expires = parse_time(entry.get("expires_at"))
    if expires and expires <= datetime.now(timezone.utc):
        ctx.printer.note("The saved sign-in has expired. Starting sign-in again.")
        forget(ctx)
        return None
    return entry


def forget(ctx: Ctx) -> None:
    try:
        ctx.credentials.put(ctx.api, None)
    except (UnsafeFile, OSError) as e:
        ctx.printer.note(f"Couldn't remove the saved key: {e}")


def save(ctx: Ctx, body: Dict[str, Any]) -> str:
    key = body.get("api_key")
    if not isinstance(key, str) or not TOKEN_RE.match(key):
        raise fail("bad_response", "The sign-in answer held no usable key.", next=list(ctx.self_cmd))
    add_secret(key)
    account = body.get("account") if isinstance(body.get("account"), dict) else {}
    entry = {
        "api_key": key,
        "key_id": body.get("key_id") if isinstance(body.get("key_id"), str) else None,
        "kind": body.get("kind") if isinstance(body.get("kind"), str) else None,
        "expires_at": body.get("expires_at") if isinstance(body.get("expires_at"), str) else None,
        "account_id": account.get("id") if isinstance(account.get("id"), str) else None,
        "email": clean(account.get("email"), 200) or None,
        "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        ctx.credentials.put(ctx.api, entry)
    except (UnsafeFile, OSError) as e:
        raise fail("credentials_unwritable", f"Signed in, but the key couldn't be saved: {e}",
                   next=["guide", "auth"], hint="Fix the config folder (or set C2_CONFIG_DIR), then sign in again.") from None
    # who approved it: a stranger who was passed the link and approved it with their own account shows up here at once
    who = f" as {entry['email']}" if entry["email"] else ""
    if ctx.printer.fancy:
        ctx.printer.done(f"Signed in{who}", f"key saved in {ui.tilde(str(ctx.credentials.path))}")
    else:
        ctx.printer.note(f"Signed in{who}. The key is saved in {ctx.credentials.path}.")
    return key


def current_key(ctx: Ctx, allow_sign_in: bool = True) -> Optional[str]:
    """The key to send: C2_API_KEY, the saved key, or (allow_sign_in) one from link sign-in, which may Exit 3."""
    key = env_key(ctx)
    if key:
        ctx.key_source = "C2_API_KEY"
        return key
    entry = saved(ctx)
    if entry:
        ctx.key_source = "saved sign-in"
        return entry["api_key"]
    if not allow_sign_in:
        return None
    key = sign_in(ctx)
    ctx.key_source = "saved sign-in"
    return key


# ------------------------------------------------------------------------------------------------ device flow


def _pending(ctx: Ctx) -> Optional[Dict[str, Any]]:
    p = ctx.pending.get(ctx.api)
    if not p or not isinstance(p.get("device_code"), str) or not TOKEN_RE.match(p["device_code"]):
        return None
    add_secret(p["device_code"])
    if not isinstance(p.get("expires_at"), (int, float)) or p["expires_at"] <= time.time() + 5:
        _drop_pending(ctx)
        return None
    return p


def _drop_pending(ctx: Ctx) -> None:
    try:
        ctx.pending.put(ctx.api, None)
    except (UnsafeFile, OSError):
        pass


def _start(ctx: Ctx) -> Dict[str, Any]:
    body = {"device_name": device_name(), "agent": known_agent(ctx.agent), "client": f"c2-cli/{__version__}"}
    # One try only: this route ignores Idempotency-Key, and every new code takes one of the few an address may hold
    # pending, so a retry could leave codes nobody will use. A failure is reported; the next run starts again.
    sent = {k: v for k, v in body.items() if v}
    try:
        r = ctx.client.request("POST", "/auth/device", body=sent, timeout=20, idempotent=False, retry=False)
    except ApiError as e:
        if not _busy_creating(e) or not ctx.budget.remaining() > (e.retry_after or 0) + 15:
            raise
        # another link from this address was being made at that very moment (parallel runs, a shared address): the
        # API says to try again in a second, and nothing was made, so one more try is safe
        time.sleep(e.retry_after or 1)
        r = ctx.client.request("POST", "/auth/device", body=sent, timeout=20, idempotent=False, retry=False)
    b = r.body if isinstance(r.body, dict) else {}
    code = b.get("device_code")
    link = safe_link(b.get("verification_uri_complete")) or safe_link(b.get("verification_uri"))
    if not isinstance(code, str) or not TOKEN_RE.match(code) or not link:
        raise fail("bad_response", "The sign-in answer had no code or link.", next=list(ctx.self_cmd))
    add_secret(code)
    expires_in = b.get("expires_in") if isinstance(b.get("expires_in"), (int, float)) and b["expires_in"] > 0 else 600
    interval = b.get("interval") if isinstance(b.get("interval"), (int, float)) and b["interval"] > 0 else 5
    user_code = clean(b.get("user_code"), 20)
    p = {
        "device_code": code,
        "user_code": user_code if USER_CODE_RE.match(user_code) else None,
        "link": link,
        "has_code_in_link": bool(safe_link(b.get("verification_uri_complete"))),
        "interval": min(float(interval), 60.0),
        "expires_at": time.time() + float(expires_in),
    }
    try:
        ctx.pending.put(ctx.api, p)
    except (UnsafeFile, OSError) as e:
        raise fail("credentials_unwritable", f"Couldn't keep the sign-in code: {e}", next=["guide", "auth"]) from None
    return p


def _busy_creating(e: ApiError) -> bool:
    """429 with limit ``device_pending`` and a wait of a second or two: another link from this address was being made."""
    limit = e.error.get("limit") if isinstance(e.error.get("limit"), dict) else {}
    return e.status == 429 and limit.get("name") == "device_pending" and e.retry_after is not None and e.retry_after <= 2


def _ask(p: Dict[str, Any]) -> str:
    code = p.get("user_code")
    if not code:
        return ASK_NO_CODE
    if not p.get("has_code_in_link"):
        return f"Open the link, enter the code {code} and press Approve. New here? Sign up on the same page."
    return ASK.format(code=code)


def _needs_person(ctx: Ctx, p: Dict[str, Any], note: str = "") -> Exit:
    r = Result(status="needs_person", exit=NEEDS_PERSON, next=list(ctx.self_cmd))
    ask = _ask(p)
    left = max(0.0, float(p["expires_at"]) - time.time())
    r.add("status", "needs_person")
    if note:
        r.add("note", note)
    r.add("ask", ask).add_raw("link", p["link"])
    if p.get("user_code"):
        r.add_raw("code", p["user_code"])
    r.add("expires_in", minutes(left))
    r.person = {"ask": ask, "link": p["link"]}
    if p.get("user_code"):
        r.person["code"] = p["user_code"]
    r.data = {"expires_in": int(left)}
    return Exit(r)


def off(ctx: Ctx, e: ApiError) -> Exit:
    """503 management_api_off from a sign-in route: link sign-in is off, with the API's own step for the person.

    The API answers it in two cases: link sign-in alone is off (its step is the Keys page: a management key in
    C2_API_KEY works, and c2 says so), or the whole management API is off (its step is the console: no key helps
    until it is back, so the API's words stand alone)."""
    person = (e.error.get("next") or {}).get("person") if isinstance(e.error.get("next"), dict) else None
    link = str((person or {}).get("link") or "") if isinstance(person, dict) else ""
    keys_page = urlsplit(link).path.rstrip("/").endswith("/cloud/keys")
    return ctx.api_failure(e, hint=OFF_HINT if keys_page else None)


def _denied(ctx: Ctx, err: ApiError) -> Exit:
    """The person pressed Deny. Not retried: whether to try again is the person's call. The pending code is gone,
    so the next run starts a fresh sign-in."""
    r = Result(status="needs_person", exit=NEEDS_PERSON, next=["login"])
    r.error = {"code": "login_denied", "message": err.message}
    r.add("error", "login_denied").add("message", err.message, 400).add("ask", DENIED_ASK)
    r.person = {"ask": DENIED_ASK, "link": ""}
    return Exit(r)


def _collect(ctx: Ctx, p: Dict[str, Any]) -> tuple[str, Optional[Dict[str, Any]], Optional[ApiError]]:
    """One poll: ("approved", body), ("pending"|"slow_down", err), ("gone", err) for denied/expired, or raises."""
    try:
        r = ctx.client.request("POST", "/auth/token", body={"device_code": p["device_code"],
                               "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, timeout=20, idempotent=False)
    except ApiError as e:
        if e.code == "login_pending":
            return "pending", None, e
        if e.code == "slow_down":
            return "slow_down", None, e
        if e.code in ("login_denied", "login_expired"):
            return "gone", None, e
        raise
    return "approved", r.body if isinstance(r.body, dict) else {}, None


def _someone_else_saved(ctx: Ctx) -> Optional[str]:
    """Another run collected the key for this API meanwhile (one code yields one key)."""
    entry = saved(ctx)
    return entry["api_key"] if entry else None


def sign_in(ctx: Ctx) -> str:
    try:
        return _sign_in(ctx)
    except ApiError as e:
        if e.code == "management_api_off":
            raise off(ctx, e) from None
        raise


def _sign_in(ctx: Ctx) -> str:
    if ctx.signed_in_once:
        raise fail("invalid_api_key", "The key from sign-in was refused right away.", next=["guide", "auth"])
    ctx.signed_in_once = True
    p = _pending(ctx)
    note = ""
    if p:
        try:
            state, body, err = _collect(ctx, p)
            wait = err.retry_after if err and err.retry_after is not None else float(p["interval"])
            if state == "slow_down" and wait <= 10 and ctx.budget.remaining() > wait + 15:
                # polled too soon after another run (parallel commands share one code): wait once and ask again
                time.sleep(wait)
                state, body, err = _collect(ctx, p)
        except ApiError as e:
            if e.code == "key_limit":
                raise ctx.api_failure(e) from None
            raise
        if state == "approved":
            _drop_pending(ctx)
            return save(ctx, body or {})
        if state == "gone":
            _drop_pending(ctx)
            other = _someone_else_saved(ctx)
            if other:
                return other
            if err and err.code == "login_denied":
                raise _denied(ctx, err)  # a person's decision: report it once, and open no new link in this run
            note = "The last link expired. This is a new one."
            p = None
        elif not ctx.interactive:
            raise _needs_person(ctx, p)
    if p is None:
        with _start_lock(ctx):
            # inside the lock, look again: a run started at the same time may have started a sign-in, or finished one
            other = _someone_else_saved(ctx)
            if other:
                return other
            p = _pending(ctx) or _start(ctx)
    if not ctx.interactive:
        raise _needs_person(ctx, p, note)
    return _poll_at_terminal(ctx, p)


@contextmanager
def _start_lock(ctx: Ctx) -> Iterator[None]:
    """Parallel first runs (an agent starting several commands at once) show one sign-in link, not one each: reading
    pending.json, starting a code and writing it happen under a lock file in the config folder."""
    try:
        ensure_dir(ctx.dir)
        with lock.held(os.path.join(ctx.dir, "pending.lock"), wait_s=max(1.0, min(25.0, ctx.budget.remaining() - 5))):
            yield
    except lock.Busy:
        raise fail("busy", "Another c2 run is starting a sign-in and hasn't finished.", next=list(ctx.self_cmd)) from None
    except OSError as e:
        raise fail("credentials_unwritable", f"Couldn't use the config folder {ctx.dir}: {e.strerror or e}",
                   next=["guide", "auth"]) from None


def _poll_at_terminal(ctx: Ctx, p: Dict[str, Any]) -> str:
    pr = ctx.printer
    pr.hyperlinks = browser.supports_hyperlinks(ctx.env, pr.err)
    opened = browser.open_link(p["link"], ctx.env)
    expires = minutes(p["expires_at"] - time.time())
    if pr.fancy:
        # the same words, laid out for a person: a title, what to do, the link by itself, then a spinner for the wait
        pr.title("Sign in to Cerebellum Cloud")
        if opened:
            pr.progress("Press Approve on the page that opened in your browser.")
            pr.progress("If no page opened, open this link:")
        else:
            pr.progress("Open this link and press Approve:")
        pr.progress_link(p["link"])
        if p.get("user_code"):
            pr.progress(f"Code: {p['user_code']} (if the page asks for it)")
        with pr.waiting(f"Waiting for approval (the link expires in {expires}; Ctrl-C to stop)"):
            return _await_approval(ctx, p)
    if opened:
        pr.progress("Sign in to Cerebellum Cloud: press Approve on the page that opened in your browser.")
        pr.progress("If no page opened, open this link:")
    else:
        pr.progress("Sign in to Cerebellum Cloud: open this link and press Approve.")
    pr.progress_link(p["link"])
    if p.get("user_code"):
        pr.progress(f"  Code: {p['user_code']} (if the page asks for it)")
    pr.progress(f"Waiting for the approval (the link expires in {expires}; Ctrl-C to stop)...")
    return _await_approval(ctx, p)


def _await_approval(ctx: Ctx, p: Dict[str, Any]) -> str:
    interval = float(p["interval"])
    # The person has until the link expires, however long that is next to the command's own budget; once they
    # approve, the command starts with a fresh budget of its own.
    ctx.fresh_budget(max(1.0, p["expires_at"] - time.time()) + 30)
    try:
        while time.time() < p["expires_at"]:
            time.sleep(interval)
            state, body, err = _collect(ctx, p)
            if state == "approved":
                _drop_pending(ctx)
                key = save(ctx, body or {})
                ctx.fresh_budget()
                return key
            if state == "slow_down":
                interval = max(interval + 5, (err.retry_after if err and err.retry_after else 0))
            elif state == "gone":
                _drop_pending(ctx)
                if err and err.code == "login_denied":
                    raise _denied(ctx, err)
                raise fail("login_expired", "The link expired before it was approved.", next=list(ctx.self_cmd))
    except KeyboardInterrupt:
        raise _needs_person(ctx, p) from None
    _drop_pending(ctx)
    raise fail("login_expired", "The link expired before it was approved.", next=list(ctx.self_cmd))


def logout(ctx: Ctx) -> Result:
    r = Result(status="signed_out", next=["--help"])
    entry = ctx.credentials.get(ctx.api)
    key = entry.get("api_key") if entry else None
    _drop_pending(ctx)
    if not isinstance(key, str) or not key:
        r.add("signed_out", f"already (no saved sign-in for {ctx.api})")
        r.data = {"revoked": False, "removed": False}
    else:
        add_secret(key)
        revoked, why = False, ""
        try:
            ctx.client.request("DELETE", "/keys/current", key=key, timeout=15)
            revoked = True
        except ApiError as e:
            revoked = e.code in SIGN_IN_CODES  # the key was already dead
            why = e.code
        except NetError as e:
            why = e.code
        forget(ctx)
        r.add("signed_out", "yes, the saved key was removed")
        r.human.update(headline=("ok", "Signed out", ""), skip=("signed_out",))
        r.add("revoked", "yes" if revoked else f"no ({why}); revoke it on the Keys page")
        r.data = {"revoked": revoked, "removed": True}
    if ctx.env.get("C2_API_KEY", "").strip():
        r.add("note", "C2_API_KEY is still set, and commands keep using it.")
    return r


def login(ctx: Ctx) -> Result:
    key = current_key(ctx)
    try:
        acct = ctx.client.request("GET", "/account", key=key, timeout=20).body
    except ApiError as e:
        if e.code in SIGN_IN_CODES and ctx.key_source == "saved sign-in" and not ctx.signed_in_once:
            forget(ctx)
            key = sign_in(ctx)
            acct = ctx.client.request("GET", "/account", key=key, timeout=20).body
        else:
            raise
    from c2.commands.account import account_lines

    r = Result(status="signed_in", next=["status"])
    r.add("signed_in", f"yes, through {ctx.key_source}")
    email = acct.get("email") if isinstance(acct, dict) else None
    if ctx.signed_in_once:  # the sign-in just said so
        r.human["skip"] = ("signed_in", "account")
    else:
        r.human.update(headline=("ok", "Signed in" + (f" as {clean(email, 200)}" if isinstance(email, str) else ""), ""),
                       skip=("signed_in", "account"))
    account_lines(r, acct if isinstance(acct, dict) else {})
    r.data["account"] = acct
    return r

