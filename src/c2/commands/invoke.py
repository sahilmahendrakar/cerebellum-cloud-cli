"""invoke: one streamed test request (POST /v1/chat/completions), with tokens, cost and time to first token."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from c2 import fmt, ui
from c2.context import Ctx
from c2.fmt import d, n, s
from c2.http import ApiError, NetError
from c2.output import FAILED, NOT_FINISHED, Result
from c2.text import safe_code, strip_controls


def invoke(ctx: Ctx, name: str, prompt: str, system: Optional[str], max_tokens: int) -> Result:
    p = ctx.printer
    p.spin(f"Calling {name}")
    try:
        m = ctx.call("GET", f"/models/{name}", timeout=15).body
    except ApiError as e:
        # the model's price and whether it is awake only word the result: while the management API is off, calling
        # models still works (the API says so), so the request goes ahead without them
        if e.code != "management_api_off":
            raise ctx.api_failure(e) from None
        m = None
    m = m if isinstance(m, dict) else {}
    messages: List[Dict[str, str]] = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    body = {"model": name, "messages": messages, "max_tokens": max_tokens, "stream": True, "stream_options": {"include_usage": True}}

    answer: List[str] = []
    reasoning = 0
    usage: Dict[str, Any] = {}
    finish: Optional[str] = None
    stream_error: Optional[Dict[str, Any]] = None
    ttft: Optional[float] = None
    out_of_time = False
    # For a person at a terminal the answer is written as it arrives, under a spinner that says what the wait is.
    live = p.answer() if p.fancy else None
    thinking = False
    p.spin(f"Waking {name}" if m.get("awake") is False else f"Waiting for {name}", delay=0)
    t0 = time.monotonic()
    tries = 0
    while True:
        tries += 1
        try:
            for raw in ctx.stream("/chat/completions", body, timeout=max(1.0, ctx.budget.remaining())):
                if ctx.budget.remaining() <= 0:  # checked on every line, so keep-alive comments can't hold it past the budget
                    out_of_time = True
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if isinstance(chunk.get("error"), dict):
                    stream_error = chunk["error"]
                    break
                choices = chunk.get("choices")
                for choice in choices if isinstance(choices, list) else []:
                    if not isinstance(choice, dict):
                        continue
                    delta = d(choice, "delta")
                    text = delta.get("content")
                    think = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(text, str) and text:
                        answer.append(text)
                        if live is not None:
                            p.unspin()
                            live.feed(strip_controls(text))
                    if isinstance(think, str):
                        reasoning += len(think)
                        if think and not answer and not thinking:
                            thinking = True
                            p.spin(f"{name} is thinking", delay=0)
                    if ttft is None and ((isinstance(text, str) and text) or (isinstance(think, str) and think)):
                        ttft = time.monotonic() - t0
                    if s(choice, "finish_reason"):
                        finish = choice["finish_reason"]
                if isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
            break
        except ApiError as e:
            fits = e.retry_after is not None and ctx.budget.remaining() > e.retry_after + 5
            if tries < 3 and fits and (e.status == 429 or (e.status == 503 and e.code == "busy")):
                time.sleep(e.retry_after or 1)
                continue
            raise ctx.api_failure(e, lines=[]) from None
        except NetError as e:
            if e.code == "timeout" and not answer:
                return _no_answer(ctx, name, m)
            if not answer:
                raise ctx.net_failure(e) from None
            out_of_time = True
            break
        except KeyboardInterrupt:
            if not answer:
                raise
            out_of_time = True
            break
    p.unspin()
    if live is not None:
        live.close()
    if out_of_time and not answer and not reasoning and finish is None and not stream_error:
        return _no_answer(ctx, name, m)

    r = Result(status="answered", next=["env", name, "--write", ".env"])
    text = "".join(answer)
    cut = r.add_block("answer", text if text else ("(no text: the model returned only its reasoning)" if reasoning else "(empty)"))
    if cut:
        r.add("cut", f"{cut} more characters not shown")
    pin, pout = n(usage, "prompt_tokens"), n(usage, "completion_tokens")
    price = d(m, "price")
    pi, po = n(price, "input_per_mtok"), n(price, "output_per_mtok")
    parts = [f"{int(pin)} in, {int(pout)} out" if pin is not None and pout is not None else "unknown"]
    cost = None
    if pin is not None and pout is not None and pi is not None and po is not None:
        cost = pin * pi / 1e6 + pout * po / 1e6
        parts.append(f"cost: {fmt.usd(cost)}")
    if ttft is not None:
        parts.append(f"first_token: {ttft:.1f} s")
    r.add_raw("tokens", "   ".join(parts))
    sep = f" {p.style.sep} "
    stats = [f"{int(pin)} tokens in{sep}{int(pout)} out"] if pin is not None and pout is not None else []
    stats += [fmt.usd(cost)] if cost is not None else []
    stats += [f"first token {ui.short(ttft, precise=True)}"] if ttft is not None else []
    r.human.update(stats=sep.join(stats), skip=("cut",) if live and live.chars else (),
                   streamed=bool(live and live.chars), quiet=True)
    if finish == "length":
        r.add("stop", "length: the answer hit --max-tokens")
    r.data = {"model": name, "answer": text, "finish_reason": finish, "usage": usage or None, "cost_usd": cost,
              "first_token_s": round(ttft, 3) if ttft is not None else None}
    if stream_error:
        code = safe_code(s(stream_error, "code"), "stream_interrupted")
        r.status, r.exit, r.next = "error", FAILED, list(ctx.self_cmd)
        r.error = {"code": code, "message": s(stream_error, "message") or "The answer stopped early."}
        r.add("error", code, 80).add("message", r.error["message"], 400)
    elif out_of_time:
        r.status, r.exit, r.next = "cut", NOT_FINISHED, list(ctx.self_cmd)
        r.add("note", "The answer was cut: the time for this command ran out. Use a smaller --max-tokens.")
    return r


def _no_answer(ctx: Ctx, name: str, m: Dict[str, Any]) -> Result:
    """No first token inside the budget. Worded from the model's ``awake`` field, read before the request: say the
    model was asleep only when the API said so, and never promise when it will answer."""
    awake = m.get("awake")
    if awake is False:
        message = "No answer yet. A sleeping model wakes on the first request; run the same command again."
    elif awake is True:
        message = "No answer yet. The model was awake, so this was not a cold start; run the same command again."
    else:
        message = "No answer yet; run the same command again."
    r = Result(status="no_answer", exit=NOT_FINISHED, next=list(ctx.self_cmd),
               data={"model": name, "awake": awake if isinstance(awake, bool) else None})
    r.error = {"code": "timeout", "message": message}
    r.add("model", name).add("error", "timeout").add("message", message)
    r.add("waited", f"{int(ctx.budget.elapsed())} s")
    if awake is False:
        r.add("cold_start", s(m, "cold_start"))
    return r
