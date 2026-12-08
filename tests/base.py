"""Running the real CLI (``python -m c2``) as a subprocess against the stub, with a clean environment."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from tests.stub_api import Stub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
RESERVED = ("next:", "link:", "ask:", "error:")


@dataclass
class Run:
    code: int
    out: str
    err: str

    @property
    def lines(self) -> List[str]:
        return self.out.rstrip("\n").split("\n")

    def field(self, label: str) -> Optional[str]:
        for ln in self.lines:
            if ln.startswith(label + ": "):
                return ln[len(label) + 2:]
        return None

    @property
    def next(self) -> Optional[str]:
        return self.field("next")

    @property
    def json(self) -> Dict[str, Any]:
        return json.loads(self.out)


def os_env() -> Dict[str, str]:
    """The variables the operating system needs and nothing else. On Windows, Python 3.13's
    ssl.create_default_context fails once SYSTEMROOT is gone (CI saw "[SSL] unknown error"), so tests that clear
    the environment in process start from this too."""
    keep = ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "COMSPEC", "PATHEXT", "WINDIR")
    return {k: os.environ[k] for k in keep if k in os.environ}


def clean_env(**extra: str) -> Dict[str, str]:
    """Only what a process needs: no agent markers, proxies or keys from the machine running the tests."""
    env = os_env()
    env["PYTHONPATH"] = SRC
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra)
    return env


class CliTest(unittest.TestCase):
    """A fresh stub and config folder per test."""

    stub: Stub

    def setUp(self) -> None:
        self.stub = Stub().start()
        self.addCleanup(self.stub.stop)
        self.tmp = tempfile.mkdtemp(prefix="c2-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.cfg = os.path.join(self.tmp, "config")
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.home)
        os.makedirs(self.work)

    def env(self, **extra: str) -> Dict[str, str]:
        base = {"C2_API_URL": self.stub.url, "C2_CONFIG_DIR": self.cfg, "HOME": self.home, "USERPROFILE": self.home,
                "CLAUDECODE": "1", "GIT_CONFIG_NOSYSTEM": "1",
                "C2_NO_BROWSER": "1"}  # a test never opens a browser on the machine that runs it
        base.update(extra)
        return clean_env(**{k: v for k, v in base.items() if v is not None})

    def c2(self, *args: str, stdin: str = "", env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None,
           timeout: float = 120, **extra: str) -> Run:
        p = subprocess.run([sys.executable, "-m", "c2", *args], input=stdin, capture_output=True, text=True, encoding="utf-8",
                           env=env or self.env(**extra), cwd=cwd or self.work, timeout=timeout)
        return Run(p.returncode, p.stdout, p.stderr)

    def in_pty(self, *args: str, env: Dict[str, str], timeout: float = 90, cols: int = 100, rows: int = 30) -> Tuple[int, str]:
        """Runs c2 with stdin, stdout and stderr on one pseudo-terminal of ``cols`` x ``rows`` (POSIX only). Returns the
        exit code and everything the terminal received, escape sequences included, with CRLF made LF."""
        import fcntl
        import pty
        import select
        import struct
        import termios

        main, sub = pty.openpty()
        fcntl.ioctl(sub, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        p = subprocess.Popen([sys.executable, "-m", "c2", *args], stdin=sub, stdout=sub, stderr=sub, env=env, cwd=self.work)
        os.close(sub)
        out = b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            ready, _, _ = select.select([main], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(main, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if p.poll() is not None and not ready:
                break
        if p.poll() is None:
            p.kill()
        p.wait(10)
        os.close(main)
        return p.returncode, out.decode("utf-8", "replace").replace("\r\n", "\n")

    # ---------------------------------------------------------------------------------------------- helpers

    def signed_in(self) -> str:
        """Saves a management key for the stub's URL through the real sign-in flow."""
        r = self.c2("login")
        self.assertEqual(r.code, 3, r.out + r.err)
        self.stub.approve()
        r = self.c2("login")
        self.assertEqual(r.code, 0, r.out + r.err)
        with open(os.path.join(self.cfg, "credentials.json"), encoding="utf-8") as f:
            return json.load(f)["entries"][self.stub.url]["api_key"]

    def assertContract(self, r: Run, json_mode: bool = False) -> None:
        """Every output ends with exactly one next: line, no reserved label is repeated, and nothing leaks."""
        if json_mode:
            obj = r.json
            for k in ("ok", "status", "next"):
                self.assertIn(k, obj, r.out)
            self.assertIn("run", obj["next"])
            if r.code in (1, 2):
                self.assertIn("error", obj, r.out)
                self.assertIn("code", obj["error"])
            self.assertEqual(obj["ok"], r.code == 0)
        else:
            lines = r.lines
            self.assertTrue(lines[-1].startswith("next: "), r.out)
            self.assertEqual(sum(1 for ln in lines if ln.startswith("next:")), 1, r.out)
            for label in ("link:", "ask:", "error:"):
                self.assertLessEqual(sum(1 for ln in lines if ln.startswith(label)), 1, r.out)
            self.assertLessEqual(len(lines), 30, r.out)
            if r.code == 3:
                self.assertIsNotNone(r.field("ask"), r.out)
                if r.field("link") is None:  # a decision for the person (try again? submit for review?) has no link
                    self.assertIn("Ask the person whether", r.field("ask") or "", r.out)
        self.assertNoSecrets(r)

    def assertNoSecrets(self, r: Run) -> None:
        text = r.out + r.err
        for secret in list(self.stub.keys) + list(self.stub.devices):
            self.assertNotIn(secret, text)
        self.assertNotRegex(text, r"cb_[a-z]{2}_[A-Za-z0-9]{8,}")
        self.assertNotRegex(text, r"(?i)bearer\s+[A-Za-z0-9_]{8,}")
