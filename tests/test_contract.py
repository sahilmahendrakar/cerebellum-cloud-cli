"""Help, guide and version output: size limits, one next: line, and the version and distribution name."""

from __future__ import annotations

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import c2
from c2.help import COMMANDS
from tests import api_codes
from tests.base import ROOT, CliTest


def cli_codes() -> set:
    """Every error code c2's own source can print, read from the source: fail(...), NetError(...), DotenvError(...),
    error dicts and error lines, the HTTP-status stand-ins and safe_code() fallbacks."""
    found = set()
    patterns = [r'\bfail\(\s*"([a-z_]+)"', r'NetError\(\s*"([a-z_]+)"', r'DotenvError\(\s*"([a-z_]+)"', r'"code": "([a-z_]+)"',
                r'add\("error", "([a-z_]+)"', r'safe_code\([^()]*(?:\([^()]*\))?[^()]*, "([a-z_]+)"\)', r'fallback: str = "([a-z_]+)"']
    for folder, _, files in os.walk(os.path.join(ROOT, "src", "c2")):
        for name in files:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    text = f.read()
                for p in patterns:
                    found.update(re.findall(p, text))
                for block in re.findall(r"def _code_for\(.*?\n\n", text, re.S):
                    found.update(re.findall(r'"([a-z_]+)"', block))
    return found


class Contract(CliTest):
    def assertNextOnce(self, out: str) -> None:
        lines = out.rstrip("\n").split("\n")
        self.assertTrue(lines[-1].startswith("next: c2 "), out)
        self.assertEqual(sum(1 for ln in lines if ln.startswith("next:")), 1, out)

    def test_top_help(self) -> None:
        for args in (["--help"], ["-h"], []):
            with self.subTest(args=args):
                r = self.c2(*args)
                self.assertEqual(r.code, 0, r.out)
                self.assertLessEqual(len(r.lines), 40, r.out)
                self.assertLessEqual(max(len(ln) for ln in r.lines), 80, r.out)
                self.assertNextOnce(r.out)
                self.assertEqual(r.err, "")
                for name in COMMANDS:
                    self.assertIn(name, r.out)

    def test_every_command_help(self) -> None:
        for name in COMMANDS:
            for flag in ("--help", "-h"):
                with self.subTest(command=name, flag=flag):
                    r = self.c2(*name.split(), flag)
                    self.assertEqual(r.code, 0, r.out)
                    self.assertTrue(r.lines[0].startswith("usage: c2 "), r.out)
                    self.assertLessEqual(len(r.lines), 30, r.out)
                    self.assertLessEqual(max(len(ln) for ln in r.lines), 100, r.out)
                    self.assertIn("Example", r.out)
                    self.assertNextOnce(r.out)
        self.assertEqual(len(self.stub.requests), 0, "help never calls the API")

    def test_help_in_json(self) -> None:
        r = self.c2("deploy", "--help", "--json")
        self.assertEqual(r.code, 0)
        self.assertTrue(r.json["ok"])
        self.assertIn("usage: c2 deploy", r.json["help"])
        self.assertEqual(r.json["next"]["run"], "c2 guide deploy")

    def test_guide_topics(self) -> None:
        for topic in ([], ["deploy"], ["call"], ["errors"], ["auth"]):
            with self.subTest(topic=topic):
                r = self.c2("guide", *topic)
                self.assertEqual(r.code, 0, r.out)
                self.assertLessEqual(len(r.lines), 60, r.out)
                self.assertLessEqual(max(len(ln) for ln in r.lines), 100, r.out)
                self.assertNextOnce(r.out)
                # nothing in the guide may promise a wake or cold-start time
                self.assertNotRegex(r.out.lower(), r"(wakes?|cold[- ]start)\D{0,30}\d+\s*(s|sec|seconds|min|minutes)\b")
        self.assertEqual(len(self.stub.requests), 0)

    def test_guide_pages_lead_out_of_the_guide_and_say_when_to_stop(self) -> None:
        nexts = {t: self.c2("guide", *([t] if t else [])).next for t in ("", "deploy", "call", "errors", "auth")}
        self.assertEqual(nexts, {"": "c2 guide deploy", "deploy": "c2 guide call", "call": "c2 guide errors", "errors": "c2 guide auth",
                                 "auth": "c2 status"})
        self.assertIn("Stop following next: once the task you were given is done.", self.c2("guide").out)

    def test_guide_lists_every_documented_error_code(self) -> None:
        errors = self.c2("guide", "errors").out
        for code in ("insufficient_credits", "name_taken", "repo_not_found", "not_deployable", "needs_review", "capacity",
                     "rate_limit_exceeded", "invalid_api_key", "key_scope", "model_not_found"):
            self.assertIn(code, errors)

    def test_guide_lists_every_code_c2_or_the_api_can_print(self) -> None:
        listed = set(re.findall(r"[a-z][a-z0-9_]*<status>|[a-z][a-z0-9_]*", self.c2("guide", "errors").out))
        emitted = cli_codes()
        self.assertGreater(len(emitted), 25)  # the scan found the codes (it isn't vacuous)
        self.assertEqual(sorted(emitted - listed), [], "codes c2 can print that the guide doesn't list")
        self.assertEqual(sorted(set(api_codes.ALL) - listed), [], "API codes that the guide doesn't list")

    def test_guide_says_only_a_person_revokes_management_keys(self) -> None:
        text = self.c2("guide", "errors").out
        block = " ".join(text[text.index("  key_limit"):text.index("Deploying")].split())
        self.assertIn("management keys", block)
        self.assertIn("Only a person can revoke one, on the Keys page", block)

    def test_release_pins_the_backend_and_publishes_only_from_main(self) -> None:
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r'(?m)^requires = \["hatchling==\d+\.\d+\.\d+"\]')
        with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as f:
            wf = f.read()
        self.assertIn('git merge-base --is-ancestor "$RELEASE_SHA" refs/remotes/origin/main', wf)
        self.assertLess(wf.index("is-ancestor"), wf.index("uv build"))
        # The checkout drops its credentials, so no later step may fetch: in a private repository that fetch fails
        # (release run 1 did). The checkout fetches every branch and tag itself.
        build = wf[wf.index("  build:"):wf.index("  publish:")]
        self.assertIn("persist-credentials: false", build)
        self.assertIn("fetch-depth: 0", build)
        for line in build.splitlines():
            if not line.lstrip().startswith("#"):
                self.assertNotRegex(line, r"\bgit (fetch|pull|clone|ls-remote)\b")
        # what is built is the commit that was checked: the step checks it out before the tests and the build
        self.assertLess(build.index("is-ancestor"), build.index('git checkout -q --detach "$RELEASE_SHA"'))
        self.assertLess(build.index('git checkout -q --detach "$RELEASE_SHA"'), build.index("python -m unittest"))
        # a tag typed by hand reaches a shell only through the environment, after its name is checked
        self.assertNotRegex(wf.replace("TAG: ${{ inputs.tag || github.ref_name }}", "").replace("TAG: ${{ inputs.tag }}", ""), r"\$\{\{\s*(inputs|github\.ref|github\.head_ref|github\.event)")
        self.assertLess(build.index("Check the tag's name"), build.index("actions/checkout@"))
        # only the tag job may write to the repository, and only after the upload
        self.assertEqual(wf.count("contents: write"), 1)
        tag_job = wf[wf.index("\n  tag:"):]
        self.assertIn("contents: write", tag_job)
        self.assertIn("needs: [build, publish]", tag_job)
        self.assertIn("if: needs.build.outputs.new_tag == 'true'", tag_job)
        self.assertNotIn("id-token", tag_job)
        self.assertIn("environment:\n      name: pypi", wf)
        self.assertIn(f"url: https://pypi.org/project/{c2.__dist__}/", wf)
        self.assertEqual(wf.count("uv build"), 1, "one distribution, built once")
        self.assertNotIn("packages/", wf)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            self.assertIn("environment in the repository's settings to require a reviewer", f.read())

    def test_version(self) -> None:
        r = self.c2("--version")
        self.assertEqual(r.code, 0)
        self.assertEqual(r.lines[0], f"c2 {c2.__version__} ({c2.__dist__})")
        self.assertNextOnce(r.out)
        j = self.c2("--version", "--json").json
        self.assertEqual((j["version"], j["distribution"]), (c2.__version__, c2.__dist__))

    def test_unknown_command(self) -> None:
        r = self.c2("deplyo", "acme/x")
        self.assertEqual(r.code, 2)
        self.assertEqual(r.field("error"), "usage")
        self.assertEqual(r.next, "c2 --help")
        self.assertContract(r)


if __name__ == "__main__":
    unittest.main()
