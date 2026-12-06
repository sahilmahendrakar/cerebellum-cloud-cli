"""Fuzzing: every command against a hostile API (tests/fuzz_api.py), run in this process for speed.

What this proves: for these seeds, no answer the fuzz server makes crashes c2 (no internal_error), every text output
ends with exactly one next: line, every --json output is one valid JSON object, exit codes stay in 0 to 4, and the
key never shows. What it doesn't prove: anything about answers the generator can't make.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import List, Tuple
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from c2 import cli
from tests.base import os_env
from tests.fuzz_api import FuzzApi

KEY = "cb_mk_AAAAAAAAAAAAAAAAAAAAAAAA"
COMMANDS = ["deploy acme/m1", "deploy acme/m1 --name m1 --request-review", "status m1", "status", "inspect acme/m1", "invoke m1 hi",
            "env m1", "env m1 --write .env", "logs m1", "usage", "whoami", "billing", "billing add 25", "link hf", "keys list",
            "keys create k --write k.env", "delete m1", "delete m1 --yes", "logout", "login", "status m1 --wait --timeout 0.02"]
SEEDS = int(os.environ.get("C2_FUZZ_SEEDS", "10"))


def run(argv: List[str], env: dict, cwd: str) -> Tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    os.chdir(cwd)
    try:
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err), \
                mock.patch("time.sleep", lambda s: None):
            code = cli.main(argv)
    finally:
        os.chdir(old)
    return code, out.getvalue(), err.getvalue()


class Fuzz(unittest.TestCase):
    def test_hostile_answers_never_break_the_contract(self) -> None:
        failures: List[str] = []
        for seed in range(1, SEEDS + 1):
            api = FuzzApi(seed).start()
            tmp = tempfile.mkdtemp(prefix="c2-fuzz-")
            try:
                for with_key in (True, False):
                    env = {**os_env(), "HOME": tmp, "C2_CONFIG_DIR": os.path.join(tmp, "cfg"), "C2_API_URL": api.url,
                           "CLAUDECODE": "1", "C2_DEBUG": "1", "_C2_BUDGET_S": "6"}
                    if with_key:
                        env["C2_API_KEY"] = KEY
                    for command in COMMANDS:
                        for json_mode in (False, True):
                            argv = command.split() + (["--json"] if json_mode else [])
                            code, out, err = run(argv, env, tmp)
                            where = f"seed {seed} key={with_key} [{' '.join(argv)}]"
                            if "internal_error" in out or "Traceback" in err:
                                failures.append(f"{where}: internal_error\n{out[-600:]}\n{err[-1500:]}")
                            if not 0 <= code <= 4:
                                failures.append(f"{where}: exit {code}")
                            if json_mode:
                                try:
                                    obj = json.loads(out)
                                    if not isinstance(obj, dict) or "next" not in obj or "status" not in obj:
                                        failures.append(f"{where}: JSON without next/status")
                                except ValueError:
                                    failures.append(f"{where}: invalid JSON: {out[:300]}")
                            else:
                                lines = out.rstrip("\n").split("\n")
                                if sum(1 for ln in lines if ln.startswith("next:")) != 1 or not lines[-1].startswith("next: "):
                                    failures.append(f"{where}: next lines wrong\n{out[-400:]}")
                            if "AAAAAAAAAAAA" in out + err:
                                failures.append(f"{where}: KEY LEAK")
            finally:
                api.stop()
                shutil.rmtree(tmp, True)
        self.assertEqual(failures, [], "\n\n".join(failures[:8]) + f"\n\n({len(failures)} failures)")


if __name__ == "__main__":
    unittest.main()
