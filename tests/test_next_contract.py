"""The output contract's rule: every next: line is runnable exactly as printed.

Over every command and the error paths the stub can produce, each next: line (and --json's next.run) must:
- start with c2 and parse as a shell command line;
- hold no placeholder: no <...>, no NAME/ID/AMOUNT-style stand-in, nothing the user would have to fill in;
- pass c2's own argument checks as printed (run in this process with the API call stubbed out: exit code not 2);
- never be destructive or irreversible (delete --yes, keys revoke, logout, billing add, --request-review) unless it
  is the command the person just ran, or (--request-review only) the output asks the person about exactly that.

What this proves: the rule holds for these scenarios. It doesn't prove the next command succeeds against the API.
"""

from __future__ import annotations

import io
import os
import re
import shlex
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import List, Tuple
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from c2 import cli
from c2.output import Result
from tests.base import CliTest, Run

LINK = "https://bucket.example.com/m.safetensors?X-Amz-Signature=deadbeefdeadbeef"
PLACEHOLDER = re.compile(r"<[^>]*>|\b(NAME|ID|AMOUNT|SOURCE|MODEL|FILE|PROMPT|KEY|OTHER)\b|\.\.\.")
FAULTS = [  # (path, method, status, code)
    ("/v1/account", "GET", 401, "not_signed_in"), ("/v1/account", "GET", 401, "invalid_api_key"), ("/v1/account", "GET", 403, "key_scope"),
    ("/v1/account", "GET", 400, "invalid_request"), ("/v1/account", "GET", 404, "not_found"), ("/v1/account", "GET", 503, "management_api_off"),
    ("/v1/account", "GET", 500, "server_error"), ("/v1/account", "GET", 429, "rate_limit_exceeded"),
    ("/v1/models", "POST", 402, "insufficient_credits"), ("/v1/models", "POST", 403, "model_limit"), ("/v1/models", "POST", 503, "capacity"),
    ("/v1/models", "POST", 422, "idempotency_key_reused"), ("/v1/models", "POST", 503, "busy"),
    ("/v1/keys", "POST", 403, "key_limit"), ("/v1/models/receipts-9b", "DELETE", 404, "model_not_found"),
    ("/v1/models/receipts-9b", "GET", 404, "model_not_found"),
]


def runnable(line: str) -> Tuple[bool, str]:
    """True when c2 accepts the command as printed (its argument checks), with no call made."""
    tokens = shlex.split(line)
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(cli, "_dispatch", lambda *a, **k: Result()), mock.patch.object(cli, "_skill", lambda *a, **k: Result()), \
            mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), redirect_stdout(out), redirect_stderr(err):
        code = cli.main(tokens[1:])
    return code != 2, out.getvalue()


class EveryNextIsRunnable(CliTest):
    def setUp(self) -> None:
        super().setUp()
        self.key = self.stub.add_key("management", name="ci")
        self.seen: List[Tuple[List[str], Run]] = []

    def run_c2(self, *args: str, key: bool = True, **extra: str) -> Run:
        r = self.c2(*args, **({"C2_API_KEY": self.key} if key else {}), **extra)
        self.seen.append((list(args), r))
        return r

    def check_all(self) -> None:
        problems: List[str] = []
        for args, r in self.seen:
            if "--json" in args:
                nxt = r.json["next"]["run"]
            else:
                lines = r.out.rstrip("\n").split("\n")
                nxt = lines[-1][len("next: "):] if lines[-1].startswith("next: ") else ""
            where = f"c2 {' '.join(args)} (exit {r.code}) -> next: {nxt}"
            if not nxt.startswith("c2"):
                problems.append(f"{where}: doesn't start with c2")
                continue
            if PLACEHOLDER.search(nxt):
                problems.append(f"{where}: placeholder")
            try:
                ok, text = runnable(nxt)
            except ValueError as e:
                problems.append(f"{where}: doesn't parse ({e})")
                continue
            if not ok:
                problems.append(f"{where}: c2 refuses it as printed: {text.strip()}")
            tokens = shlex.split(nxt)[1:]
            own = [a for a in args if a != "--json"]
            destructive = ((tokens[:1] == ["delete"] and "--yes" in tokens) or tokens[:2] == ["keys", "revoke"] or tokens[:1] == ["logout"]
                           or tokens[:2] == ["billing", "add"])
            if destructive and tokens != own:
                problems.append(f"{where}: destructive")
            if "--request-review" in tokens and "--request-review" not in own:
                asked = "Ask the person whether to submit this model for review." in r.out or (
                    "--json" in args and "submit this model for review" in str(r.json["next"].get("person")))
                if not asked:
                    problems.append(f"{where}: submits for review without asking the person")
        self.assertEqual(problems, [], "\n".join(problems))
        self.assertGreater(len(self.seen), 60)

    def test_every_command_and_error_path(self) -> None:
        st = self.stub
        st.add_model("receipts-9b", "acme/receipts-9b")
        # every command, model ready
        for args in (["status"], ["status", "receipts-9b"], ["status", "receipts-9b", "--wait"], ["invoke", "receipts-9b", "hi"],
                     ["env", "receipts-9b"], ["env", "receipts-9b", "--write", ".env"], ["logs", "receipts-9b"], ["logs", "receipts-9b", "--errors"],
                     ["usage"], ["whoami"], ["link", "hf"], ["keys", "list"], ["keys", "create", "app", "--write", "app.env"], ["keys", "create", "app", "--show"],
                     ["billing"], ["billing", "add", "25"], ["guide"], ["guide", "deploy"], ["guide", "call"], ["guide", "errors"],
                     ["guide", "auth"], ["--help"], ["deploy", "--help"], ["--version"], ["inspect", "acme/receipts-9b-GGUF"],
                     ["inspect", "acme/blocked-9b"], ["inspect", "acme/mistral-review"], ["inspect", "acme/slow-9b"], ["inspect", LINK],
                     ["deploy", "acme/receipts-9b"], ["delete", "receipts-9b"], ["status", "--json"], ["keys", "list", "--json"],
                     ["skill", "show"], ["skill", "install"], ["skill", "install"], ["skill", "install", "--project", "--agent", "codex"],
                     ["skill", "install", "--json"], ["skill", "--help"], ["skill"], ["skill", "install", "--agent", "aider"]):
            self.run_c2(*args)
        # deploys in each state
        st.hf_linked = False
        for args in (["deploy", "acme/mistral-review"], ["deploy", "acme/mistral-review", "--json"], ["status", "mistral-review"],
                     ["deploy", "acme/mistral-review", "--request-review"], ["deploy", "acme/blocked-9b"], ["deploy", "acme/private-9b"],
                     ["status", "private-9b"], ["deploy", "acme/flaky-9b", "--wait"], ["status", "flaky-9b"], ["deploy", "acme/badfiles-9b", "--wait"],
                     ["deploy", "acme/waitlist-9b"], ["status", "waitlist-9b"], ["deploy", "other/receipts-9b"],
                     ["deploy", LINK, "--name", "linked"], ["deploy", "acme/stall-9b", "--wait", "--timeout", "0.05"],
                     ["status", "stall-9b", "--wait", "--timeout", "0.05"], ["status", "nope"]):
            self.run_c2(*args)
        st.hf_linked = True
        # API errors, each with the documented code
        for path, method, status, code in FAULTS:
            st.fault(path, method=method, status=status, code=code, message=f"Message for {code}.", times=3,
                     retry_after_s=120 if status in (429, 503) else None)
            if path == "/v1/account":
                self.run_c2("whoami")
            elif path == "/v1/models" and method == "POST":
                self.run_c2("deploy", "acme/new-9b")
                self.run_c2("deploy", LINK, "--name", "fromlinks")
            elif path == "/v1/keys":
                self.run_c2("env", "receipts-9b", "--write", "other.env")
            elif method == "DELETE":
                self.run_c2("delete", "receipts-9b", "--yes")
            else:
                self.run_c2("status", "receipts-9b")
            st.faults.clear()
        # invoke failures; a long prompt; a paused model
        for chat_error in ("busy", "model_unavailable"):
            st.chat_error = chat_error
            self.run_c2("invoke", "receipts-9b", "hi", _C2_BUDGET_S="4")
            self.run_c2("invoke", "receipts-9b", "x" * 300, _C2_BUDGET_S="4")
        st.chat_error = None
        st.stream_error = {"code": "stream_interrupted", "message": "The engine stopped."}
        self.run_c2("invoke", "receipts-9b", "hi")
        st.stream_error = None
        st.models["receipts-9b"].status = "paused"
        self.run_c2("status", "receipts-9b")
        self.run_c2("invoke", "receipts-9b", "hi")
        st.credits = 0
        self.run_c2("billing")
        # keys
        other = st.add_key("management", name="laptop")
        self.run_c2("keys", "revoke", st.keys[other]["id"])
        self.run_c2("keys", "revoke", st.keys[self.key]["id"])
        self.run_c2("keys", "revoke", "00000000-0000-0000-0000-000000000000")
        # files
        subprocess.run(["git", "init", "-q"], cwd=self.work, check=False, capture_output=True)
        self.run_c2("env", "receipts-9b", "--write", "nodir/.env")
        # usage errors
        for args in (["deploy"], ["deploy", "acme/x", "--timeout", "5"], ["status", "--wait"], ["invoke", "m"], ["keys"], ["frobnicate"],
                     ["keys", "revoke", "abc"], ["billing", "add", "ten"], ["deploy", "./weights"], ["deploy", LINK]):
            self.run_c2(*args)
        # sign-in: a link, then denied, expired, key_limit
        for args in (["whoami"], ["deploy", "acme/receipts-9b"], ["invoke", "receipts-9b", "x" * 300]):
            self.run_c2(*args, key=False)
        st.deny()
        self.run_c2("whoami", key=False)
        self.run_c2("whoami", key=False)
        st.expire_devices()
        self.run_c2("whoami", key=False)
        st.management_keys_full = True
        st.approve()
        self.run_c2("login", key=False)
        st.management_keys_full = False
        self.run_c2("logout", key=False)
        self.check_all()


if __name__ == "__main__":
    unittest.main()
