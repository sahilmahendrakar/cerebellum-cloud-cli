"""c2 skill install and c2 skill show, run as the real CLI with a temporary home folder, PATH and project.

Nothing here touches the real home folder: HOME and USERPROFILE point into a temp folder, and PATH is a temp
folder holding only the fake agent commands a test puts there.
"""

from __future__ import annotations

import os
import stat
import sys
import unittest
from typing import Dict, Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import c2
from tests.base import ROOT, CliTest, Run

PACKAGED = os.path.join(ROOT, "src", "c2", "skill", "SKILL.md")
CLAUDE = os.path.join(".claude", "skills", "cerebellum-cloud", "SKILL.md")
SHARED = os.path.join(".agents", "skills", "cerebellum-cloud", "SKILL.md")
CLINE = os.path.join(".cline", "skills", "cerebellum-cloud", "SKILL.md")


def skill_text() -> str:
    with open(PACKAGED, encoding="utf-8", newline="") as f:
        return f.read()


class SkillInstall(CliTest):
    def setUp(self) -> None:
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)

    def run_skill(self, *args: str, cwd: Optional[str] = None, **extra: Optional[str]) -> Run:
        """No agent is detected unless the test says so: no agent variables, and PATH holds only self.bin."""
        env: Dict[str, Optional[str]] = {"CLAUDECODE": None, "PATH": self.bin}
        env.update(extra)
        r = self.c2("skill", *args, cwd=cwd, env=self.env(**env))
        if args[:1] == ("show",) and "--json" not in args:  # the skill itself, like the guide: longer than 30 lines
            self.assertEqual(sum(1 for ln in r.lines if ln.startswith("next:")), 1)
        else:
            self.assertContract(r, json_mode="--json" in args)
        return r

    def agent_dir(self, *parts: str) -> None:
        os.makedirs(os.path.join(self.home, *parts), exist_ok=True)

    def fake_command(self, name: str) -> None:
        path = os.path.join(self.bin, name + (".cmd" if sys.platform == "win32" else ""))
        with open(path, "w", encoding="utf-8") as f:
            f.write("@echo off\n" if sys.platform == "win32" else "#!/bin/sh\n")
        os.chmod(path, 0o755)

    def read(self, *parts: str) -> str:
        with open(os.path.join(*parts), encoding="utf-8", newline="") as f:
            return f.read()

    def write(self, path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def assertNoTempFiles(self, folder: str) -> None:
        for _, _, files in os.walk(folder):
            self.assertEqual([f for f in files if f.startswith(".SKILL.md.")], [])

    # ---------------------------------------------------------------------------------------------- install

    def test_first_run_creates_then_reruns_are_unchanged(self) -> None:
        self.agent_dir(".claude")
        self.agent_dir(".codex")
        r = self.run_skill("install")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.lines[0], f"skill: cerebellum-cloud {c2.__version__}")
        self.assertIn("created: ~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code)", r.lines)
        self.assertIn("created: ~/.agents/skills/cerebellum-cloud/SKILL.md (Codex)", r.lines)
        self.assertIn("not_found: Cursor, Gemini CLI, OpenCode, GitHub Copilot, Amp, Cline (add one with --agent)", r.lines)
        self.assertEqual(r.field("not_supported"), "Aider, Augment, Replit (no documented skill folder)")
        self.assertEqual(r.next, "c2 guide")
        for rel in (CLAUDE, SHARED):
            self.assertEqual(self.read(self.home, rel), skill_text(), rel)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.home, rel)).st_mode), 0o644)
        self.assertFalse(os.path.exists(os.path.join(self.home, CLINE)))
        self.assertNoTempFiles(self.home)
        r = self.run_skill("install")
        self.assertEqual(r.code, 0)
        self.assertIn("unchanged: ~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code)", r.lines)
        self.assertIn("unchanged: ~/.agents/skills/cerebellum-cloud/SKILL.md (Codex)", r.lines)
        self.assertEqual(len(self.stub.requests), 0, "skill commands never call the API")
        self.assertFalse(os.path.exists(self.cfg), "nor touch the config folder")

    def test_json(self) -> None:
        self.agent_dir(".claude")
        r = self.run_skill("install", "--json")
        self.assertEqual(r.code, 0)
        obj = r.json
        self.assertEqual(obj["status"], "done")
        self.assertEqual((obj["skill"], obj["version"], obj["scope"]), ("cerebellum-cloud", c2.__version__, "user"))
        self.assertEqual(obj["targets"], [{"path": os.path.join(self.home, CLAUDE), "agents": ["claude-code"], "result": "created"}])
        self.assertEqual(obj["not_supported"], ["aider", "augment", "replit"])
        self.assertIn("codex", obj["not_found"])
        self.assertEqual(obj["next"]["run"], "c2 guide")
        self.assertEqual(self.run_skill("install", "--json").json["targets"][0]["result"], "unchanged")

    def test_agents_are_found_by_folder_command_or_environment(self) -> None:
        self.agent_dir(".config", "opencode")  # OpenCode's folder
        self.agent_dir(".cline")
        self.fake_command("gemini")  # Gemini CLI on the PATH
        r = self.run_skill("install", CLAUDECODE="1")  # c2 runs inside Claude Code
        self.assertEqual(r.code, 0, r.out)
        self.assertIn("created: ~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code)", r.lines)
        # agents that read the same folder share one copy
        self.assertIn("created: ~/.agents/skills/cerebellum-cloud/SKILL.md (Gemini CLI, OpenCode)", r.lines)
        self.assertIn("created: ~/.cline/skills/cerebellum-cloud/SKILL.md (Cline)", r.lines)
        self.assertEqual(r.field("not_found"), "Codex, Cursor, GitHub Copilot, Amp (add one with --agent)")

    def test_codex_home_and_xdg_config_home(self) -> None:
        codex_home = os.path.join(self.tmp, "codex-home")
        xdg = os.path.join(self.tmp, "xdg")
        os.makedirs(codex_home)
        os.makedirs(os.path.join(xdg, "amp"))
        r = self.run_skill("install", CODEX_HOME=codex_home, XDG_CONFIG_HOME=xdg)
        self.assertIn("created: ~/.agents/skills/cerebellum-cloud/SKILL.md (Codex, Amp)", r.lines)

    def test_agent_limits_the_targets_and_needs_no_detection(self) -> None:
        self.agent_dir(".claude")
        r = self.run_skill("install", "--agent", "codex", "--agent", "copilot")
        self.assertEqual(r.code, 0, r.out)
        self.assertIn("created: ~/.agents/skills/cerebellum-cloud/SKILL.md (Codex, GitHub Copilot)", r.lines)
        self.assertIsNone(r.field("not_found"))
        self.assertFalse(os.path.exists(os.path.join(self.home, CLAUDE)), "--agent installs only for the agents named")
        r = self.run_skill("install", "--agent", "claude,gemini")
        self.assertIn("created: ~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code)", r.lines)
        self.assertIn("unchanged: ~/.agents/skills/cerebellum-cloud/SKILL.md (Gemini CLI)", r.lines)

    def test_unknown_and_unsupported_agents_are_usage_errors(self) -> None:
        r = self.run_skill("install", "--agent", "windsurf")
        self.assertEqual(r.code, 2)
        self.assertIn("Unknown agent 'windsurf'. Supported: claude-code, codex, cursor, gemini-cli, opencode, github-copilot, amp, cline.",
                      r.field("message"))
        r = self.run_skill("install", "--agent", "aider")
        self.assertEqual(r.code, 2)
        self.assertIn("Aider isn't supported", r.field("message"))
        self.assertEqual(r.next, "c2 skill --help")
        self.assertEqual(os.listdir(self.home), [])

    def test_no_agent_found_says_so_and_explains_agent(self) -> None:
        r = self.run_skill("install")
        self.assertEqual(r.code, 2)
        self.assertEqual(r.field("error"), "usage")
        self.assertIn("No coding agent found on this machine", r.field("message"))
        self.assertIn("Name one with --agent: claude-code, codex,", r.field("message"))
        self.assertEqual(r.field("usage"), "c2 skill install [--project] [--agent NAME]... | c2 skill show")
        self.assertEqual(r.next, "c2 skill --help")
        self.assertEqual(os.listdir(self.home), [])
        self.assertEqual(self.run_skill("install", "--json").json["error"]["code"], "usage")

    def test_project_writes_at_the_repository_root(self) -> None:
        repo = os.path.join(self.tmp, "repo")
        sub = os.path.join(repo, "app", "src")
        os.makedirs(sub)
        os.makedirs(os.path.join(repo, ".git"))
        self.agent_dir(".claude")
        self.agent_dir(".cursor")
        r = self.run_skill("install", "--project", cwd=sub)
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(os.path.realpath(r.field("project")), os.path.realpath(repo))
        self.assertIn("created: .claude/skills/cerebellum-cloud/SKILL.md (Claude Code)", r.lines)
        self.assertIn("created: .agents/skills/cerebellum-cloud/SKILL.md (Cursor)", r.lines)
        self.assertEqual(self.read(repo, CLAUDE), skill_text())
        self.assertEqual(self.read(repo, SHARED), skill_text())
        self.assertFalse(os.path.exists(os.path.join(self.home, CLAUDE)), "--project writes nothing in the home folder")
        obj = self.run_skill("install", "--project", "--json", cwd=sub).json
        self.assertEqual((obj["scope"], os.path.realpath(obj["project"])), ("project", os.path.realpath(repo)))
        self.assertEqual({t["result"] for t in obj["targets"]}, {"unchanged"})

    def test_project_outside_a_repository_is_the_current_folder(self) -> None:
        r = self.run_skill("install", "--project", "--agent", "cline")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(os.path.realpath(r.field("project")), os.path.realpath(self.work))
        self.assertEqual(self.read(self.work, CLINE), skill_text())

    def test_an_older_version_is_updated(self) -> None:
        old = skill_text().replace(f'c2-version: "{c2.__version__}"', 'c2-version: "0.0.1"').replace("## Rules", "## Old rules")
        path = os.path.join(self.home, CLAUDE)
        self.write(path, old)
        r = self.run_skill("install", "--agent", "claude-code")
        self.assertEqual(r.code, 0, r.out)
        self.assertIn("updated: ~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code)", r.lines)
        self.assertEqual(self.read(path), skill_text())
        self.assertNoTempFiles(self.home)

    def test_the_same_skill_with_windows_line_endings_is_unchanged(self) -> None:
        path = os.path.join(self.home, CLAUDE)
        self.write(path, skill_text().replace("\n", "\r\n"))
        r = self.run_skill("install", "--agent", "claude-code")
        self.assertIn("unchanged: ~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code)", r.lines)

    def test_files_c2_did_not_write_are_kept(self) -> None:
        cases = {
            "foreign": ("---\nname: cerebellum-cloud\ndescription: My own notes.\n---\n\nMine.\n", "c2 didn't write this file"),
            "no front matter": ("Just notes.\n", "c2 didn't write this file"),
            "other skill": (skill_text().replace("name: cerebellum-cloud", "name: something-else"), "c2 didn't write this file"),
            "edited": (skill_text() + "\nMy note.\n", "changed by hand, so c2 leaves it (delete it to reinstall)"),
            "newer": (skill_text().replace(f'c2-version: "{c2.__version__}"', 'c2-version: "99.0.0"'), "written by a newer c2 (99.0.0)"),
            "unreadable version": (skill_text().replace(f'c2-version: "{c2.__version__}"', 'c2-version: "next"'), "written by a newer c2"),
        }
        path = os.path.join(self.home, CLAUDE)
        for case, (content, reason) in cases.items():
            with self.subTest(case=case):
                self.write(path, content)
                r = self.run_skill("install", "--agent", "claude-code")
                self.assertEqual(r.code, 0, r.out)
                self.assertTrue(r.field("kept").startswith("~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code): "), r.out)
                self.assertIn(reason, r.field("kept"))
                self.assertEqual(self.read(path), content, "the file is left as it was")
                self.assertEqual(self.run_skill("install", "--agent", "claude-code", "--json").json["targets"][0]["result"], "kept")

    @unittest.skipIf(sys.platform == "win32", "symlinks need privileges on Windows")
    def test_symlinked_targets_are_refused(self) -> None:
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        # the skill folder is a symlink (as npx skills makes them)
        os.makedirs(os.path.join(self.home, ".claude", "skills"))
        os.symlink(elsewhere, os.path.join(self.home, ".claude", "skills", "cerebellum-cloud"))
        # the file is a symlink
        target = os.path.join(self.tmp, "target.md")
        self.write(target, "not c2's\n")
        os.makedirs(os.path.join(self.home, ".agents", "skills", "cerebellum-cloud"))
        os.symlink(target, os.path.join(self.home, SHARED))
        r = self.run_skill("install", "--agent", "claude-code", "--agent", "codex")
        self.assertEqual(r.code, 0, r.out)
        skipped = [ln for ln in r.lines if ln.startswith("skipped: ")]
        self.assertEqual(len(skipped), 2, r.out)
        for ln in skipped:
            self.assertIn("a symlink: c2 doesn't write through symlinks", ln)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(self.read(target), "not c2's\n")

    def test_a_folder_that_cannot_be_written_fails_with_file_error(self) -> None:
        # ~/.claude/skills is a file, so the skill folder can't be made (works the same for root, unlike chmod)
        self.write(os.path.join(self.home, ".claude", "skills"), "")
        self.agent_dir(".codex")
        r = self.run_skill("install", "--agent", "claude-code", "--agent", "codex")
        self.assertEqual(r.code, 1, r.out)
        self.assertEqual(r.field("error"), "file_error")
        self.assertTrue(r.field("failed").startswith("~/.claude/skills/cerebellum-cloud/SKILL.md (Claude Code): "), r.out)
        self.assertIn("Couldn't write ~/.claude/skills/cerebellum-cloud/SKILL.md", r.field("message"))
        self.assertIn("created: ~/.agents/skills/cerebellum-cloud/SKILL.md (Codex)", r.lines, "the other targets are still written")
        self.assertEqual(r.next, "c2 skill install --agent claude-code --agent codex")
        obj = self.run_skill("install", "--agent", "claude-code", "--agent", "codex", "--json").json
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"]["code"], "file_error")

    def test_usage(self) -> None:
        for args in ([], ["frob"], ["show", "--project"], ["show", "--agent", "codex"], ["install", "extra"]):
            with self.subTest(args=args):
                r = self.run_skill(*args)
                self.assertEqual(r.code, 2, r.out)
                self.assertEqual(r.field("error"), "usage")

    # ---------------------------------------------------------------------------------------------- show

    def test_show_prints_the_skill(self) -> None:
        r = self.run_skill("show")
        self.assertEqual(r.code, 0)
        self.assertEqual(r.out, skill_text().rstrip("\n") + "\n\nnext: c2 skill install\n")
        obj = self.run_skill("show", "--json").json
        self.assertEqual(obj["text"], skill_text().rstrip("\n"))
        self.assertEqual((obj["skill"], obj["version"]), ("cerebellum-cloud", c2.__version__))
        self.assertEqual(os.listdir(self.home), [], "show writes nothing")

    def test_help(self) -> None:
        r = self.c2("--help")
        self.assertIn("skill install [--project] | show", r.out)
        r = self.c2("skill", "--help")
        self.assertEqual(r.code, 0)
        self.assertTrue(r.lines[0].startswith("usage: c2 skill install [--project] [--agent NAME]..."))
        self.assertIn("claude-code, codex", r.out)
        self.assertIn("c2 skill install", self.c2("guide").out)


class SkillDocs(unittest.TestCase):
    def test_readme_lists_the_command(self) -> None:
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            readme = f.read()
        self.assertIn("c2 skill install", readme)
        self.assertIn("c2 skill show", readme)

    def test_readme_gives_the_three_ways_in(self) -> None:
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            readme = f.read()
        section = readme.split("## Use it from an agent\n", 1)[1].split("\n## ", 1)[0]
        for command in (f"uvx {c2.__dist__} guide", f"npx skills add {c2.__repo__} -g", "c2 skill install",
                        f"claude plugin install cerebellum-cloud --marketplace {c2.__repo__}"):
            self.assertIn(f"`{command}`", section)


if __name__ == "__main__":
    unittest.main()
