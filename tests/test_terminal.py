"""The real CLI on a pseudo-terminal against the stub: the styled output a person gets, and the plain contract that
an agent, C2_PLAIN, TERM=dumb and --json still get on the very same terminal."""

from __future__ import annotations

import json
import re
import sys
import unittest
from typing import List

from tests.base import CliTest, Run

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x1b\x07]*(?:\x1b\\|\x07)")
SGR = re.compile(r"\x1b\[[0-9;]*m")
SHOW, HIDE = "\x1b[?25h", "\x1b[?25l"


def screen(text: str) -> List[str]:
    """What stays on the screen, line by line: escape sequences removed, and a line redrawn after a carriage return
    (the spinner) shows only what was drawn last."""
    return [ln.split("\r")[-1] for ln in ANSI.sub("", text).split("\n")]


@unittest.skipIf(sys.platform == "win32", "a pty is POSIX only")
class Terminal(CliTest):
    def setUp(self) -> None:
        super().setUp()
        self.key = self.stub.add_key("management")

    def person(self, **extra: str) -> dict:
        """A person at a terminal: no agent marker, a 256-color TERM, signed in through C2_API_KEY."""
        env = self.env(**{"C2_API_KEY": self.key, "TERM": "xterm-256color", **extra})
        env.pop("CLAUDECODE", None)
        return env

    def agent(self, **extra: str) -> dict:
        return self.env(**{"C2_API_KEY": self.key, "TERM": "xterm-256color", **extra})  # CLAUDECODE=1 stays

    def assertNoContractLines(self, lines: List[str]) -> None:
        for ln in lines:
            self.assertFalse(ln.startswith(("next:", "model:", "status:", "error:", "link:", "ask:")), ln)

    def assertCursorBack(self, text: str) -> None:
        if HIDE in text:
            self.assertGreater(text.rfind(SHOW), text.rfind(HIDE), "the cursor was hidden and never shown again")

    # ---------------------------------------------------------------------------------------------- a person

    def test_deploy_as_a_person(self) -> None:
        code, text = self.in_pty("deploy", "acme/receipts-9b", env=self.person())
        self.assertEqual(code, 0, text)
        lines = screen(text)
        self.assertIn("Deploying acme/receipts-9b", lines)
        done = [ln for ln in lines if re.match(r"^  ✓ \S", ln)]
        self.assertGreaterEqual(len(done), 3, lines)
        self.assertTrue(done[0].startswith("  ✓ Reading the model"), done)
        self.assertTrue(all(re.search(r"\d+(\.\d)?s$|\dm \d\ds$", ln) for ln in done), done)  # each with its time
        self.assertTrue(any(re.match(r"^✓ receipts-9b is ready", ln) for ln in lines), lines)
        self.assertTrue(any('c2 invoke receipts-9b "Say hello"' in ln and "Try it" in ln for ln in lines), lines)
        self.assertTrue(any("c2 env receipts-9b --write .env" in ln and "Add to an app" in ln for ln in lines), lines)
        self.assertNoContractLines(lines)
        self.assertIn(HIDE, text)
        self.assertCursorBack(text)
        self.assertTrue(text.endswith(SHOW), repr(text[-40:]))
        self.assertNoSecrets(Run(code, text, ""))
        self.assertTrue(self.stub.seen("GET", "/v1/models/receipts-9b"))  # it watched the deploy

    def test_deploy_no_wait_returns_while_it_deploys(self) -> None:
        code, text = self.in_pty("deploy", "acme/receipts-9b", "--no-wait", env=self.person())
        self.assertEqual(code, 0, text)
        lines = screen(text)
        self.assertTrue(any(re.match(r"^◐ receipts-9b is deploying", ln) for ln in lines), lines)
        self.assertTrue(any(re.match(r"^  ○ .*still running$", ln) for ln in lines), lines)
        self.assertTrue(any("c2 status receipts-9b --wait" in ln for ln in lines), lines)
        self.assertNoContractLines(lines)
        self.assertCursorBack(text)
        self.assertEqual(self.stub.models["receipts-9b"].status, "importing")

    def test_a_failed_deploy_marks_its_step(self) -> None:
        code, text = self.in_pty("deploy", "acme/flaky-9b", env=self.person())
        self.assertEqual(code, 1, text)
        lines = screen(text)
        failed = [ln for ln in lines if re.match(r"^  ✗ \S", ln)]
        self.assertEqual(len(failed), 1, lines)
        self.assertTrue(failed[0].startswith("  ✗ Starting the engine"), failed)
        self.assertIn("✗ The engine didn't start in time. Nothing was billed.", lines)
        self.assertTrue(any("c2 deploy acme/flaky-9b" in ln and "Run again" in ln for ln in lines), lines)
        self.assertNoContractLines(lines)
        self.assertCursorBack(text)

    def test_invoke_as_a_person(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        code, text = self.in_pty("invoke", "receipts-9b", "Say hello", env=self.person())
        self.assertEqual(code, 0, text)
        lines = screen(text)
        self.assertIn("  Hello! How can I help?", lines)
        self.assertNotIn("answer:", text)
        self.assertNoContractLines(lines)
        self.assertCursorBack(text)
        # the tokens, the cost and the time to the first token, on one line (ui.render's ``stats``)
        self.assertTrue(any("tokens in" in ln for ln in lines),
                        f"no stats line: invoke sets human['skip'] to include 'tokens', so ui.render drops the stats line too:\n{text!r}")

    def test_status_list_as_a_person(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.stub.add_model("stall-9b", "acme/stall-9b", plan="stall")
        code, text = self.in_pty("status", env=self.person())
        self.assertEqual(code, 0, text)
        lines = screen(text)
        head = next((ln for ln in lines if ln.strip().startswith("NAME")), "")
        self.assertRegex(head, r"^  NAME\s+STATUS\s+SIZE\s+PRICE")
        self.assertTrue(any(re.match(r"^  receipts-9b\s+● ready\s", ln) for ln in lines), lines)
        self.assertTrue(any(re.match(r"^  stall-9b\s+◐ importing\s", ln) for ln in lines), lines)
        self.assertTrue(any(re.match(r"^  Balance\s+\$4\.98$", ln) for ln in lines), lines)
        self.assertNoContractLines(lines)
        self.assertFalse(any(ln.startswith(("models:", "balance:")) for ln in lines), lines)

    def test_an_error_as_a_person(self) -> None:
        code, text = self.in_pty("invoke", "nope", "hi", env=self.person())
        self.assertEqual(code, 1, text)
        lines = screen(text)
        self.assertIn('✗ No model or deploy called "nope" in this account.', lines)
        self.assertTrue(any(ln.strip().startswith("model_not_found") for ln in lines), lines)
        self.assertTrue(any(re.match(r"^  See models\s+c2 status$", ln) for ln in lines), lines)
        self.assertNoContractLines(lines)

    def test_help_and_version_as_a_person(self) -> None:
        code, text = self.in_pty("--help", env=self.person())
        self.assertEqual(code, 0, text)
        plain = "\n".join(screen(text))
        self.assertIn("Commands", plain)
        self.assertIn("deploy SOURCE", plain)
        self.assertIsNotNone(SGR.search(text))
        self.assertFalse(any(ln.startswith("next:") for ln in screen(text)))
        code, text = self.in_pty("--version", env=self.person())
        self.assertEqual(code, 0, text)
        self.assertRegex("\n".join(screen(text)), r"(?m)^c2 \d+\.\d+\.\d+ \(")

    def test_no_secret_reaches_the_terminal(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        for args in (("whoami",), ("env", "receipts-9b", "--write", ".env"), ("keys", "list"), ("invoke", "receipts-9b", "hi")):
            with self.subTest(args=args):
                code, text = self.in_pty(*args, env=self.person())
                self.assertEqual(code, 0, text)
                self.assertNoSecrets(Run(code, text, ""))
                self.assertNotIn(self.key, text)

    def test_no_color_keeps_the_layout(self) -> None:
        code, text = self.in_pty("deploy", "acme/receipts-9b", env=self.person(NO_COLOR="1"))
        self.assertEqual(code, 0, text)
        self.assertIsNone(SGR.search(text), repr(SGR.search(text)))
        lines = screen(text)
        self.assertIn("Deploying acme/receipts-9b", lines)
        self.assertTrue(any(re.match(r"^  ✓ Reading the model", ln) for ln in lines), lines)
        self.assertTrue(any(re.match(r"^✓ receipts-9b is ready", ln) for ln in lines), lines)
        self.assertNoContractLines(lines)

    def test_sign_in_as_a_person(self) -> None:
        self.stub.approve_after_polls = 2
        self.stub.device_interval = 1
        env = self.person()
        env.pop("C2_API_KEY")
        code, text = self.in_pty("whoami", env=env)
        self.assertEqual(code, 0, text)
        lines = screen(text)
        self.assertIn("Sign in to Cerebellum Cloud", lines)
        self.assertTrue(any(re.match(r"^  https://www\.cerebellumlabs\.ai/cloud/device/\?code=[A-Z]{4}-[A-Z]{4}$", ln) for ln in lines), lines)
        self.assertTrue(any(re.match(r"^  ✓ Signed in as ada@example\.com", ln) for ln in lines), lines)
        self.assertTrue(any(re.match(r"^  Account\s+ada@example\.com$", ln) for ln in lines), lines)
        self.assertNoContractLines(lines)
        self.assertCursorBack(text)
        self.assertNoSecrets(Run(code, text, ""))

    # ---------------------------------------------------------------------------------------------- the plain contract

    def test_an_agent_on_a_terminal_gets_the_piped_contract(self) -> None:
        self.stub.add_model("ready-9b", "acme/ready-9b")
        cases = [("deploy", "acme/receipts-9b"), ("status",), ("status", "receipts-9b"), ("status", "ready-9b"),
                 ("invoke", "nope", "hi"), ("deploy", "--bogus"), ("--help",)]
        for args in cases:
            with self.subTest(args=args):
                piped = self.c2(*args, C2_API_KEY=self.key)
                code, text = self.in_pty(*args, env=self.agent())
                self.assertEqual(code, piped.code, text)
                self.assertNotIn("\x1b", text)
                self.assertEqual(piped.err, "")
                req = re.compile(r"req_[0-9a-f]+")
                self.assertEqual(req.sub("req_", text), req.sub("req_", piped.out))  # the same state, the same bytes
                if args != ("--help",):  # help is longer than a result may be
                    self.assertContract(Run(code, text, ""))
                self.assertTrue(text.endswith("\nnext: c2 " + piped.next[3:] + "\n") if piped.next else False, text)

    def test_plain_at_a_terminal_for_c2_plain_and_dumb(self) -> None:
        first = self.c2("deploy", "acme/receipts-9b", C2_API_KEY=self.key)
        self.assertEqual(first.code, 0, first.out)
        for extra in ({"C2_PLAIN": "1"}, {"TERM": "dumb"}, {"CI": "true"}):
            with self.subTest(extra=extra):
                for args in (("deploy", "acme/receipts-9b"), ("status",)):
                    piped = self.c2(*args, env=self.person(**extra))
                    code, text = self.in_pty(*args, env=self.person(**extra))
                    self.assertEqual(code, piped.code, text)
                    self.assertNotIn("\x1b", text)
                    self.assertEqual(text, piped.out)
                    self.assertContract(Run(code, text, ""))
                    if args[0] == "deploy":
                        self.assertEqual(Run(code, text, "").field("model"), "receipts-9b")

    def test_json_on_a_terminal_is_one_object(self) -> None:
        for args in (("deploy", "acme/receipts-9b", "--json"), ("status", "--json"), ("invoke", "nope", "hi", "--json"), ("--help", "--json")):
            with self.subTest(args=args):
                code, text = self.in_pty(*args, env=self.person())
                self.assertNotIn("\x1b", text)
                obj = json.loads(text)
                self.assertIsInstance(obj, dict)
                self.assertEqual(obj["ok"], code == 0)
                self.assertContract(Run(code, text, ""), json_mode=True)

    def test_exit_codes_match_the_plain_run(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.stub.add_model("stall-9b", "acme/stall-9b", plan="stall")
        cases = [(("status",), 0), (("invoke", "nope", "hi"), 1), (("deploy", "--bogus"), 2), (("status", "x", "--timeout", "1"), 2),
                 (("billing", "add", "25"), 3), (("status", "stall-9b", "--wait", "--timeout", "0.02"), 4)]
        for args, want in cases:
            with self.subTest(args=args):
                piped = self.c2(*args, C2_API_KEY=self.key)
                self.assertEqual(piped.code, want, piped.out)
                code, text = self.in_pty(*args, env=self.person())
                self.assertEqual(code, want, text)
                self.assertNoContractLines(screen(text))
                self.assertCursorBack(text)
        # a step for a person shows its link
        code, text = self.in_pty("billing", "add", "25", env=self.person())
        self.assertTrue(any(re.match(r"^  https://checkout\.stripe\.com/\S+$", ln) for ln in screen(text)), text)
        # not finished: says so, and offers the same wait
        code, text = self.in_pty("status", "stall-9b", "--wait", "--timeout", "0.02", env=self.person())
        lines = screen(text)
        self.assertTrue(any("Still in progress after 0.02 min" in ln for ln in lines), lines)
        self.assertTrue(any(re.match(r"^  Run again\s+c2 status stall-9b --wait --timeout 0\.02$", ln) for ln in lines), lines)


if __name__ == "__main__":
    unittest.main()
