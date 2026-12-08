"""whoami, usage, logs, billing, link: GET /v1/account, /v1/usage, /v1/requests, POST /v1/billing/checkout."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional

from c2 import fmt, guidebook
from c2.context import Ctx
from c2.fmt import d, lst, n, s
from c2.http import ApiError, NetError
from c2.nextstep import safe_link, valid_name
from c2.output import NEEDS_PERSON, Result, fail
from c2.text import clean, safe_code


def _get(ctx: Ctx, path: str, query: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    try:
        body = ctx.call("GET", path, query=query).body
    except ApiError as e:
        raise ctx.api_failure(e) from None
    return body if isinstance(body, dict) else {}


def balance_text(c: Dict[str, Any]) -> str:
    total = n(c, "total_usd")
    parts = [f"free {fmt.usd(n(c, 'free_usd'))}"] if n(c, "free_usd") is not None else []
    if n(c, "paid_usd") is not None:
        parts.append(f"paid {fmt.usd(n(c, 'paid_usd'))}")
    return f"{fmt.usd(total)}" + (f" ({', '.join(parts)})" if parts else "")


def hf_text(a: Dict[str, Any]) -> str:
    hf = d(a, "hugging_face")
    if hf.get("linked") is True:
        return f"linked as {s(hf, 'username') or 'unknown'}"
    if hf.get("needs_relink") is True:
        return "the link stopped working (c2 link huggingface)"
    return "not linked (c2 link huggingface)"


def account_lines(r: Result, a: Dict[str, Any]) -> None:
    r.add("account", s(a, "email"))
    r.add("plan", s(a, "plan"))
    r.add("balance", balance_text(d(a, "credits")))
    models = d(a, "models")
    if n(models, "count") is not None:
        mx = n(models, "max")
        r.add("models", f"{int(models['count'])} of {int(mx)}" if mx is not None else f"{int(models['count'])} (no limit)")
    key = d(a, "key")
    if key:
        exp = f"expires {fmt.date(key.get('expires_at'))}" if s(key, "expires_at") else "no expiry"
        r.add("key", f"{s(key, 'kind') or 'unknown'} key \"{s(key, 'name') or ''}\", {exp}")
    r.add("hugging_face", hf_text(a))


def whoami(ctx: Ctx) -> Result:
    a = _get(ctx, "/account")
    r = Result(status="signed_in", data={"account": a, "key_source": ctx.key_source, "api": ctx.api}, next=["status"])
    account_lines(r, a)
    r.add("key_source", ctx.key_source)
    r.add("api", ctx.api)
    return r


def usage(ctx: Ctx, days: int) -> Result:
    u = _get(ctx, "/usage", {"days": days})
    t = d(u, "totals")
    r = Result(status="done", data={"usage": u}, next=["status"])
    r.add("period", f"{s(u, 'from') or '?'} to {s(u, 'to') or '?'} ({int(n(u, 'days') or days)} days, UTC)")
    r.add("total", _usage_text(t))
    by_model = [x for x in lst(u, "by_model") if isinstance(x, dict)]
    if by_model:
        rows = [["MODEL", "REQUESTS", "IN", "OUT", "SPEND"]]
        for x in by_model[:15]:
            rows.append([s(x, "model") or "?", _int(x, "requests"), _int(x, "input_tokens"), _int(x, "output_tokens"),
                         fmt.usd(n(x, "spend_usd"))])
        r.add_table("by_model", rows)
        if len(by_model) > 15:
            r.add("more", f"{len(by_model) - 15} more models (c2 usage --json lists all)")
        top = valid_name(by_model[0].get("model"))
        if top:
            r.next = ["logs", top]
    r.add("balance", balance_text(d(u, "balance")))
    return r


def _int(o: Dict[str, Any], k: str) -> str:
    v = n(o, k)
    return f"{int(v):,}" if v is not None else "-"


def _usage_text(t: Dict[str, Any]) -> str:
    noun = "request" if n(t, "requests") == 1 else "requests"
    return f"{_int(t, 'requests')} {noun}, {_int(t, 'input_tokens')} in, {_int(t, 'output_tokens')} out, {fmt.usd(n(t, 'spend_usd'))}"


def logs(ctx: Ctx, model: str, errors: bool, limit: int) -> Result:
    q: Dict[str, Any] = {"model": model, "limit": limit}
    if errors:
        q["errors"] = "true"
    body = _get(ctx, "/requests", q)
    entries = [x for x in lst(body, "data") if isinstance(x, dict)]
    r = Result(status="done", data={"requests": entries, "has_more": body.get("has_more") is True})
    r.add("model", model)
    if not entries:
        r.add("requests", "none with errors" if errors else "none yet")
        r.next = ["invoke", model, "Say hello"]
        return r
    rows: List[List[str]] = [["TIME (UTC)", "STATUS", "IN", "OUT", "LATENCY", "ERROR"]]
    for x in entries:
        lat = n(x, "latency_ms")
        rows.append([fmt.when(x.get("created_at")), _int(x, "status").replace(",", ""), _int(x, "input_tokens"), _int(x, "output_tokens"),
                     f"{int(lat):,} ms" if lat is not None else "-", safe_code(s(x, "error_code"), "-")])
    r.add_table("requests", rows)
    if body.get("has_more") is True:
        r.add("more", "older requests exist (c2 logs --limit raises the count, up to 200)")
    codes = [safe_code(s(x, "error_code"), "") for x in entries if s(x, "error_code")]
    r.next = ["guide", "errors"] if codes else ["usage"]
    if codes:
        top, count = Counter(codes).most_common(1)[0]
        r.add("hint", _error_hint(ctx, model, top, count, len(codes)), 500)
        r.data["top_error"] = {"code": top, "count": count, "guide": (guidebook.error_entry(top) or ("", None))[1]}
    return r


def _error_hint(ctx: Ctx, model: str, code: str, count: int, failed: int) -> str:
    """What the most frequent error in a listing means, in the words of its c2 guide errors entry. The log keeps
    only the code (never the error's message or the request's text), so for context_length_exceeded the model's
    context length, which the API does keep, gives the number the request went over."""
    share = f"{count} of {failed} failed requests" if failed > 1 else "the failed request"
    entry = guidebook.error_entry(code)
    text = f"{code} ({share}): " + (f"{entry[1]} (c2 guide errors, {entry[0]})." if entry else "see c2 guide errors.")
    if code == "context_length_exceeded":
        try:
            m = ctx.call("GET", f"/models/{model}", timeout=10).body
        except (ApiError, NetError):
            m = None
        limit = n(m, "context_length") if isinstance(m, dict) else None
        if limit is not None and limit > 0:
            text += f" {model} takes {int(limit):,} tokens in all: the prompt plus max_tokens must fit in that."
    return text


def billing(ctx: Ctx) -> Result:
    a = _get(ctx, "/account")
    c = d(a, "credits")
    r = Result(status="done", data={"credits": c, "plan": s(a, "plan")}, next=["usage"])
    r.add("balance", balance_text(c))
    r.add("plan", s(a, "plan"))
    total = n(c, "total_usd")
    low = n(d(d(a, "limits"), "top_up_usd"), "min")
    if total is not None and total <= 0:
        # spending money is the person's call: say how, but don't make it the next step
        amount = f"{int(low)}" if low is not None else "AMOUNT"
        r.add("hint", f"Out of credits. If the person wants to add some, c2 billing add {amount} makes a checkout link for them "
                      "(nothing is charged until they pay).")
        r.next = ["status"]
    return r


def billing_add(ctx: Ctx, amount: int) -> Result:
    try:
        body = ctx.call("POST", "/billing/checkout", body={"amount_usd": amount}, timeout=30).body
    except ApiError as e:
        raise ctx.api_failure(e) from None
    body = body if isinstance(body, dict) else {}
    person = d(d(body, "next"), "person")
    link = safe_link(person.get("link")) or safe_link(body.get("url"))
    if not link:
        raise fail("bad_response", "The API made no checkout link.", next=["billing"])
    ask = clean(s(person, "ask"), 300) or f"Open this link to add ${amount} of credits."
    r = Result(status="needs_person", exit=NEEDS_PERSON, next=["billing"], data={"amount_usd": amount})
    r.add("status", "needs_person").add("ask", ask).add_raw("link", link)
    r.add("note", "Nothing is charged until the person pays on that page.")
    r.human["say"] = ["Nothing is charged until you pay on that page."]
    r.person = {"ask": ask, "link": link}
    return r


def link_hf(ctx: Ctx) -> Result:
    a = _get(ctx, "/account")
    hf = d(a, "hugging_face")
    if hf.get("linked") is True:
        r = Result(status="linked", data={"hugging_face": hf}, next=["status"])
        r.add("hugging_face", f"linked as {s(hf, 'username') or 'unknown'}")
        return r
    link = safe_link(d(a, "links").get("connect_hugging_face"))
    if not link:
        raise fail("bad_response", "The account has no Hugging Face link to give.", next=["whoami"])
    ask = "Open the link and approve read access for Cerebellum Cloud on Hugging Face."
    r = Result(status="needs_person", exit=NEEDS_PERSON, next=["link", "huggingface"], data={"hugging_face": hf})
    r.add("status", "needs_person")
    if hf.get("needs_relink") is True:
        r.add("note", "The Hugging Face link stopped working. Link it again.")
    r.add("ask", ask).add_raw("link", link)
    r.person = {"ask": ask, "link": link}
    return r
