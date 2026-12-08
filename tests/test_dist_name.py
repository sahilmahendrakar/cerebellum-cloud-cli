"""The distribution's name: c2 is published as ``cerebellum-cloud`` (``c2.__dist__``), never as ``c2``.

Why this is a safety test and not a style check: the name ``c2`` on PyPI belongs to another project. A text that
tells a person or an agent to install or run ``c2`` from PyPI (with pip, pipx, uv or uvx, or by pinning a version of it) makes them run
someone else's code, with their shell and their keys. So no file in the repository, no help or guide page and no
next: line may say it, and every copy of the real name agrees with ``c2.__dist__``.

Also: how c2 names itself in next: lines, so an agent can run them as they are (installed as ``c2`` or as
``cerebellum-cloud``, ``python -m c2``, or through uvx under either name).
"""

from __future__ import annotations

import importlib.util
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from typing import Dict, List
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import c2
from c2 import agent
from c2.help import COMMANDS
from tests.base import ROOT, SRC, CliTest, clean_env

WINDOWS = sys.platform == "win32"
BARE = "c2"  # the name on PyPI that is another project's; the patterns are built from it so this file passes its own scan
_AFTER = r"(?![A-Za-z0-9_.-])"  # c2 itself, not c2-cli or c2.whl
FORBIDDEN = [
    (re.compile(rf"\b(?:pip3?|pipx|uv tool|uv pip|python -m pip) install\s+(?:-\S+\s+)*[\"']?{BARE}{_AFTER}"), "installs c2 from PyPI"),
    (re.compile(rf"\b(?:uv|poetry|pdm) add\s+(?:-\S+\s+)*[\"']?{BARE}{_AFTER}"), "adds c2 from PyPI"),
    (re.compile(rf"\buvx\s+(?:--from[\s=]+)?{BARE}{_AFTER}"), "runs c2 from PyPI with uvx"),
    (re.compile(rf"(?<![A-Za-z0-9_.-]){BARE}\s*(?:==|~=|>=)"), "pins c2 from PyPI"),
    (re.compile(rf"\b(?:sahilmahendrakar|cerebellumlabs)/{BARE}{_AFTER}"), "names the repository's old address"),
]


def forbidden(text: str) -> List[str]:
    """What in ``text`` tells someone to fetch c2 from PyPI (or names the old repository), with the line."""
    found = []
    for rx, why in FORBIDDEN:
        for m in rx.finditer(text):
            line = text[text.rfind("\n", 0, m.start()) + 1:text.find("\n", m.end()) if "\n" in text[m.end():] else len(text)]
            found.append(f"{why}: {line.strip()[:160]}")
    return found


def tracked_files() -> List[str]:
    """The repository's files: git's list when this is a checkout, else every file (an unpacked sdist)."""
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, timeout=60).stdout
        files = [f for f in out.decode("utf-8").split("\0") if f]
        if files:
            return [os.path.normpath(f) for f in files if os.path.isfile(os.path.join(ROOT, f))]
    except (OSError, subprocess.SubprocessError):
        pass
    skip = {".git", ".ruff_cache", "__pycache__", "dist", "build", ".venv"}
    found = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in skip and not d.endswith(".egg-info")]
        found += [os.path.relpath(os.path.join(folder, f), ROOT) for f in files]
    return found


def read_text(rel: str):
    with open(os.path.join(ROOT, rel), "rb") as f:
        raw = f.read()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None  # not text


def name_script():
    spec = importlib.util.spec_from_file_location("set_dist_name", os.path.join(ROOT, "scripts", "set_dist_name.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


class NeverC2FromPyPI(CliTest):
    def test_the_scan_catches_each_form(self) -> None:
        bad = [f"pip install {BARE}", f"pip install -U {BARE}", f"python -m pip install '{BARE}'", f"pipx install {BARE}",
               f"uv tool install {BARE}", f"uv pip install {BARE}", f"uvx {BARE} guide", f"uvx --from {BARE} {BARE}",
               f"uvx {BARE}@latest", f"`uvx {BARE}`", f"{BARE}==0.1.0", f'"{BARE}=={c2.__version__}"', f"uv add {BARE}",
               f"github.com/sahilmahendrakar/{BARE}", f"cerebellumlabs/{BARE}"]
        for text in bad:
            with self.subTest(text=text):
                self.assertTrue(forbidden(text), text)
        good = [f"pip install {c2.__dist__}", f"uvx {c2.__dist__} guide", f"uvx --from {c2.__dist__} {BARE} --version",
                f"uvx --from dist/x.whl {BARE} --version", "pip install openai", f"{BARE} guide", f"pip install {BARE}-other",
                f"sahilmahendrakar/{BARE}-cli", f"python -m {BARE}", f"run {BARE} with uvx"]
        for text in good:
            with self.subTest(text=text):
                self.assertEqual(forbidden(text), [], text)

    def test_no_tracked_file_says_it(self) -> None:
        files = tracked_files()
        self.assertGreater(len(files), 40)  # the walk found the repository (it isn't vacuous)
        problems = []
        for rel in files:
            text = read_text(rel)
            if text is not None:
                problems += [f"{rel}: {p}" for p in forbidden(text)]
        self.assertEqual(problems, [])

    def test_no_help_guide_or_skill_page_says_it(self) -> None:
        pages = [["--help"], ["--version"], ["skill", "show"]] + [["guide", *t] for t in ([], ["deploy"], ["call"], ["errors"], ["auth"])]
        pages += [[*name.split(), "--help"] for name in COMMANDS]
        for args in pages:
            with self.subTest(args=args):
                r = self.c2(*args)
                self.assertEqual(r.code, 0, r.out + r.err)
                self.assertEqual(forbidden(r.out + r.err), [])

    def test_the_guide_and_help_give_the_install_line(self) -> None:
        guide = self.c2("guide").out
        self.assertIn(f"Install with `pipx install {c2.__dist__}` or `uv tool install {c2.__dist__}`", guide)
        self.assertIn(f"`pip install {c2.__dist__}` inside a virtual environment", guide)
        self.assertIn(f"With nothing installed, write `uvx {c2.__dist__}` in place of `c2`.", guide)
        self.assertIn(f"With nothing installed, run it as: uvx {c2.__dist__} COMMAND", self.c2("--help").out)


class OneName(unittest.TestCase):
    def test_pyproject_publishes_the_name_with_both_commands(self) -> None:
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(re.findall(r'(?m)^name = "([^"]+)"', text), [c2.__dist__])
        scripts = text.split("[project.scripts]\n", 1)[1].split("\n[", 1)[0]
        self.assertEqual(sorted(re.findall(r'(?m)^([A-Za-z0-9._-]+) = "c2\.cli:main"', scripts)), sorted(["c2", c2.__dist__]))
        self.assertNotIn("dependencies = [\"", text, "c2 needs nothing else")
        self.assertFalse(os.path.exists(os.path.join(ROOT, "packages")), "one distribution: no alias package")

    def test_the_name_is_defined_once_and_every_copy_agrees(self) -> None:
        script = name_script()
        self.assertTrue(script.valid(c2.__dist__))
        self.assertEqual(script.current(), c2.__dist__)
        ours = re.compile(r"\b(?:pip3?|pipx|uv tool|uv pip) install (?:-U |--upgrade )?([A-Za-z0-9._-]+)|\buvx ([A-Za-z0-9._-]+)"
                          r"|pypi\.org/project/([A-Za-z0-9._-]+)")
        found: Dict[str, int] = {}
        for rel in tracked_files():
            if rel.startswith("tests" + os.sep):
                continue
            text = read_text(rel)
            if text is None:
                continue
            names = {n for m in ours.finditer(text) for n in m.groups() if n}
            other = {n for n in names if n.lower().startswith("cerebellum") and n != c2.__dist__}
            self.assertEqual(other, set(), f"{rel} names another distribution for c2")
            if script.find(c2.__dist__, text):
                found[rel] = len(script.find(c2.__dist__, text))
        for rel in found:
            self.assertIn(rel, script.FILES, f"{rel} names the distribution but scripts/set_dist_name.py doesn't rewrite it")
        for rel in script.FILES:
            self.assertIn(rel, found, f"{rel} is listed in scripts/set_dist_name.py but has no copy of the name")

    def test_the_script_rewrites_every_copy_and_nothing_else(self) -> None:
        script = name_script()
        tmp = tempfile.mkdtemp(prefix="c2-dist-")
        self.addCleanup(shutil.rmtree, tmp, True)
        before = {}
        for rel in script.FILES:
            os.makedirs(os.path.dirname(os.path.join(tmp, rel)) or tmp, exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, rel), os.path.join(tmp, rel))
            before[rel] = read_text(rel)
        script.ROOT = tmp
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            for bad in ("c2", "C2", "Bad Name", "-x", "c2_", ""):
                self.assertEqual(script.main([bad]), 2, bad)
            self.assertEqual(script.main(["example-cli"]), 0)
        self.assertEqual(script.current(), "example-cli")
        for rel in script.FILES:
            with open(os.path.join(tmp, rel), encoding="utf-8", newline="") as f:
                after = f.read()
            self.assertEqual(script.find(c2.__dist__, after), [], f"{rel} still names {c2.__dist__}")
            self.assertEqual(len(script.find("example-cli", after)), len(script.find(c2.__dist__, before[rel])), rel)
            self.assertEqual(forbidden(after), [], rel)
            # the skill and the plugin keep their own name
            self.assertEqual(after.count("skills/cerebellum-cloud"), before[rel].count("skills/cerebellum-cloud"), rel)
            self.assertEqual(after.count("plugin install cerebellum-cloud"), before[rel].count("plugin install cerebellum-cloud"), rel)
        with open(os.path.join(tmp, "pyproject.toml"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('name = "example-cli"', text)
        self.assertIn('example-cli = "c2.cli:main"', text)
        self.assertIn('c2 = "c2.cli:main"', text)
        with open(os.path.join(tmp, "skills", "cerebellum-cloud", "SKILL.md"), encoding="utf-8") as f:
            skill = f.read()
        self.assertIn("\nname: cerebellum-cloud\n", skill)
        self.assertIn("`uvx example-cli guide`", skill)


def make_command(folder: str, name: str) -> str:
    """An executable file that shutil.which finds as ``name`` (on Windows through PATHEXT's .EXE)."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name + (".exe" if WINDOWS else ""))
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class Launcher(unittest.TestCase):
    """agent.launcher with a stand-in sys: installed (sys.prefix outside uv's cache) or run by uvx (inside it)."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="c2-launch-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.uvx = os.path.join(self.tmp, "cache", "uv", "archive-v0", "Xy12")  # an environment uvx made
        self.uvx_bin = os.path.join(self.uvx, "Scripts" if WINDOWS else "bin")
        make_command(self.uvx_bin, "c2")
        make_command(self.uvx_bin, c2.__dist__)

    def launch(self, prefix: str, argv0: str, *path: str) -> str:
        with mock.patch.object(agent, "sys", SimpleNamespace(prefix=prefix, argv=[argv0])):
            return agent.launcher({"PATH": os.pathsep.join(path)})

    def test_installed_it_names_the_command_it_was_started_as(self) -> None:
        venv = os.path.join(self.tmp, "venv")
        cases = {"c2": "c2", "/v/bin/c2": "c2", f"/v/bin/{c2.__dist__}": c2.__dist__, r"C:\v\Scripts\c2.exe": "c2",
                 rf"C:\v\Scripts\{c2.__dist__}.exe": c2.__dist__, rf"C:\v\Scripts\{c2.__dist__.upper()}.EXE": c2.__dist__,
                 f"{c2.__dist__}-script.py": c2.__dist__, "/v/lib/python3.13/site-packages/c2/__main__.py": "c2", "": "c2",
                 "/usr/bin/something-else": "c2"}
        for argv0, want in cases.items():
            with self.subTest(argv0=argv0):
                self.assertEqual(self.launch(venv, argv0, self.uvx_bin), want)

    def test_from_uvx_with_nothing_installed_it_is_uvx_and_the_distribution(self) -> None:
        for argv0 in ("c2", c2.__dist__, os.path.join(self.uvx_bin, "c2")):
            with self.subTest(argv0=argv0):
                # uvx puts its own environment on the PATH: those copies don't count
                self.assertEqual(self.launch(self.uvx, argv0, self.uvx_bin, os.path.join(self.tmp, "empty")), f"uvx {c2.__dist__}")
                self.assertEqual(self.launch(self.uvx, argv0), f"uvx {c2.__dist__}")

    def test_from_uvx_an_installed_copy_wins(self) -> None:
        tool = os.path.join(self.tmp, "tool", "bin")
        make_command(tool, "c2")
        make_command(tool, c2.__dist__)
        self.assertEqual(self.launch(self.uvx, "c2", self.uvx_bin, tool), "c2")
        self.assertEqual(self.launch(self.uvx, c2.__dist__, tool, self.uvx_bin), "c2")

    def test_from_uvx_another_programs_c2_is_never_named(self) -> None:
        theirs = os.path.join(self.tmp, "theirs", "bin")
        make_command(theirs, "c2")  # another program called c2, and ours isn't installed
        self.assertEqual(self.launch(self.uvx, "c2", theirs, self.uvx_bin), f"uvx {c2.__dist__}")
        ours = os.path.join(self.tmp, "ours", "bin")
        make_command(ours, "c2")
        make_command(ours, c2.__dist__)
        # theirs comes first on the PATH, so c2 would run it: name ours by the distribution's name
        self.assertEqual(self.launch(self.uvx, "c2", theirs, ours), c2.__dist__)

    def test_a_copy_in_uvs_cache_is_not_installed(self) -> None:
        other = os.path.join(self.tmp, "cache", "uv", "archive-v0", "Other", "bin")
        make_command(other, "c2")
        make_command(other, c2.__dist__)
        self.assertEqual(self.launch(self.uvx, "c2", other), f"uvx {c2.__dist__}")


class LauncherForReal(unittest.TestCase):
    """The real CLI in a real process, started each way, prints next: lines that start the way it was started."""

    def run_as(self, python: str, script: str, path: str = "") -> str:
        env = clean_env(PATH=path or os.environ.get("PATH", ""))
        p = subprocess.run([python, script, "--version"] if script else [python, "-m", "c2", "--version"], capture_output=True,
                           text=True, encoding="utf-8", env=env, cwd=self.tmp, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.split("\n")[0], f"c2 {c2.__version__} ({c2.__dist__})")
        return p.stdout.rstrip("\n").split("\n")[-1]

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="c2-real-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def script(self, folder: str, name: str) -> str:
        """A console script as pip writes one: a file named like the command that calls c2.cli:main."""
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"import sys\nsys.path.insert(0, {SRC!r})\nfrom c2.cli import main\nsys.exit(main())\n")
        return path

    def test_installed(self) -> None:
        bin_dir = os.path.join(self.tmp, "bin")
        self.assertEqual(self.run_as(sys.executable, ""), "next: c2 guide")  # python -m c2
        self.assertEqual(self.run_as(sys.executable, self.script(bin_dir, "c2")), "next: c2 guide")
        self.assertEqual(self.run_as(sys.executable, self.script(bin_dir, c2.__dist__)), f"next: {c2.__dist__} guide")

    def test_through_uvx_under_either_name(self) -> None:
        # an environment where uvx makes them: under uv's cache, with the commands in its own bin folder on the PATH
        env_dir = os.path.join(self.tmp, "cache", "uv", "archive-v0", "AbC123")
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", env_dir], check=True, capture_output=True, timeout=300)
        bin_dir = os.path.join(env_dir, "Scripts" if WINDOWS else "bin")
        python = os.path.join(bin_dir, "python.exe" if WINDOWS else "python")
        path = os.pathsep.join([bin_dir, os.environ.get("PATH", "")])
        for name in ("c2", c2.__dist__):
            with self.subTest(name=name):
                self.assertEqual(self.run_as(python, self.script(bin_dir, name), path), f"next: uvx {c2.__dist__} guide")


if __name__ == "__main__":
    unittest.main()
