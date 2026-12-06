"""A key never lands in a file git would commit: c2 adds the file to .gitignore, or makes no key (file_not_ignored).

Unit tests for the .gitignore editing in c2.dotenv (in process), then c2 env --write and c2 keys create --write
against real git repositories (subprocess), with the stub API counting the keys it was asked to make.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from typing import Dict, Iterator, List, Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from c2 import dotenv
from tests.base import CliTest, Run

HAS_GIT = shutil.which("git") is not None
POSIX = sys.platform != "win32"


def git_env(home: str) -> Dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "HOME": home, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
            "GIT_ALLOW_PROTOCOL": "file"}


class Pattern(unittest.TestCase):
    def test_anchored_and_escaped(self) -> None:
        cases = {
            ".env": "/.env",
            "services/api/.env.local": "/services/api/.env.local",
            "my app/.env prod": "/my\\ app/.env\\ prod",
            "#.env": "/\\#.env",
            "!.env": "/\\!.env",
            "*.env": "/\\*.env",
            "a?[b].env": "/a\\?\\[b\\].env",
            "back\\slash": "/back\\\\slash",
            ".env ": "/.env\\ ",
            "é/.env": "/é/.env",
        }
        for rel, line in cases.items():
            with self.subTest(rel=rel):
                self.assertEqual(dotenv.gitignore_pattern(rel), line)

    def test_what_a_line_cant_carry_is_refused(self) -> None:
        for rel in ("", "a\nb", "a\rb", ".env\n", "a\tb", "a\x00b", "a\x7fb", "a\udcffb", "../.env", "a/./.env", "/abs", "dir/",
                    "a//b"):
            with self.subTest(rel=rel):
                self.assertIsNone(dotenv.gitignore_pattern(rel))


class EditGitignore(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="c2-gi-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.gi = os.path.join(self.dir, ".gitignore")

    def put(self, data: bytes, mode: Optional[int] = None) -> None:
        with open(self.gi, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(self.gi, mode)

    def read(self) -> bytes:
        with open(self.gi, "rb") as f:
            return f.read()

    def test_missing_file_is_created(self) -> None:
        before, written = dotenv.add_gitignore_line(self.gi, "/.env")
        self.assertIsNone(before)
        self.assertEqual(written, b"/.env\n")
        self.assertEqual(self.read(), b"/.env\n")
        if POSIX:
            mask = os.umask(0)
            os.umask(mask)
            self.assertEqual(stat.S_IMODE(os.stat(self.gi).st_mode), 0o666 & ~mask)

    def test_content_is_kept_byte_for_byte(self) -> None:
        for data, after in ((b"node_modules/\n", b"node_modules/\n/.env\n"),
                            (b"node_modules/", b"node_modules/\n/.env\n"),
                            (b"a\r\nb\r\n", b"a\r\nb\r\n/.env\r\n"),
                            (b"a\r\nb", b"a\r\nb\r\n/.env\r\n"),
                            (b"", b"/.env\n"),
                            (b"# \xc3\xa9t\xc3\xa9\n\n", b"# \xc3\xa9t\xc3\xa9\n\n/.env\n")):
            with self.subTest(data=data):
                self.put(data)
                before, written = dotenv.add_gitignore_line(self.gi, "/.env")
                self.assertEqual(before, data)
                self.assertEqual(self.read(), after)
                self.assertEqual(written, after)

    def test_a_line_already_there_is_not_added_again(self) -> None:
        for data in (b"/.env\n", b"x\r\n/.env\r\n", b"/.env"):
            with self.subTest(data=data):
                self.put(data)
                self.assertEqual(dotenv.add_gitignore_line(self.gi, "/.env"), (data, None))
                self.assertEqual(self.read(), data)

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_mode_is_kept(self) -> None:
        self.put(b"a\n", 0o640)
        dotenv.add_gitignore_line(self.gi, "/.env")
        self.assertEqual(stat.S_IMODE(os.stat(self.gi).st_mode), 0o640)

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_read_only_file_is_refused(self) -> None:
        self.put(b"a\n", 0o444)
        with self.assertRaises(dotenv.NotIgnored):
            dotenv.add_gitignore_line(self.gi, "/.env")
        self.assertEqual(self.read(), b"a\n")

    @unittest.skipUnless(POSIX and hasattr(os, "symlink"), "symlinks")
    def test_symlink_is_refused_and_its_target_untouched(self) -> None:
        real = os.path.join(self.dir, "real")
        with open(real, "wb") as f:
            f.write(b"a\n")
        os.symlink(real, self.gi)
        with self.assertRaises(dotenv.NotIgnored) as cm:
            dotenv.add_gitignore_line(self.gi, "/.env")
        self.assertIn("symlink", cm.exception.why)
        with open(real, "rb") as f:
            self.assertEqual(f.read(), b"a\n")
        self.assertTrue(os.path.islink(self.gi))

    def test_directory_is_refused(self) -> None:
        os.makedirs(self.gi)
        with self.assertRaises(dotenv.NotIgnored):
            dotenv.add_gitignore_line(self.gi, "/.env")
        self.assertEqual(os.listdir(self.gi), [])

    def test_no_temp_file_is_left_behind(self) -> None:
        self.put(b"a\n")
        dotenv.add_gitignore_line(self.gi, "/.env")
        self.assertEqual(sorted(os.listdir(self.dir)), [".gitignore"])

    def test_undo_puts_back_the_bytes_from_before(self) -> None:
        self.put(b"a\r\nb")
        before, written = dotenv.add_gitignore_line(self.gi, "/.env")
        assert written is not None
        self.assertTrue(dotenv.undo_gitignore_line(self.gi, before, written))
        self.assertEqual(self.read(), b"a\r\nb")

    def test_undo_removes_a_file_c2_created(self) -> None:
        before, written = dotenv.add_gitignore_line(self.gi, "/.env")
        assert written is not None
        self.assertTrue(dotenv.undo_gitignore_line(self.gi, before, written))
        self.assertFalse(os.path.lexists(self.gi))

    def test_undo_leaves_a_file_someone_else_changed(self) -> None:
        self.put(b"a\n")
        before, written = dotenv.add_gitignore_line(self.gi, "/.env")
        assert written is not None
        with open(self.gi, "ab") as f:
            f.write(b"theirs\n")
        self.assertFalse(dotenv.undo_gitignore_line(self.gi, before, written))
        self.assertEqual(self.read(), b"a\n/.env\ntheirs\n")


@unittest.skipUnless(HAS_GIT, "git is not installed")
class EnsureIgnored(unittest.TestCase):
    """dotenv.ensure_ignored in process, for the branches a subprocess can't reach."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="c2-ensure-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        subprocess.run(["git", "init", "-q"], cwd=self.dir, env=git_env(self.dir), check=True)
        self.target = os.path.join(self.dir, ".env")
        self.gi = os.path.join(self.dir, ".gitignore")

    def test_adds_then_returns_ignored(self) -> None:
        ig = dotenv.ensure_ignored(self.target, 1)
        self.assertTrue(ig.added and ig.state.ignored)
        self.assertEqual((ig.line, ig.gitignore), ("/.env", self.gi))
        again = dotenv.ensure_ignored(self.target, 1)
        self.assertFalse(again.added)
        self.assertTrue(again.state.ignored)

    def link(self, target: str) -> str:
        link = os.path.join(tempfile.mkdtemp(prefix="c2-link-"), "repo")
        self.addCleanup(shutil.rmtree, os.path.dirname(link), True)
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError) as e:  # Windows without the symlink privilege
            self.skipTest(f"no symlinks here ({e})")
        return link

    def test_the_root_keeps_the_callers_spelling(self) -> None:
        # git names the root with symlinks resolved (on macOS /private/var for /var) and, on Windows, with forward
        # slashes and long names for 8.3 ones. c2 keeps the path the caller gave, so .gitignore isn't shown as a
        # path that climbs out of the folder and back in.
        os.makedirs(os.path.join(self.dir, "app"))
        link = self.link(self.dir)
        ig = dotenv.ensure_ignored(os.path.join(link, "app", ".env"), 1)
        self.assertEqual((ig.line, ig.gitignore), ("/app/.env", os.path.join(link, ".gitignore")))
        self.assertEqual(dotenv.git_root(os.path.join(link, "app", ".env")), (link, "app/.env"))

    def test_a_link_into_the_repository_gets_gits_root(self) -> None:
        # the folder above a link into a subfolder isn't the repository: git's own root is the answer
        os.makedirs(os.path.join(self.dir, "app"))
        link = self.link(os.path.join(self.dir, "app"))
        top, rel = dotenv.git_root(os.path.join(link, ".env"))
        self.assertEqual(rel, "app/.env")
        self.assertTrue(os.path.samefile(top, self.dir))
        self.assertNotEqual(os.path.normcase(top), os.path.normcase(os.path.dirname(link)))

    def test_git_failing_after_the_line_was_added_takes_it_out(self) -> None:
        real = dotenv.git_state
        calls = []

        def flaky(path: str) -> dotenv.GitState:
            calls.append(path)
            if len(calls) < 3:
                return real(path)
            return dotenv.GitState(repo=True, ignored=False, tracked=False, error="git couldn't say (boom)")

        with unittest.mock.patch.object(dotenv, "git_state", flaky), self.assertRaises(dotenv.NotIgnored) as cm:
            dotenv.ensure_ignored(self.target, 1)
        self.assertEqual(cm.exception.why, "git couldn't say (boom)")
        self.assertTrue(cm.exception.removed)
        self.assertFalse(cm.exception.overruled)
        self.assertEqual(cm.exception.line, "/.env")
        self.assertFalse(os.path.lexists(self.gi))

    def test_git_unable_to_name_the_root_is_refused(self) -> None:
        def broken(path: str) -> None:
            raise dotenv.NotIgnored("git couldn't name the repository's root (boom)", None, None)

        with unittest.mock.patch.object(dotenv, "git_root", broken), self.assertRaises(dotenv.NotIgnored) as cm:
            dotenv.ensure_ignored(self.target, 1)
        self.assertIsNone(cm.exception.line)
        self.assertFalse(cm.exception.bad_name)
        self.assertFalse(os.path.lexists(self.gi))

    def test_a_busy_gitignore_lock_raises_busy_and_adds_nothing(self) -> None:
        from c2 import lock

        with open(dotenv.lock_path(self.gi), "w") as f:
            f.write("1\n")
        with self.assertRaises(lock.Busy):
            dotenv.ensure_ignored(self.target, 0.2)
        self.assertFalse(os.path.lexists(self.gi))

    def test_a_lock_that_cant_be_made_is_refused(self) -> None:
        @contextlib.contextmanager
        def no_lock(path: str, wait_s: float = 0) -> Iterator[None]:
            raise PermissionError(13, "Permission denied")
            yield

        with unittest.mock.patch.object(dotenv.lock, "held", no_lock), self.assertRaises(dotenv.NotIgnored) as cm:
            dotenv.ensure_ignored(self.target, 1)
        self.assertIn("couldn't lock", cm.exception.why)
        self.assertEqual(cm.exception.line, "/.env")
        self.assertFalse(os.path.lexists(self.gi))


@unittest.skipUnless(HAS_GIT, "git is not installed")
class WriteInARepo(CliTest):
    """c2 env --write and c2 keys create --write inside git repositories."""

    ENV = ["env", "receipts-9b", "--write", ".env"]
    KEYS = ["keys", "create", "app", "--write", ".env"]

    def setUp(self) -> None:
        super().setUp()
        self.key = self.signed_in()
        self.stub.add_model("receipts-9b", "acme/receipts-9b")

    def git(self, *args: str, cwd: Optional[str] = None) -> str:
        p = subprocess.run(["git", *args], cwd=cwd or self.work, env=git_env(self.home), check=True, capture_output=True)
        return p.stdout.decode()

    def ignored(self, rel: str, cwd: Optional[str] = None) -> bool:
        p = subprocess.run(["git", "check-ignore", "-q", "--", rel], cwd=cwd or self.work, env=git_env(self.home))
        self.assertIn(p.returncode, (0, 1))
        return p.returncode == 0

    def path(self, *parts: str) -> str:
        return os.path.join(self.work, *parts)

    def read(self, *parts: str) -> bytes:
        with open(self.path(*parts), "rb") as f:
            return f.read()

    def put(self, data: bytes, *parts: str) -> None:
        os.makedirs(os.path.dirname(self.path(*parts)), exist_ok=True)
        with open(self.path(*parts), "wb") as f:
            f.write(data)

    def posts(self) -> int:
        return len(self.stub.seen("POST", "/v1/keys"))

    def assertRefused(self, r: Run, next_: Optional[str] = None) -> None:
        self.assertEqual(r.code, 1, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "file_not_ignored", r.out)
        self.assertIn("No key was made.", r.field("message") or "")
        self.assertEqual(self.posts(), 0, "a key was made")
        if next_:
            self.assertEqual(r.next, next_)

    # -------------------------------------------------------------------------------------------- adding the line

    def test_a_missing_gitignore_is_created_and_the_key_written(self) -> None:
        self.git("init", "-q")
        r = self.c2(*self.ENV)
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("gitignore"), "added /.env to .gitignore")
        self.assertEqual(self.read(".gitignore"), b"/.env\n")
        self.assertTrue(self.ignored(".env"))
        self.assertIn(b"CEREBELLUM_API_KEY=", self.read(".env"))
        self.assertEqual(self.posts(), 1)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "?? .gitignore\n")
        self.assertFalse([n for n in os.listdir(self.work) if n.endswith(".c2-lock")])

    def test_the_second_run_adds_nothing(self) -> None:
        self.git("init", "-q")
        self.assertEqual(self.c2(*self.ENV).code, 0)
        r = self.c2(*self.ENV)
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("gitignore"), ".env is ignored")
        self.assertEqual(self.read(".gitignore"), b"/.env\n")
        r = self.c2(*self.KEYS)
        self.assertEqual(r.field("gitignore"), ".env is ignored")
        self.assertEqual(self.read(".gitignore"), b"/.env\n")

    def test_an_already_ignored_file_is_left_alone(self) -> None:
        self.git("init", "-q")
        self.put(b".env*\n", ".gitignore")
        r = self.c2(*self.ENV)
        self.assertEqual(r.field("gitignore"), ".env is ignored")
        self.assertEqual(self.read(".gitignore"), b".env*\n")

    def test_json(self) -> None:
        self.git("init", "-q")
        r = self.c2(*self.ENV, "--json")
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["gitignore"], {"repo": True, "ignored": True, "added": True})
        r = self.c2(*self.ENV, "--json")
        self.assertEqual(r.json["gitignore"], {"repo": True, "ignored": True, "added": False})
        os.remove(self.path(".env"))
        os.remove(self.path(".gitignore"))
        r = self.c2(*self.KEYS, "--json")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.json["gitignore"], {"repo": True, "ignored": True, "added": True})

    def test_outside_a_repo_nothing_changes(self) -> None:
        r = self.c2(*self.ENV, "--json")
        self.assertEqual(r.json["gitignore"], {"repo": False, "ignored": False, "added": False})
        self.assertFalse(os.path.exists(self.path(".gitignore")))

    def test_existing_content_is_kept_byte_for_byte(self) -> None:
        for data, after in ((b"node_modules/", b"node_modules/\n/.env\n"), (b"dist\r\n# build\r\n", b"dist\r\n# build\r\n/.env\r\n")):
            with self.subTest(data=data):
                shutil.rmtree(self.work)
                os.makedirs(self.work)
                self.git("init", "-q")
                self.put(data, ".gitignore")
                if POSIX:
                    os.chmod(self.path(".gitignore"), 0o664)
                r = self.c2(*self.ENV)
                self.assertEqual(r.code, 0, r.out)
                self.assertEqual(self.read(".gitignore"), after)
                self.assertTrue(self.ignored(".env"))
                if POSIX:
                    self.assertEqual(stat.S_IMODE(os.stat(self.path(".gitignore")).st_mode), 0o664)

    def test_a_nested_target_gets_one_line_in_the_root_gitignore(self) -> None:
        self.git("init", "-q")
        os.makedirs(self.path("services", "api"))
        self.put(b"*.log\n", "services", ".gitignore")
        r = self.c2("env", "receipts-9b", "--write", "services/api/.env.local")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("gitignore"), "added /services/api/.env.local to .gitignore")
        self.assertEqual(self.read(".gitignore"), b"/services/api/.env.local\n")
        self.assertEqual(self.read("services", ".gitignore"), b"*.log\n")
        # run from inside the folder: the same file, the root's .gitignore named from here
        os.remove(self.path(".gitignore"))
        r = self.c2("keys", "create", "app", "--write", ".env.local", cwd=self.path("services", "api"))
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("gitignore"), f"added /services/api/.env.local to {os.path.join('..', '..', '.gitignore')}")
        self.assertEqual(self.read(".gitignore"), b"/services/api/.env.local\n")
        self.assertTrue(self.ignored("services/api/.env.local"))
        self.assertFalse(self.ignored("services/.env.local"))

    def test_special_characters_in_the_name_match_only_that_file(self) -> None:
        self.git("init", "-q")
        names = ["my app.env", ".env ", "#.env", "!.env", "[b].env"]
        if POSIX:  # Windows forbids a backslash, * and ? in file names
            names += ["back\\slash.env", "*.env", "a?[b].env"]
        for name in names:
            with self.subTest(name=name):
                r = self.c2("keys", "create", "app", "--write", name)
                self.assertEqual(r.code, 0, r.out + r.err)
                self.assertTrue((r.field("gitignore") or "").startswith("added /"), r.out)
                self.assertTrue(self.ignored(name), name)
        for other in ("x.env", "my app.envx", "#.envx", "ab.env", "b.env", ".env"):
            self.assertFalse(self.ignored(other), other)

    @unittest.skipUnless(POSIX, "a newline in a file name")
    def test_a_name_gitignore_cant_carry_is_refused(self) -> None:
        self.git("init", "-q")
        for cmd, other in ((["env", "receipts-9b", "--write", "bad\nname.env"], "c2 env receipts-9b --write .env.local"),
                           (["keys", "create", "app", "--write", "bad\tname.env"], "c2 keys create app --write .env.local")):
            with self.subTest(cmd=cmd):
                r = self.c2(*cmd)
                self.assertRefused(r, other)
                self.assertIn("can't carry safely", r.field("message") or "")
                self.assertFalse(os.path.exists(self.path(".gitignore")))
                self.assertFalse(os.path.exists(self.path(cmd[-1])))

    def test_an_existing_key_in_a_file_git_doesnt_ignore_gets_the_line_too(self) -> None:
        self.git("init", "-q")
        self.put(b"CEREBELLUM_API_KEY=cb_sk_" + b"a" * 30 + b"\n", ".env")
        r = self.c2(*self.KEYS)
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("gitignore"), "added /.env to .gitignore")
        self.assertEqual(self.posts(), 0)
        os.remove(self.path(".gitignore"))
        r = self.c2(*self.ENV)
        self.assertEqual(r.field("key"), "kept the existing key (--new-key makes a new one)")
        self.assertEqual(r.field("gitignore"), "added /.env to .gitignore")
        self.assertEqual(self.posts(), 0)

    def test_a_worktree_gets_the_line_in_its_own_root(self) -> None:
        main = self.path("main")
        os.makedirs(main)
        self.git("init", "-q", cwd=main)
        self.git("commit", "-q", "--allow-empty", "-m", "x", cwd=main)
        self.git("worktree", "add", "-q", self.path("wt"), cwd=main)
        r = self.c2(*self.ENV, cwd=self.path("wt"))
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertEqual(r.field("gitignore"), "added /.env to .gitignore")
        self.assertEqual(self.read("wt", ".gitignore"), b"/.env\n")
        self.assertFalse(os.path.exists(os.path.join(main, ".gitignore")))
        self.assertTrue(self.ignored(".env", cwd=self.path("wt")))

    def test_a_submodule_gets_the_line_in_its_own_root(self) -> None:
        lib = self.path("libsrc")
        os.makedirs(lib)
        self.git("init", "-q", cwd=lib)
        self.git("commit", "-q", "--allow-empty", "-m", "x", cwd=lib)
        app = self.path("app")
        os.makedirs(app)
        self.git("init", "-q", cwd=app)
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", lib, "lib", cwd=app)
        r = self.c2("env", "receipts-9b", "--write", "lib/.env", cwd=app)
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertEqual(r.field("gitignore"), f"added /.env to {os.path.join('lib', '.gitignore')}")
        self.assertEqual(self.read("app", "lib", ".gitignore"), b"/.env\n")
        self.assertTrue(self.ignored(".env", cwd=os.path.join(app, "lib")))
        self.assertFalse(os.path.exists(os.path.join(app, ".gitignore")))

    # -------------------------------------------------------------------------------------------- failing closed

    def test_a_negation_rule_in_a_nested_gitignore_is_refused_and_the_line_taken_out(self) -> None:
        self.git("init", "-q")
        self.put(b"node_modules/\r\nbuild", ".gitignore")
        self.put(b"!.env\n", "app", ".gitignore")
        for cmd in (["env", "receipts-9b", "--write", "app/.env"], ["keys", "create", "app", "--write", "app/.env"]):
            with self.subTest(cmd=cmd):
                r = self.c2(*cmd)
                self.assertRefused(r, "c2 " + " ".join(cmd))
                self.assertIn("c2 took its line out again", r.field("message") or "")
                self.assertIn("app/.gitignore:1:!.env", r.field("message") or "")
                self.assertEqual(r.field("hint"), "Add the line /app/.env to .gitignore and remove the rule that un-ignores the file "
                                 "(git check-ignore -v -n app/.env names it), then run the same command again.")
                self.assertEqual(self.read(".gitignore"), b"node_modules/\r\nbuild")
                self.assertFalse(os.path.exists(self.path("app", ".env")))
        r = self.c2("env", "receipts-9b", "--write", "app/.env", "--json")
        self.assertEqual(r.json["error"]["code"], "file_not_ignored")
        self.assertEqual(r.json["error"]["gitignore_line"], "/app/.env")
        self.assertEqual(self.posts(), 0)

    def test_a_gitignore_c2_created_is_removed_again(self) -> None:
        self.git("init", "-q")
        self.put(b"!.env\n", "app", ".gitignore")
        self.assertRefused(self.c2("env", "receipts-9b", "--write", "app/.env"))
        self.assertFalse(os.path.lexists(self.path(".gitignore")))

    def test_a_line_already_there_that_doesnt_help_is_left_and_refused(self) -> None:
        self.git("init", "-q")
        self.put(b"/app/.env\n", ".gitignore")
        self.put(b"!.env\n", "app", ".gitignore")
        r = self.c2("env", "receipts-9b", "--write", "app/.env")
        self.assertRefused(r)
        self.assertNotIn("took its line out", r.field("message") or "")
        self.assertEqual(self.read(".gitignore"), b"/app/.env\n")

    @unittest.skipUnless(POSIX and hasattr(os, "symlink"), "symlinks")
    def test_a_symlinked_gitignore_is_refused(self) -> None:
        self.git("init", "-q")
        real = os.path.join(self.tmp, "shared-ignore")
        with open(real, "wb") as f:
            f.write(b"*.log\n")
        os.symlink(real, self.path(".gitignore"))
        for cmd in (self.ENV, self.KEYS):
            with self.subTest(cmd=cmd):
                r = self.c2(*cmd)
                self.assertRefused(r, "c2 " + " ".join(cmd))
                self.assertIn("symlink", r.field("message") or "")
                self.assertEqual(r.field("hint"), "Add the line /.env to .gitignore by hand, then run the same command again.")
                with open(real, "rb") as f:
                    self.assertEqual(f.read(), b"*.log\n")
                self.assertTrue(os.path.islink(self.path(".gitignore")))
                self.assertFalse(os.path.exists(self.path(".env")))

    def test_a_gitignore_that_is_a_folder_is_refused(self) -> None:
        self.git("init", "-q")
        os.makedirs(self.path(".gitignore"))
        self.assertRefused(self.c2(*self.ENV))
        self.assertFalse(os.path.exists(self.path(".env")))

    @unittest.skipUnless(POSIX, "POSIX modes")
    def test_a_read_only_gitignore_is_refused(self) -> None:
        self.git("init", "-q")
        self.put(b"*.log\n", ".gitignore")
        os.chmod(self.path(".gitignore"), 0o444)
        r = self.c2(*self.KEYS)
        self.assertRefused(r)
        self.assertIn("isn't writable", r.field("message") or "")
        self.assertEqual(self.read(".gitignore"), b"*.log\n")

    def test_a_tracked_file_is_still_file_tracked(self) -> None:
        self.git("init", "-q")
        self.put(b"A=1\n", ".env")
        self.git("add", ".env")
        r = self.c2(*self.ENV)
        self.assertEqual(r.field("error"), "file_tracked")
        self.assertFalse(os.path.exists(self.path(".gitignore")))
        self.assertEqual(self.posts(), 0)

    # -------------------------------------------------------------------------------------------- at the same time

    def test_parallel_runs_add_the_line_once(self) -> None:
        self.git("init", "-q")
        self.put(b"node_modules/", ".gitignore")
        self.stub.fault("/v1/keys", method="POST", sleep=0.5, times=12)
        cmds: List[List[str]] = [["env", "receipts-9b", "--write", ".env"]] * 3 + [["keys", "create", "app", "--write", ".env.local"]] * 3
        ps = [subprocess.Popen([sys.executable, "-m", "c2", *c], cwd=self.work, env=self.env(), stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True) for c in cmds]
        outs = [p.communicate(timeout=120) for p in ps]
        self.assertEqual([p.returncode for p in ps], [0] * 6, outs)
        gi = self.read(".gitignore")
        self.assertTrue(gi.startswith(b"node_modules/\n"), gi)
        self.assertEqual(sorted(gi.split(b"\n")), [b"", b"/.env", b"/.env.local", b"node_modules/"])
        added = [ln for o, _ in outs for ln in o.splitlines() if ln.startswith("gitignore: added")]
        self.assertEqual(sorted(added), ["gitignore: added /.env to .gitignore", "gitignore: added /.env.local to .gitignore"])
        self.assertEqual(self.posts(), 2)
        self.assertFalse([n for n in os.listdir(self.work) if n.endswith(".c2-lock")])

    def test_the_hint_line_is_valid_json_in_json_mode(self) -> None:
        self.git("init", "-q")
        os.makedirs(self.path(".gitignore"))
        r = self.c2(*self.ENV, "--json")
        self.assertEqual(r.code, 1)
        body = json.loads(r.out)
        self.assertEqual(body["error"]["code"], "file_not_ignored")
        self.assertEqual(body["error"]["gitignore_line"], "/.env")


if __name__ == "__main__":
    unittest.main()
