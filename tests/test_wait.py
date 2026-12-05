"""--wait: long polls, timeouts, Ctrl-C, and surviving dropped connections, 5xx and 429 mid-wait."""

from __future__ import annotations

import signal
import subprocess
import sys
import time
import unittest

from tests.base import CliTest


class Wait(CliTest):
    def setUp(self) -> None:
        super().setUp()
        self.key = self.stub.add_key("management")

    def test_long_poll_sends_wait(self) -> None:
        self.c2("deploy", "acme/receipts-9b", C2_API_KEY=self.key)
        r = self.c2("status", "receipts-9b", "--wait", C2_API_KEY=self.key)
        self.assertEqual(r.code, 0)
        waits = [int(x["query"]["wait"]) for x in self.stub.seen("GET", "/v1/models/receipts-9b") if "wait" in x["query"]]
        self.assertTrue(waits and all(40 <= w <= 50 for w in waits), waits)

    def test_timeout_exits_4_with_the_same_wait(self) -> None:
        self.stub.stall_hold_s = 1
        self.c2("deploy", "acme/stall-9b", C2_API_KEY=self.key)
        t0 = time.time()
        r = self.c2("status", "stall-9b", "--wait", "--timeout", "0.05", C2_API_KEY=self.key)
        self.assertLess(time.time() - t0, 20)
        self.assertEqual(r.code, 4, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("note"), "Still in progress after 0.05 min. The deploy continues.")
        self.assertEqual(r.next, "c2 status stall-9b --wait --timeout 0.05")
        r = self.c2("status", "stall-9b", "--wait", "--timeout", "0.05", "--json", C2_API_KEY=self.key)
        self.assertEqual(r.code, 4)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["status"], "importing")

    def test_wait_never_spins_when_the_api_answers_at_once(self) -> None:
        # a wait that comes back early with no change (no free long-poll slot, or a stalled model): c2 sleeps between
        # polls (3 s, backing off to 10 s) instead of asking again at once
        self.stub.stall_hold_s = 0
        self.c2("deploy", "acme/stall-9b", C2_API_KEY=self.key)
        before = len(self.stub.seen("GET", "/v1/models/stall-9b"))
        t0 = time.time()
        r = self.c2("status", "stall-9b", "--wait", "--timeout", "0.5", C2_API_KEY=self.key)
        took = time.time() - t0
        polls = len(self.stub.seen("GET", "/v1/models/stall-9b")) - before
        self.assertEqual(r.code, 4, r.out + r.err)
        self.assertContract(r)
        self.assertGreaterEqual(took, 25)
        self.assertLessEqual(polls, 10, f"{polls} polls in a 30 s wait")
        self.assertGreaterEqual(polls, 3)
        self.assertNotIn("rate_limit_exceeded", r.out + r.err)

    def test_no_free_wait_slot_is_not_a_busy_loop(self) -> None:
        self.stub.max_waits = 0  # every ?wait= answers at once with the current state
        self.c2("deploy", "acme/receipts-9b", C2_API_KEY=self.key)
        before = len(self.stub.seen("GET", "/v1/models/receipts-9b"))
        r = self.c2("status", "receipts-9b", "--wait", "--timeout", "0.2", C2_API_KEY=self.key)
        self.assertEqual(r.code, 4, r.out + r.err)
        self.assertLessEqual(len(self.stub.seen("GET", "/v1/models/receipts-9b")) - before, 6)

    def test_deploy_wait_timeout(self) -> None:
        self.stub.stall_hold_s = 1
        r = self.c2("deploy", "acme/stall-9b", "--wait", "--timeout", "0.05", C2_API_KEY=self.key)
        self.assertEqual(r.code, 4, r.out)
        self.assertContract(r)
        self.assertEqual(r.next, "c2 status stall-9b --wait --timeout 0.05")

    def test_survives_drops_5xx_and_429(self) -> None:
        self.c2("deploy", "acme/receipts-9b", C2_API_KEY=self.key)
        self.stub.fault("/v1/models/receipts-9b", method="GET", drop=True)
        self.stub.fault("/v1/models/receipts-9b", method="GET", status=502, code="server_error", times=4)
        self.stub.fault("/v1/models/receipts-9b", method="GET", status=429, code="rate_limit_exceeded", retry_after_s=1, times=2)
        self.stub.fault("/v1/models/receipts-9b", method="GET", status=503, code="busy", retry_after_s=1)
        r = self.c2("status", "receipts-9b", "--wait", C2_API_KEY=self.key, timeout=180)
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertTrue((r.field("status") or "").startswith("ready"))
        self.assertIn("didn't answer", r.err)

    def test_retry_after_is_honored(self) -> None:
        self.stub.fault("/v1/account", status=429, code="rate_limit_exceeded", retry_after_s=2)
        t0 = time.time()
        r = self.c2("whoami", C2_API_KEY=self.key)
        self.assertEqual(r.code, 0, r.out)
        self.assertGreaterEqual(time.time() - t0, 2)

    def test_retry_after_longer_than_the_budget_says_when(self) -> None:
        self.stub.fault("/v1/account", status=429, code="rate_limit_exceeded", retry_after_s=600, message="Try again in 10 minutes.")
        r = self.c2("whoami", C2_API_KEY=self.key)
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("retry_after"), "600 s")
        self.assertEqual(r.next, "c2 whoami")

    def test_post_without_idempotency_is_not_retried(self) -> None:
        self.c2("whoami", C2_API_KEY=self.key)
        self.stub.fault("/v1/models", method="DELETE", status=502, code="server_error")
        self.stub.add_model("x1", "acme/x1")
        r = self.c2("delete", "x1", "--yes", C2_API_KEY=self.key)
        self.assertEqual(r.code, 1)
        self.assertEqual(len(self.stub.seen("DELETE", "/v1/models/x1")), 1)

    def test_post_with_idempotency_key_is_retried_with_the_same_key(self) -> None:
        self.stub.fault("/v1/models", method="POST", drop=True)
        r = self.c2("deploy", "acme/receipts-9b", C2_API_KEY=self.key)
        self.assertEqual(r.code, 0, r.out + r.err)
        posts = self.stub.seen("POST", "/v1/models")
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]["headers"]["idempotency-key"], posts[1]["headers"]["idempotency-key"])

    @unittest.skipIf(sys.platform == "win32", "SIGINT to a child process is POSIX only here")
    def test_ctrl_c_says_the_deploy_continues(self) -> None:
        self.stub.stall_hold_s = 30
        self.c2("deploy", "acme/stall-9b", C2_API_KEY=self.key)
        p = subprocess.Popen([sys.executable, "-m", "c2", "status", "stall-9b", "--wait"], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env(C2_API_KEY=self.key), cwd=self.work)
        deadline = time.time() + 20
        while time.time() < deadline and len(self.stub.seen("GET", "/v1/models/stall-9b")) < 2:
            time.sleep(0.1)
        time.sleep(0.3)
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 4, out + err)
        lines = out.rstrip().split("\n")
        self.assertIn("note: Stopped waiting. The deploy continues.", lines)
        self.assertEqual(lines[-1], "next: c2 status stall-9b --wait")
        self.assertNotIn("Traceback", err)
