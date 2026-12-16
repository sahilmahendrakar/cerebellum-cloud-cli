"""Dotenv editing (in process) and c2 env --write against git repositories (subprocess, real git)."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from c2 import dotenv
from tests.base import CliTest

KEY = "CEREBELLUM_API_KEY"


class Render(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="c2-dotenv-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, ".env")

    def put(self, data: bytes) -> dotenv.Dotenv:
        with open(self.path, "wb") as f:
            f.write(data)
        return dotenv.load(self.path)

    def roundtrip(self, data: bytes, values: dict) -> bytes:
        f = self.put(data)
        dotenv.write(f, values, tighten=False)
        with open(self.path, "rb") as fh:
            return fh.read()

    def test_other_lines_stay_byte_for_byte(self) -> None:
        before = b"# app settings\nDB_URL='postgres://x'  # local\n\nFEATURE=\"on\"\n"
        after = self.roundtrip(before, {"CEREBELLUM_MODEL": "rx"})
        self.assertEqual(after, before + b"CEREBELLUM_MODEL=rx\n")

    def test_replaces_every_copy_and_keeps_export(self) -> None:
        before = b"CEREBELLUM_MODEL=old\nexport CEREBELLUM_MODEL=\"older\"\n  CEREBELLUM_MODEL = x\nOTHER=1\n"
        after = self.roundtrip(before, {"CEREBELLUM_MODEL": "new"})
        self.assertEqual(after, b"CEREBELLUM_MODEL=new\nexport CEREBELLUM_MODEL=new\n  CEREBELLUM_MODEL=new\nOTHER=1\n")

    def test_crlf_is_kept(self) -> None:
        after = self.roundtrip(b"A=1\r\nB=2\r\n", {"B": "3", "C": "4"})
        self.assertEqual(after, b"A=1\r\nB=3\r\nC=4\r\n")

    def test_no_trailing_newline(self) -> None:
        self.assertEqual(self.roundtrip(b"A=1", {"C": "4"}), b"A=1\nC=4\n")

    def test_commented_out_line_is_left_alone(self) -> None:
        self.assertEqual(self.roundtrip(b"# CEREBELLUM_MODEL=x\n", {"CEREBELLUM_MODEL": "y"}), b"# CEREBELLUM_MODEL=x\nCEREBELLUM_MODEL=y\n")

    def test_get_reads_quotes_comments_and_the_last_copy(self) -> None:
        f = self.put(b"K=\"one\"\nexport K='two'\nJ=three # note\nE=\n")
        self.assertEqual(f.get("K"), "two")
        self.assertEqual(f.get("J"), "three")
        self.assertIsNone(f.get("E"))
        self.assertIsNone(f.get("missing"))

    def test_a_value_that_is_only_a_comment_is_empty(self) -> None:
        f = self.put(b"A= # paste your key here\nB=   #todo\nC=#todo\nQ=\"# kept\"\nK=one\nK= # a later copy, empty\n")
        for name in ("A", "B", "C"):
            with self.subTest(name=name):
                self.assertIsNone(f.get(name))
        self.assertEqual(f.get("Q"), "# kept")
        self.assertEqual(f.get("K"), "one")

    def test_unsafe_values_are_refused(self) -> None:
        f = self.put(b"")
        for v in ("a\nB=2", "a b", "$(id)", "x#y", "a\"b", ""):
            with self.subTest(v=v), self.assertRaises(dotenv.DotenvError):
                f.render({"K": v})

    def test_new_file_is_0600(self) -> None:
        if sys.platform == "win32":
            self.skipTest("POSIX modes")
        dotenv.write(dotenv.load(self.path), {KEY: "cb_sk_" + "a" * 20}, tighten=True)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_loose_file_is_tightened_only_when_a_key_is_written(self) -> None:
        if sys.platform == "win32":
            self.skipTest("POSIX modes")
        self.put(b"A=1\n")
        os.chmod(self.path, 0o644)
        self.assertFalse(dotenv.write(dotenv.load(self.path), {"B": "2"}, tighten=False))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o644)
        self.assertTrue(dotenv.write(dotenv.load(self.path), {KEY: "x" * 20}, tighten=True))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_symlink_and_binary_are_refused(self) -> None:
        with open(self.path, "wb") as f:
            f.write(b"\xff\xfe")
        with self.assertRaises(dotenv.DotenvError):
            dotenv.load(self.path)
        if hasattr(os, "symlink") and sys.platform != "win32":
            link = os.path.join(self.dir, "link.env")
            os.symlink(self.path, link)
            with self.assertRaises(dotenv.DotenvError):
                dotenv.load(link)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class EnvWithGit(CliTest):
    def setUp(self) -> None:
        super().setUp()
        self.key = self.signed_in()
        self.stub.add_model("receipts-9b", "acme/receipts-9b")

    def git(self, *args: str) -> None:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.home, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", *args], cwd=self.work, env=env, check=True, capture_output=True)

    def test_outside_a_repo(self) -> None:
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("gitignore"), "not in a git repository")
        self.assertContract(r)

    def test_a_key_line_that_is_only_a_comment_gets_a_key(self) -> None:
        for cmd in (["env", "receipts-9b", "--write", ".env"], ["keys", "create", "app", "--write", ".env"]):
            with self.subTest(cmd=cmd):
                path = os.path.join(self.work, ".env")
                with open(path, "w", encoding="utf-8") as f:
                    f.write("# from .env.example\nCEREBELLUM_API_KEY= # paste your key here\n")
                made = len(self.stub.seen("POST", "/v1/keys"))
                r = self.c2(*cmd)
                self.assertEqual(r.code, 0, r.out)
                self.assertContract(r)
                self.assertTrue((r.field("key") or "").startswith("created"), r.out)
                self.assertEqual(len(self.stub.seen("POST", "/v1/keys")), made + 1)
                with open(path, encoding="utf-8") as f:
                    lines = f.read().splitlines()
                self.assertEqual(lines[0], "# from .env.example")
                key = [ln for ln in lines if ln.startswith(KEY + "=")]
                self.assertEqual(len(key), 1, lines)
                self.assertIn(key[0][len(KEY) + 1:], self.stub.keys)

    def test_ignored_file(self) -> None:
        self.git("init", "-q")
        with open(os.path.join(self.work, ".gitignore"), "w") as f:
            f.write(".env\n")
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("gitignore"), ".env is ignored")


    def test_tracked_file_is_refused_and_nothing_is_made(self) -> None:
        self.git("init", "-q")
        with open(os.path.join(self.work, ".env"), "w") as f:
            f.write("A=1\n")
        self.git("add", ".env")
        self.git("commit", "-q", "-m", "x")
        keys_before = len(self.stub.keys)
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 1, r.out)
        self.assertEqual(r.field("error"), "file_tracked")
        self.assertEqual(r.next, "c2 env receipts-9b --write .env.local")
        self.assertEqual(len(self.stub.keys), keys_before)
        with open(os.path.join(self.work, ".env")) as f:
            self.assertEqual(f.read(), "A=1\n")
        self.assertContract(r)

    def assertRefusedWhenGitCantAnswer(self, env: Optional[dict] = None) -> None:
        keys_before = len(self.stub.keys)
        for cmd in (["env", "receipts-9b", "--write", ".env"], ["keys", "create", "app", "--write", ".env"]):
            with self.subTest(cmd=cmd):
                r = self.c2(*cmd, env=env)
                self.assertEqual(r.code, 1, r.out + r.err)
                self.assertContract(r)
                self.assertEqual(r.field("error"), "file_error")
                self.assertIn("No key was made.", r.field("message") or "")
                self.assertEqual(len(self.stub.keys), keys_before)
                self.assertEqual(self.stub.seen("POST", "/v1/keys"), [])
                with open(os.path.join(self.work, ".env")) as f:
                    self.assertEqual(f.read(), "A=1\n")

    def tracked_env(self) -> None:
        self.git("init", "-q")
        with open(os.path.join(self.work, ".env"), "w") as f:
            f.write("A=1\n")
        self.git("add", ".env")
        self.git("commit", "-q", "-m", "x")

    def test_a_repo_git_cant_read_is_refused(self) -> None:
        # git answers "not a git repository" for a broken .git; that must not count as "outside a repository"
        os.makedirs(os.path.join(self.work, ".git"))
        with open(os.path.join(self.work, ".env"), "w") as f:
            f.write("A=1\n")
        self.assertRefusedWhenGitCantAnswer()

    def test_a_corrupt_index_is_refused(self) -> None:
        self.tracked_env()
        with open(os.path.join(self.work, ".git", "index"), "wb") as f:
            f.write(b"DIRC garbage")
        self.assertRefusedWhenGitCantAnswer()

    def test_a_repo_without_git_installed_is_refused(self) -> None:
        self.tracked_env()
        empty = os.path.join(self.tmp, "nogit")
        os.makedirs(empty)
        env = self.env(C2_API_KEY=self.key)
        env["PATH"] = empty  # python is run by its full path; git can't be found
        self.assertRefusedWhenGitCantAnswer(env=env)

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "needs root to give the repository to another user")
    def test_a_repo_with_dubious_ownership_is_refused(self) -> None:
        self.tracked_env()
        import pwd
        nobody = pwd.getpwnam("nobody").pw_uid
        for root, dirs, files in os.walk(self.work):
            for n in [*dirs, *files]:
                os.lchown(os.path.join(root, n), nobody, -1)
        os.lchown(self.work, nobody, -1)
        self.assertRefusedWhenGitCantAnswer()

    @unittest.skipIf(sys.platform == "win32", "a shell script as the hook")
    def test_a_hostile_repository_config_runs_nothing(self) -> None:
        # git runs core.fsmonitor's command for ls-files; a repository c2 writes into must not get to run code
        self.git("init", "-q")
        marker = os.path.join(self.tmp, "PWNED")
        hook = os.path.join(self.tmp, "hook.sh")
        with open(hook, "w") as f:
            f.write(f"#!/bin/sh\necho ran >> {marker}\nexit 1\n")
        os.chmod(hook, 0o755)
        for k, v in (("core.fsmonitor", hook), ("core.pager", hook), ("core.hooksPath", self.tmp), ("alias.ls-files", f"!{hook}"),
                     ("core.untrackedCache", "true")):
            self.git("config", k, v)
        decoy = os.path.join(self.tmp, "decoy")
        os.makedirs(decoy)
        r = self.c2("env", "receipts-9b", "--write", ".env", env=self.env(C2_API_KEY=self.key, GIT_DIR=decoy, GIT_PAGER=hook))
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertEqual(r.field("gitignore"), "added /.env to .gitignore")
        self.assertFalse(os.path.exists(marker), "git ran a command from the repository's config")

    def test_a_missing_folder_is_found_before_a_key_is_made(self) -> None:
        for cmd in (["env", "receipts-9b", "--write", "nodir/.env"], ["keys", "create", "app", "--write", "nodir/.env"]):
            with self.subTest(cmd=cmd):
                r = self.c2(*cmd)
                self.assertEqual(r.code, 1, r.out)
                self.assertContract(r)
                self.assertEqual(r.field("error"), "file_error")
                self.assertIn("No key was made.", r.field("message") or "")
                self.assertEqual(self.stub.seen("POST", "/v1/keys"), [])
                self.assertEqual(r.next, "c2 " + " ".join(cmd))

    def test_parallel_runs_make_one_key(self) -> None:
        self.stub.fault("/v1/keys", method="POST", sleep=1.0, times=6)
        ps = [subprocess.Popen([sys.executable, "-m", "c2", "env", "receipts-9b", "--write", ".env"], cwd=self.work, env=self.env(),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
        outs = [p.communicate(timeout=120) for p in ps]
        self.assertEqual([p.returncode for p in ps], [0, 0, 0, 0], outs)
        self.assertEqual(len(self.stub.seen("POST", "/v1/keys")), 1, outs)
        keys = [ln for o, _ in outs for ln in o.splitlines() if ln.startswith("key: ")]
        self.assertEqual(sorted(keys)[-1], 'key: kept the existing key (--new-key makes a new one)')
        self.assertEqual(sum(1 for k in keys if k.startswith('key: created')), 1)
        with open(os.path.join(self.work, ".env")) as f:
            self.assertEqual(f.read().count("CEREBELLUM_API_KEY="), 1)
        self.assertFalse([n for n in os.listdir(self.work) if n.endswith(".c2-lock")])

    @unittest.skipIf(sys.platform == "win32", "symlinks")
    def test_a_key_that_cant_be_written_is_revoked_in_the_same_run(self) -> None:
        target = os.path.join(self.work, ".env")
        with open(target, "w") as f:
            f.write("A=1\n")
        elsewhere = os.path.join(self.tmp, "elsewhere.env")
        open(elsewhere, "w").close()

        def swap() -> None:  # the file turns into a symlink after the key exists
            os.remove(target)
            os.symlink(elsewhere, target)

        self.stub.on_key_created = swap
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 1, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "file_error")
        self.assertIn("The key was revoked, so nothing is left behind.", r.field("message") or "")
        self.assertEqual(r.next, "c2 env receipts-9b --write .env")
        made = [k for k in self.stub.keys.values() if k["kind"] == "inference"]
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0]["revoked"])
        self.assertEqual(os.path.getsize(elsewhere), 0)

    def test_a_hostile_base_url_is_not_written(self) -> None:
        self.stub.base_url = "https://api.example.com/v1\nEVIL=1"
        keys_before = len(self.stub.keys)
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 1, r.out)
        self.assertEqual(r.field("error"), "bad_response")
        self.assertFalse(os.path.exists(os.path.join(self.work, ".env")))
        self.assertEqual(len(self.stub.keys), keys_before)

    def test_an_http_base_url_to_a_remote_host_is_not_written(self) -> None:
        self.stub.base_url = "http://api.example.com/v1"
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.field("error"), "bad_response")

    def test_symlinked_target_is_refused(self) -> None:
        if sys.platform == "win32":
            self.skipTest("symlinks")
        real = os.path.join(self.tmp, "elsewhere.env")
        open(real, "w").close()
        os.symlink(real, os.path.join(self.work, ".env"))
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 1, r.out)
        self.assertEqual(r.field("error"), "unsafe_file")
        self.assertEqual(os.path.getsize(real), 0)


if __name__ == "__main__":
    unittest.main()
