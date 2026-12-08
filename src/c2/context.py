"""What one run of c2 knows: the environment, the API client, the printer, and the command it is running."""

from __future__ import annotations

import sys
from typing import Any, Dict, List, Mapping, Optional

from c2 import auth, ui
from c2.agent import detect_agent, launcher, user_agent
from c2.config import api_url, config_dir
from c2.credentials import CREDENTIALS, PENDING, Store
from c2.http import ApiError, Budget, Client, NetError, Response
from c2.nextstep import Step, fallback_for, pairs, resolve
from c2.output import FAILED, NEEDS_PERSON, Cmd, Exit, Printer, Result
from c2.text import safe_code

# Every command returns within this many seconds unless --wait asks it to stay (the API holds a wait for 50).
BUDGET_S = 50.0


class Ctx:
    def __init__(self, env: Mapping[str, str], printer: Printer, self_cmd: Cmd, budget_s: Optional[float] = None,
                 source: Optional[str] = None, model: Optional[str] = None):
        self.env: Dict[str, str] = dict(env)
        self.printer = printer
        self.self_cmd: List[Any] = list(self_cmd)
        printer.self_cmd = self.self_cmd
        self.agent = detect_agent(self.env)
        self.api = api_url(self.env)
        self.dir = config_dir(self.env)
        self.credentials = Store(self.dir, CREDENTIALS, printer.note)
        self.pending = Store(self.dir, PENDING, printer.note)
        if budget_s is None:
            override = self.env.get("_C2_BUDGET_S", "")  # tests only: a shorter budget
            budget_s = float(override) if override.replace(".", "", 1).isdigit() else BUDGET_S
        self.budget_s = budget_s
        self.budget = Budget(budget_s)
        debug = printer.debug if self.env.get("C2_DEBUG", "") not in ("", "0", "false") else None
        self.client = Client(self.api, user_agent(self.agent), self.env, self.budget, debug=debug)
        self.key_source = ""
        self.signed_in_once = False
        self.source = source
        self.model = model
        self.interactive = (
            self.agent is None
            and _isatty(sys.stdin)
            and _isatty(sys.stdout)
            and not printer.json_mode
        )

    # ---------------------------------------------------------------------------------------------- calls

    def fresh_budget(self, seconds: Optional[float] = None) -> None:
        """A new time budget for what follows (the command itself, after a person signed in at the terminal)."""
        self.budget = Budget(self.budget_s if seconds is None else seconds)
        self.client.budget = self.budget

    def key(self) -> Optional[str]:
        return auth.current_key(self)

    def call(self, method: str, path: str, *, body: Any = None, query: Optional[Dict[str, Any]] = None,
             timeout: float = 30.0, idempotent: Optional[bool] = None, key: Optional[str] = None) -> Response:
        """An authenticated API call. A saved key the API refuses is dropped and sign-in runs again, once."""
        key = key or self.key()
        try:
            return self.client.request(method, path, key=key, body=body, query=query, timeout=timeout, idempotent=idempotent)
        except ApiError as e:
            if e.code in auth.SIGN_IN_CODES and self.key_source == "saved sign-in" and not self.signed_in_once:
                self.printer.note("The saved key was refused (expired or revoked). Signing in again.")
                auth.forget(self)
                key = auth.sign_in(self)
                return self.client.request(method, path, key=key, body=body, query=query, timeout=timeout, idempotent=idempotent)
            raise

    def stream(self, path: str, body: Any, timeout: float):
        key = self.key()
        return self.client.stream("POST", path, key=key, body=body, timeout=timeout)

    # ---------------------------------------------------------------------------------------------- errors

    def step_for(self, nxt: Any, code: str, fallback: Optional[Cmd] = None, suggested: Any = None) -> Step:
        return resolve(nxt, self.self_cmd, fallback or fallback_for(code, self.self_cmd, self.model, self.source, suggested))

    def api_failure(self, e: ApiError, lines: Optional[List[Any]] = None, hint: Optional[str] = None) -> Exit:
        """An API error in the one error shape. A step for a person exits 3; anything else exits 1. ``hint``: c2's
        own hint, in place of the API's."""
        nxt = e.error.get("next")
        if self.key_source == "C2_API_KEY" and e.code in ("invalid_api_key", "not_signed_in", "key_scope"):
            step = self._env_key_step(e)
        else:
            step = self.step_for(nxt, e.code, suggested=e.error.get("suggested_name"))
        if hint:
            step.hint = hint
        r = Result(status="error", exit=NEEDS_PERSON if step.kind == "person" else FAILED, next=step.cmd, lines=list(lines or []))
        r.error = {"code": e.code, "message": e.message, "http_status": e.status}
        if e.request_id:
            r.error["request_id"] = str(e.request_id)
        r.add("error", e.code, 80).add("message", e.message, 500)
        blockers = e.error.get("blockers")
        for b in blockers if isinstance(blockers, list) else []:
            if isinstance(b, dict):
                r.add("blocker", f"{safe_code(b.get('code'), 'unknown')}: {b.get('message')}", 300)
        if e.retry_after is not None:
            r.add("retry_after", f"{int(e.retry_after)} s")
            r.error["retry_after_s"] = int(e.retry_after)
        for label, value in pairs(step):
            if label == "link":
                r.add_raw(label, value)
            else:
                r.add(label, value, 400)
        if step.kind == "person":
            r.person = {"ask": step.ask or "", "link": step.link or ""}
        if e.request_id:
            r.add("request_id", e.request_id, 80)
        return Exit(r)

    def _env_key_step(self, e: ApiError) -> Step:
        api_step = resolve(e.error.get("next"), self.self_cmd)
        hint = "C2_API_KEY wins over a saved sign-in: replace it with a management key (cb_mk_), or unset it to sign in by link."
        if api_step.kind == "person":
            return Step("person", cmd=list(self.self_cmd), ask=api_step.ask, link=api_step.link, hint=hint)
        return Step("hint", cmd=["guide", "auth"], hint=hint)

    def net_failure(self, e: NetError, lines: Optional[List[Any]] = None) -> Exit:
        r = Result(status="error", exit=FAILED, next=list(self.self_cmd) if e.code != "tls_error" else ["guide", "errors"],
                   lines=list(lines or []))
        r.error = {"code": e.code, "message": e.message}
        r.add("error", e.code).add("message", e.message, 400).add("api", self.api)
        return Exit(r)


def _isatty(stream: Any) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def why_not_a_person(env: Mapping[str, str], json_mode: bool) -> Optional[str]:
    """None for a person at a terminal: no coding agent and not CI (``detect_agent`` answers ``ci`` there), not
    ``--json``, and stdin, stdout and stderr all terminals. Otherwise the reason, as words for a message. C2_PLAIN
    and TERM=dumb change only the layout: a person there is still a person."""
    agent = detect_agent(env)
    if agent == "ci":
        return "this is CI"
    if agent is not None:
        return "a coding agent was detected"
    if json_mode:
        return "--json was given"
    for name, stream in (("stdin", sys.stdin), ("stdout", sys.stdout), ("stderr", sys.stderr)):
        if not _isatty(stream):
            return f"{name} isn't a terminal"
    return None


def make_printer(json_mode: bool, env: Mapping[str, str]) -> Printer:
    term = ui.detect(env, json_mode, detect_agent(env), sys.stdout, sys.stderr)
    return Printer(json_mode, prefix=launcher(env), term=term)

