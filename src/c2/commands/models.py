"""deploy, inspect, status and delete: POST /v1/models, POST /v1/inspect, GET/DELETE /v1/models/{name}."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

from c2 import bucket, fmt, ui
from c2.context import Ctx
from c2.fmt import d, lst, n, s
from c2.http import ApiError, NetError
from c2.nextstep import deploy_cmd, pairs, valid_name, valid_source
from c2.output import FAILED, NEEDS_PERSON, NOT_FINISHED, Cmd, Result
from c2.source import Source
from c2.text import clean, safe_code

MOVING = ("inspecting", "importing", "deploying")
REVIEW_ASK = "Ask the person whether to submit this model for review."
# States that wait on Cerebellum, not on the caller: nothing to run until they change (and no timing is promised).
WAITING_NOTE = {
    "requested": "Nothing can be run for this model now. Cerebellum reviews it by hand, and that takes time; "
                 "c2 status shows when it changes.",
    "waitlisted": "Nothing can be run for this model now. It deploys when capacity opens, and that takes time; "
                  "c2 status shows when it changes.",
}
DEFAULT_WAIT_MIN = 15.0
# For a person at a terminal: the status in words, for the headline.
STATUS_WORDS = {"requested": "waiting for our review", "waitlisted": "on the waitlist", "paused": "paused",
                "inspecting": "being read", "importing": "deploying", "deploying": "deploying"}


# ------------------------------------------------------------------------------------------------ rendering


def describe(r: Result, m: Dict[str, Any], *, cold_start: bool = False) -> None:
    """What the model is: the inspect/deploy fields, each only when the API returned it."""
    r.add("detected", fmt.detected(m))
    r.add("weights", fmt.weights(m))
    r.add("engine", fmt.engine(m))
    r.add("size", fmt.size(m))
    r.add("price", fmt.price(m))
    if cold_start:
        r.add("cold_start", s(m, "cold_start"))
    notes(r, m)


def notes(r: Result, m: Dict[str, Any]) -> None:
    for w in lst(m, "warnings")[:5]:
        r.add("warning", w, 300)
    for h in lst(m, "hints")[:5]:
        r.add("hint", h, 300)


def status_text(m: Dict[str, Any]) -> str:
    status = s(m, "status") or "unknown"
    step = fmt.step(m)
    if status == "ready":
        t0, t1 = fmt.parse_time(m.get("created_at")), fmt.parse_time(m.get("ready_at"))
        return f"ready ({fmt.duration((t1 - t0).total_seconds())})" if t0 and t1 and t1 >= t0 else "ready"
    return f"{status} ({step})" if step else status


def endpoint(r: Result, m: Dict[str, Any], with_price: bool) -> None:
    r.add("base_url", s(m, "base_url"))
    if with_price:
        r.add("price", fmt.price(m))
    ctxlen = n(m, "context_length")
    if ctxlen is not None:
        r.add("context_length", str(int(ctxlen)))
    r.add("features", fmt.features(m))
    r.add("cold_start", s(m, "cold_start"))


def outcome(ctx: Ctx, r: Result, m: Dict[str, Any], source: Optional[Source], *, with_price: bool) -> None:
    """The status line, the lines that go with it, the exit code and next: for a model object."""
    name = valid_name(m.get("name")) or ctx.model or ""
    status = s(m, "status") or "unknown"
    r.status = status
    r.add("status", status_text(m))
    _headline(r, m, name, status)
    api_next = m.get("next")
    wait_cmd: Cmd = ["status", name, "--wait"]
    if status in MOVING:
        r.next = wait_cmd
        return
    if status == "ready":
        endpoint(r, m, with_price)
        r.add_raw("test", ctx.printer.command(["invoke", name, "Say hello"]))
        r.next = ["env", name, "--write", ".env"]
        return
    if status != "failed":
        r.add("message", s(m, "status_message"), 500)
    if status == "failed":
        err = d(m, "error")
        code = safe_code(s(err, "code"), "deploy_failed")
        r.error = {"code": code, "message": s(err, "message") or s(m, "status_message") or "The deploy failed."}
        if s(err, "step"):
            r.error["step"] = err["step"]
        r.add("error", code, 80).add("message", r.error["message"], 500)
        for b in lst(err, "blockers")[:8]:
            if isinstance(b, dict):
                r.add("blocker", f"{safe_code(s(b, 'code'), 'unknown')}: {s(b, 'message') or ''}", 300)
        again = _redeploy(ctx, source, name)
        step = ctx.step_for(api_next, code, again or ["status", name])
        if again and (step.kind == "person" or (step.kind == "run" and list(step.cmd or [])[:1] == ["deploy"])):
            # after the person acts (connects Hugging Face, adds credits), or for the API's own retry call, the
            # deploy runs again: in the words the user used when they ran it, else built from the API's fields
            step.cmd = again
        _apply(r, step)
        if step.kind != "person":
            r.exit = FAILED
        return
    if status == "needs_review":
        # The person decides whether to submit the model for a review by hand: exit 3, and the next: line is the
        # submission itself, which the ask: line makes theirs to approve. (--json: status needs_person; the model's
        # own status stays in model.status.)
        step = ctx.step_for(api_next, "needs_review", ["status", name])
        submit = _redeploy(ctx, source, name, review=True)
        if s(m, "status_message") is None:
            r.add("message", "This model can't deploy at once. It can be submitted for a review by hand.")
        r.add("hint", step.hint, 300)
        ask = REVIEW_ASK if submit else REVIEW_ASK + " If they say yes, run the same deploy command again with --request-review."
        r.add("ask", ask)
        r.human["skip"] = ("model", "status", "ask")
        r.status, r.exit, r.person = "needs_person", NEEDS_PERSON, {"ask": ask, "link": ""}
        r.next = submit or ["status", name]
        return
    step = ctx.step_for(api_next, status, ["status", name])
    if status in WAITING_NOTE:
        r.add("note", WAITING_NOTE[status])
    if status == "paused" and step.kind != "person":
        step.cmd = wait_cmd if step.cmd and "--wait" in step.cmd else ["status", name]
    elif step.kind != "person":
        step.cmd = ["status", name]  # requested, waitlisted, or a status this version doesn't know
    _apply(r, step)


def _headline(r: Result, m: Dict[str, Any], name: str, status: str) -> None:
    """The first line a person sees for a model (ui.render). A failed model's headline is its error."""
    if status == "failed":
        return
    r.human["skip"] = ("model", "status")
    if status == "ready":
        t0, t1 = fmt.parse_time(m.get("created_at")), fmt.parse_time(m.get("ready_at"))
        took = f"in {ui.short((t1 - t0).total_seconds())}" if t0 and t1 and t1 >= t0 else ""
        r.human["headline"] = ("ok", f"{name} is ready", took)
    elif status in MOVING:
        step = fmt.step(m)
        r.human["headline"] = ("busy", f"{name} is {STATUS_WORDS[status]}", f"({step})" if step else "")
    elif status == "needs_review":
        r.human["headline"] = ("warn", f"{name} needs our review before it can deploy", "")
    else:
        kind = "wait" if status in STATUS_WORDS else "info"
        r.human["headline"] = (kind, f"{name} is {STATUS_WORDS.get(status, status)}", "")


def _redeploy(ctx: Ctx, source: Optional[Source], name: str, review: Optional[bool] = None) -> Optional[Cmd]:
    """The deploy to run again. In a deploy: the user's own command (``review`` sets --request-review and drops
    --wait). Elsewhere: ``c2 deploy SOURCE --name NAME`` from the API's source and name. None for links."""
    if ctx.self_cmd[:1] == ["deploy"]:
        cmd = list(ctx.self_cmd)
        if review is None:
            return cmd
        out: List[Any] = []
        skip = False
        for t in cmd:
            if skip:
                skip = False
            elif t in ("--wait", "--request-review"):
                pass
            elif t == "--timeout":
                skip = True
            else:
                out.append(t)
        return out + (["--request-review"] if review else [])
    if source and not source.links and name:
        return deploy_cmd(source.shown, name, bool(review))
    return None


def _apply(r: Result, step) -> None:
    for label, value in pairs(step):
        if label == "link":
            r.add_raw(label, value)
        else:
            r.add(label, value, 400)
    r.next = step.cmd
    if step.kind == "person":
        r.person = {"ask": step.ask or "", "link": step.link or ""}
        r.exit = NEEDS_PERSON


# ------------------------------------------------------------------------------------------------ waiting


def _transient(e: Exception) -> bool:
    if isinstance(e, NetError):
        return e.code in ("network_error", "timeout", "bad_response")
    return isinstance(e, ApiError) and (e.status >= 500 or e.status == 429)


def _get(ctx: Ctx, name: str, hold: int, deadline: float, started: float) -> Optional[Dict[str, Any]]:
    """GET /v1/models/{name}, retried through dropped connections, 5xx and 429 until ``deadline`` (then None)."""
    tries = 0
    while True:
        try:
            body = ctx.call("GET", f"/models/{name}", query={"wait": hold} if hold else None, timeout=hold + 20, idempotent=False).body
            return body if isinstance(body, dict) else {}
        except (NetError, ApiError) as e:
            if not _transient(e):
                raise
            tries += 1
            pause = e.retry_after if isinstance(e, ApiError) and e.retry_after is not None else min(30.0, 2.0 ** tries)
            if time.monotonic() + pause >= deadline:
                return None
            at = fmt.clock(time.monotonic() - started)
            if ctx.printer.fancy:
                ctx.printer.steps.warn(f"The API didn't answer ({e.code}). Trying again in {int(pause)} s.")
            else:
                ctx.printer.progress(f"[{at}] the API didn't answer ({e.code}); trying again in {int(pause)} s")
            time.sleep(pause)


def _track(ctx: Ctx, m: Dict[str, Any], name: str) -> None:
    """For a person at a terminal: the model's step on the live checklist, with the bytes copied so far."""
    steps = ctx.printer.steps
    st = d(m, "step")
    label = clean(s(st, "label"), 80)
    if s(m, "status") not in MOVING or not label:
        return
    steps.title("Deploying", name)
    key = (n(st, "n"), s(st, "key"))
    if steps.key != key:
        k, of = n(st, "n"), n(st, "of")
        position = f"step {int(k)} of {int(of)}" if k is not None and of is not None else ""
        if steps.label and steps.key is None and key[1] == "inspect":
            steps.key, steps.position = key, position  # the step c2 showed while the first call was out
        else:
            steps.begin(label, key, position)
    prog = d(m, "progress")
    steps.progress(clean(s(st, "detail"), 60), n(prog, "bytes_done"), n(prog, "bytes_total"))


def _settle(ctx: Ctx, m: Optional[Dict[str, Any]], how: str) -> None:
    """Ends the live checklist: the last step is done, is where the deploy failed, or is still running."""
    if not ctx.printer.fancy:
        return
    status = s(m, "status") if m else None
    steps = ctx.printer.steps
    if status == "failed":
        # the step where it failed may be one c2 never saw start: show it, so the mark lands on the right line
        st = d(m, "step")
        key, label = (n(st, "n"), s(st, "key")), clean(s(st, "label"), 80)
        if label and steps.label and steps.key != key:
            steps.begin(label, key)
    steps.end("left" if how != "done" or status in MOVING else "failed" if status == "failed" else "ok")


def _mark(m: Dict[str, Any]) -> Tuple[Optional[str], Optional[float], Optional[str]]:
    st = d(m, "step")
    return s(m, "status"), n(st, "n"), s(st, "key")


def follow(ctx: Ctx, name: str, m: Optional[Dict[str, Any]], minutes: float,
           moving: Tuple[str, ...] = MOVING) -> Tuple[Dict[str, Any], str]:
    """Long-polls GET /v1/models/{name}?wait=50 until the model stops moving. Returns (model, how).

    A wait the API answers early with nothing changed (it holds at most five long polls per account, and answers
    at once without a free slot) is followed by a pause before the next poll: 3 s, growing to 10 s, back to 3 s
    after a change. So a wait never turns into a busy loop. ``moving``: the statuses to keep waiting through
    (``("inspecting",)`` for a deploy without --wait, which stops once the inspection has an answer).
    """
    deadline = time.monotonic() + minutes * 60
    started = time.monotonic()
    seen = set()
    pause = 0.0

    def report(obj: Dict[str, Any]) -> None:
        if ctx.printer.fancy:
            _track(ctx, obj, name)
            return
        st = d(obj, "step")
        mark = (s(obj, "status"), n(st, "n"), s(st, "key"))
        text = fmt.step(obj)
        if text and mark not in seen and s(obj, "status") in MOVING:
            seen.add(mark)
            ctx.printer.progress(f"[{fmt.clock(time.monotonic() - started)}] {text}")

    try:
        if m is None:
            m = _get(ctx, name, 0, deadline, started)
            if m is None:
                raise NetError("timeout", "The API didn't answer before the wait ended.")
        report(m)
        while s(m, "status") in moving:
            left = deadline - time.monotonic()
            if left < 2:
                return m, "timeout"
            hold = max(1, min(50, int(left) - 1))
            if ctx.printer.fancy and d(m, "progress"):
                hold = min(hold, 3)  # the bytes copied move the bar: read them every few seconds
            asked = time.monotonic()
            got = _get(ctx, name, hold, deadline, started)
            if got is None:
                return m, "timeout"
            changed = _mark(got) != _mark(m)
            m = got
            report(m)
            if changed:
                pause = 0.0
            elif time.monotonic() - asked < hold - 1 and s(m, "status") in moving:
                pause = min(10.0, pause * 1.5) if pause else 3.0
                time.sleep(max(0.0, min(pause, deadline - time.monotonic() - 1)))
    except KeyboardInterrupt:
        if m is None:
            raise
        return m, "interrupted"
    return m, "done"


def _stopped(r: Result, how: str, name: str, minutes: float) -> None:
    again: Cmd = ["status", name, "--wait"] + (["--timeout", fmt.num(minutes)] if minutes != DEFAULT_WAIT_MIN else [])
    if how == "interrupted":
        r.add("note", "Stopped waiting. The deploy continues.")
    else:
        r.add("note", f"Still in progress after {fmt.num(minutes)} min. The deploy continues.")
    r.exit = NOT_FINISHED
    r.next = again


# ------------------------------------------------------------------------------------------------ commands


def deploy(ctx: Ctx, src: Source, name: Optional[str], wait: bool, review: bool, minutes: float) -> Result:
    p = ctx.printer
    if p.fancy:
        p.steps.title("Deploying", src.shown if not src.links else (name or "a model"))
        p.steps.begin("Reading the model")
    body: Dict[str, Any] = {"source": src.value, "wait": 20}
    if name:
        body["name"] = name
    if review:
        body["request_review"] = True
    try:
        resp = ctx.call("POST", "/models", body=body, timeout=45)
    except ApiError as e:
        raise ctx.api_failure(e) from None
    m = resp.body if isinstance(resp.body, dict) else {}
    model = valid_name(m.get("name")) or name or ""
    ctx.model = model
    how = "done"
    if p.fancy:
        _track(ctx, m, src.shown if not src.links else model)
        if s(m, "status") not in MOVING:
            _settle(ctx, m, how)
    if wait and s(m, "status") in MOVING:
        m, how = _follow(ctx, model, m, minutes)
    elif s(m, "status") == "inspecting" and model:
        # The API holds the POST for a while, then may answer `inspecting` with nothing known yet. What was found
        # (and any blocker or review) arrives on a later read, so keep reading inside this command's time budget.
        m, how = _inspected(ctx, model, m)
    if p.fancy and s(m, "status") in MOVING:
        _settle(ctx, m, "left")  # returning while it deploys: the step is still running
    r = Result(data={"model": m})
    r.add("model", model)
    describe(r, m)
    outcome(ctx, r, m, src, with_price=False)
    if wait and how != "done":
        _stopped(r, how, model, minutes)
    elif how == "interrupted":
        r.add("note", "Stopped waiting. The deploy continues.")
        r.exit = NOT_FINISHED
    elif how != "done" and s(m, "status") == "inspecting":
        r.add("note", "The API is still reading the model. The deploy continues; the next command waits for it.")
    return r


def _inspected(ctx: Ctx, name: str, m: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """Reads the model (long polls) until it leaves ``inspecting``, inside the command's budget, keeping 3 s spare."""
    left = ctx.budget.remaining() - 3
    if left < 3:
        return m, "timeout"
    return _follow(ctx, name, m, left / 60, moving=("inspecting",))


def _follow(ctx: Ctx, name: str, m: Optional[Dict[str, Any]], minutes: float,
            moving: Tuple[str, ...] = MOVING) -> Tuple[Dict[str, Any], str]:
    try:
        got, how = follow(ctx, name, m, minutes, moving)
    except ApiError as e:
        raise ctx.api_failure(e) from None
    if how != "done" or s(got, "status") not in MOVING:
        _settle(ctx, got, how)
    return got, how


def status(ctx: Ctx, name: Optional[str], wait: bool, minutes: float) -> Result:
    if not name:
        return status_all(ctx)
    how = "done"
    ctx.printer.spin(f"Loading {name}")
    if wait:
        m, how = _follow(ctx, name, None, minutes)
    else:
        try:
            body = ctx.call("GET", f"/models/{name}").body
        except ApiError as e:
            raise ctx.api_failure(e) from None
        m = body if isinstance(body, dict) else {}
    r = Result(data={"model": m})
    r.add("model", s(m, "name") or name)
    src = d(m, "source")
    source = Source(_repeatable(src), links=False) if _repeatable(src) else None
    outcome(ctx, r, m, source, with_price=True)
    if how != "done":
        _stopped(r, how, name, minutes)
    return r


def _repeatable(src: Dict[str, Any]) -> Optional[str]:
    """The source as a repo id c2 can deploy again (only a well-formed one: it goes into a command line)."""
    if s(src, "type") == "hf" and s(src, "repo"):
        return valid_source(src["repo"] + (f"@{src['revision']}" if s(src, "revision") else ""))
    return None


def status_all(ctx: Ctx) -> Result:
    ready_only = False
    ctx.printer.spin("Loading models")
    try:
        models = ctx.call("GET", "/models", query={"status": "all"}).body
    except ApiError as e:
        if e.code != "key_scope":
            raise ctx.api_failure(e) from None
        # a key that may not list everything (an inference key, where the API says so) still lists ready models
        ready_only = True
        try:
            models = ctx.call("GET", "/models").body
        except ApiError as e2:
            raise ctx.api_failure(e2) from None
    data = [x for x in lst(models, "data") if isinstance(x, dict)]
    balance: Optional[Dict[str, Any]] = None
    try:
        acct = ctx.call("GET", "/account").body
        balance = d(acct, "credits") or None
    except ApiError as e:
        if e.code not in ("key_scope",):
            raise ctx.api_failure(e) from None
    r = Result(status="listed", data={"models": data, "balance": balance, "ready_only": ready_only})
    if ready_only:
        r.add("note", "This key lists ready models only; a management key lists every model and the balance.")
    if data:
        rows: List[List[str]] = [["NAME", "STATUS", "SIZE", "PRICE IN/OUT PER 1M"]]
        for m in data[:20]:
            p = d(m, "price")
            price = f"{fmt.usd(n(p, 'input_per_mtok'))} / {fmt.usd(n(p, 'output_per_mtok'))}" if p else "-"
            rows.append([s(m, "name") or "?", s(m, "status") or "?", fmt.size(m) or "-", price])
        r.add_table("models", rows)
        if len(data) > 20:
            r.add("more", f"{len(data) - 20} more models (c2 status --json lists all)")
    else:
        r.add("models", "none yet")
    if balance is not None:
        r.add("balance", fmt.usd(n(balance, "total_usd")))
    else:
        r.add("balance", "unknown (it needs a management key)")
    r.next = _next_for_list(data)
    r.human["quiet"] = bool(data)
    return r


def _next_for_list(data: List[Dict[str, Any]]) -> Cmd:
    for m in data:
        if s(m, "status") in MOVING and valid_name(m.get("name")):
            return ["status", m["name"], "--wait"]
    for m in data:
        if s(m, "status") == "ready" and valid_name(m.get("name")):
            return ["invoke", m["name"], "Say hello"]
    for m in data:
        if valid_name(m.get("name")):
            return ["status", m["name"]]
    return ["guide", "deploy"]


def inspect(ctx: Ctx, src: Source) -> Result:
    hold = max(1, min(40, int(ctx.budget.remaining()) - 8))
    what = src.shown if not src.links else "the files"
    ctx.printer.spin(f"Reading {what}", delay=0)
    try:
        resp = ctx.call("POST", "/inspect", body={"source": src.value, "wait": hold}, timeout=hold + 8)
    except ApiError as e:
        raise ctx.api_failure(e) from None
    m = resp.body if isinstance(resp.body, dict) else {}
    r = Result(status=s(m, "status") or "unknown", data={"inspection": m})
    if s(m, "status") == "inspecting":
        step = fmt.step(m) or "reading the model"
        r.add("status", f"inspecting ({step})")
        r.add("note", "Still reading the source. Run the same command again: it picks up the same inspection.")
        r.exit, r.next = NOT_FINISHED, list(ctx.self_cmd)
        return r
    if s(m, "status") == "failed":
        err = d(m, "error")
        code = safe_code(s(err, "code"), "server_error")
        r.error = {"code": code, "message": s(err, "message") or "The inspection failed."}
        r.add("status", "failed").add("error", code, 80).add("message", r.error["message"], 500)
        _apply(r, ctx.step_for(m.get("next"), code, list(ctx.self_cmd)))
        if r.exit != NEEDS_PERSON:
            r.exit = FAILED
        return r
    describe(r, m, cold_start=True)
    ctxlen = n(m, "context_length")
    if ctxlen is not None:
        r.add("context_length", str(int(ctxlen)))
    r.add("features", fmt.features(m))
    deploys = s(m, "deploys")
    suggested = valid_name(m.get("suggested_name"))
    r.human["skip"] = ("deploys",)
    if deploys == "now":
        r.human["headline"] = ("ok", f"{what} can deploy", "")
        r.add("deploys", "yes, at once")
        # the API's next call is this deploy; suggested_name is the name it gives the source, so no --name is needed
        _next_deploy(r, src, suggested)
        return r
    if deploys == "needs_review":
        # inspect only reports: deploying it is what stops to ask the person (c2 deploy prints the question)
        r.human["headline"] = ("warn", f"{what} needs our review before it can deploy", "")
        r.add("deploys", "needs review")
        r.add("summary", s(m, "summary"), 400)
        r.add("note", "It can't deploy at once. c2 deploy stops to ask the person whether to submit it for a review by hand.")
        _next_deploy(r, src, suggested)
        return r
    err = d(m, "error")
    code = safe_code(s(err, "code"), "not_deployable")
    r.status = "blocked"
    r.error = {"code": code, "message": s(err, "message") or "This model can't be deployed.", "blockers": lst(m, "blockers")}
    r.add("deploys", "no").add("error", code, 80).add("message", r.error["message"], 500)
    for b in lst(m, "blockers")[:8]:
        if isinstance(b, dict):
            r.add("blocker", f"{safe_code(s(b, 'code'), 'unknown')}: {s(b, 'message') or ''}", 300)
    _apply(r, ctx.step_for(m.get("next"), code, list(ctx.self_cmd)))
    if r.exit != NEEDS_PERSON:
        r.exit = FAILED
    return r


def _next_deploy(r: Result, src: Source, suggested: Optional[str]) -> None:
    """After inspect: the deploy. Signed links are never printed, so for links it is said in words instead."""
    if src.path is not None:
        # c2 names the model after the path's last part by itself; otherwise the deploy needs --name
        own = bucket.default_name(src.path)
        r.next = deploy_cmd(src.shown, None if own else (suggested or "my-model"))
        return
    if not src.links:
        r.next = deploy_cmd(src.shown, suggested, default=suggested)
        return
    name = f" --name {suggested}" if suggested else " --name and a name"
    r.add("deploy", f"run c2 deploy with the same links{name} (the links aren't printed here)")
    r.next = ["status"]


def delete(ctx: Ctx, name: str) -> Result:
    """DELETE /v1/models/{name}. Only with --yes (cli.py refuses it without, before any call)."""
    ctx.printer.spin(f"Deleting {name}")
    try:
        ctx.call("DELETE", f"/models/{name}")
    except ApiError as e:
        if e.code == "model_not_found":
            r = Result(status="not_found", data={"deleted": False}, next=["status"])
            r.add("deleted", f"no: there is no model called {name} (already deleted, or another name)")
            return r
        raise ctx.api_failure(e) from None
    r = Result(status="deleted", data={"deleted": True, "name": name}, next=["status"])
    r.human.update(headline=("ok", f"Deleted {name}", ""), skip=("deleted",), quiet=True)
    r.add("deleted", name)
    return r

