"""C2_DEBUG=1 on a bug: the exception's type, its whole message and its last frames, with keys still redacted."""

from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from c2 import cli
from c2.commands import account
from tests.base import os_env

KEY = "cb_mk_" + "Q" * 30


def _deep(n: int) -> None:
    if n:
        _deep(n - 1)
    raise ValueError("a long message " + "word " * 120 + f"with a key {KEY} and the end marker ZZEND")


class Debug(unittest.TestCase):
    def run_bug(self, debug: str) -> str:
        out, err = io.StringIO(), io.StringIO()
        env = {**os_env(), "CLAUDECODE": "1", "C2_DEBUG": debug, "C2_API_KEY": KEY,
               "C2_API_URL": "http://127.0.0.1:9/v1", "C2_CONFIG_DIR": "/nonexistent-c2-test"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(account, "whoami", lambda ctx: _deep(3)), \
                redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["whoami"])
        self.assertEqual(code, 1)
        self.assertIn("error: internal_error", out.getvalue())
        self.assertTrue(out.getvalue().rstrip().split("\n")[-1].startswith("next: "))
        return err.getvalue()

    def test_debug_shows_the_whole_exception_and_frames(self) -> None:
        err = self.run_bug("1")
        self.assertIn("debug: builtins.ValueError: a long message", err)
        self.assertIn("ZZEND", err)  # the message is not cut
        self.assertIn("in _deep", err)
        self.assertIn("test_debug.py", err)
        self.assertGreater(err.count("\ndebug: "), 8)  # one frame per line, not one cut line
        self.assertNotIn(KEY, err)
        self.assertIn("cb_mk_[redacted]", err)

    def test_no_debug_no_trace(self) -> None:
        err = self.run_bug("")
        self.assertNotIn("Traceback", err)
        self.assertNotIn("ZZEND", err)


if __name__ == "__main__":
    unittest.main()
