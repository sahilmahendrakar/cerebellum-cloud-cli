"""The cerebellum-cloud Agent Skill (skills/cerebellum-cloud/SKILL.md): its format, what it promises, and that every
c2 command in it runs as written.

The format rules are the Agent Skills specification's (https://agentskills.io/specification) and Claude Code's
(https://code.claude.com/docs/en/skills): YAML front matter on the first line, a name of lowercase letters, digits
and single hyphens that matches the folder, a description of at most 1024 characters, metadata as string values.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
import unittest
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import c2
from tests.base import ROOT
from tests.test_next_contract import PLACEHOLDER, runnable

UVX = re.escape(f"uvx {c2.__dist__}")

SKILL = os.path.join(ROOT, "skills", "cerebellum-cloud", "SKILL.md")
PACKAGED = os.path.join(ROOT, "src", "c2", "skill", "SKILL.md")
PLUGIN_COPY = os.path.join(ROOT, "plugins", "cerebellum-cloud", "skills", "cerebellum-cloud", "SKILL.md")


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def split(text: str) -> Tuple[Dict[str, object], str]:
    """The front matter (the small YAML subset the skill uses: plain scalars and one map of strings) and the body."""
    lines = text.split("\n")
    assert lines[0] == "---", "the front matter must start on the first line"
    end = lines.index("---", 1)
    meta: Dict[str, object] = {}
    current = None
    for ln in lines[1:end]:
        m = re.fullmatch(r"([a-z][a-z0-9-]*):(?: (.*))?", ln)
        if m:
            key, value = m.group(1), m.group(2)
            meta[key] = {} if value is None else value
            current = key if value is None else None
            continue
        m = re.fullmatch(r"  ([a-z][a-z0-9-]*): \"([^\"]*)\"", ln)
        assert m and current, f"front matter line outside the subset: {ln!r}"
        meta[current][m.group(1)] = m.group(2)  # type: ignore[index]
    return meta, "\n".join(lines[end + 1:])


def commands(body: str) -> List[str]:
    """Every c2 command in the skill: lines of code blocks and inline code spans that start with c2 (or with
    ``uvx cerebellum-cloud``, the same command run without installing it; given back with ``c2`` in its place)."""
    found: List[str] = []
    in_block = False
    for ln in body.split("\n"):
        if ln.startswith("```"):
            in_block = not in_block
            continue
        if in_block:
            cmd = ln.split("#", 1)[0].strip()
            if cmd:
                found.append(cmd)
            continue
        found += [s for s in re.findall(r"`([^`]+)`", ln) if re.match(rf"(c2|{UVX})(\s|$)", s)]
    return [re.sub(rf"^{UVX}(?=\s|$)", "c2", c) for c in found]


class SkillFile(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = read_bytes(SKILL)
        self.text = self.raw.decode("utf-8")
        self.meta, self.body = split(self.text)

    def test_packaged_copy_is_byte_identical(self) -> None:
        self.assertEqual(read_bytes(PACKAGED), self.raw, "src/c2/skill/SKILL.md must be a copy of skills/cerebellum-cloud/SKILL.md")

    def test_the_claude_code_plugins_copy_is_byte_identical(self) -> None:
        self.assertEqual(read_bytes(PLUGIN_COPY), self.raw,
                         "plugins/cerebellum-cloud/skills/cerebellum-cloud/SKILL.md must be a copy of skills/cerebellum-cloud/SKILL.md")

    def test_format(self) -> None:
        self.assertNotIn(b"\r", self.raw)
        self.assertTrue(self.text.endswith("\n"))
        name = self.meta["name"]
        self.assertEqual(name, "cerebellum-cloud")
        self.assertEqual(name, os.path.basename(os.path.dirname(SKILL)), "the name matches the folder")
        self.assertRegex(name, r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertLessEqual(len(name), 64)
        self.assertLessEqual(set(self.meta), {"name", "description", "license", "compatibility", "metadata", "allowed-tools"})
        desc = self.meta["description"]
        self.assertIsInstance(desc, str)
        self.assertTrue(0 < len(desc) <= 1024, len(desc))
        # a plain YAML scalar: no ": " or " #" (they would end it), no leading quote or indicator
        self.assertNotIn(": ", desc)
        self.assertNotIn(" #", desc)
        self.assertNotRegex(desc[0], r"[\"'&*!|>%@`\[\]{},?:-]")
        self.assertEqual(self.meta["license"], "MIT")
        self.assertEqual(self.meta["metadata"], {"c2-version": c2.__version__}, "metadata.c2-version is c2's version")

    def test_body_is_short(self) -> None:
        self.assertLess(len(self.text.split("\n")), 120)
        self.assertLessEqual(max(len(ln) for ln in self.text.split("\n")[6:]), 120)

    def test_description_triggers_on_the_real_situations(self) -> None:
        desc = self.meta["description"].lower()
        for words in ("fine-tuned", "lora adapter", "gguf", "hugging face repo of their own weights", "hosted", "served", "deployed",
                      "openai-compatible", "cerebellum cloud", "c^2", "call", "test", "debug", "wire", "usage"):
            self.assertIn(words, desc)
        # it never claims to host any model: only the person's own, and it says so
        self.assertIn("not for hosting another provider's stock base models", desc)
        self.assertNotRegex(desc, r"\b(any|all) (llm|model)s?\b")

    def test_no_prices_limits_timings_or_model_lists(self) -> None:
        for pattern in (r"\$\s*\d", r"\d+(\.\d+)?\s*(s|sec|seconds?|min|minutes?|hours?|ms)\b", r"\b\d+\s*(k|m|b)?\s*tokens\b",
                        r"\b\d+(\.\d+)?\s*(gb|mb)\b", r"\b(qwen|llama|mistral|gemma|phi|deepseek)\b"):
            self.assertNotRegex(self.text.lower(), pattern)
        # no promise about waking or cold starts
        self.assertNotRegex(self.text.lower(), r"(wakes?|cold[- ]starts?)\s+(in|within|after|takes)")

    def test_it_defers_to_the_guide(self) -> None:
        for topic in ("c2 guide", "c2 guide deploy", "c2 guide call", "c2 guide errors", "c2 guide auth"):
            self.assertIn(f"`{topic}`", self.body)
        for rule in ("next:", "ask:", "link:", "answer:", "message:", "never ask the person for a key", "stop following",
                     "exit codes", "uvx", "CEREBELLUM_API_KEY", "CEREBELLUM_BASE_URL", "CEREBELLUM_MODEL", "any openai sdk"):
            self.assertIn(rule.lower(), self.body.lower())

    def test_golden_path_is_five_commands(self) -> None:
        block = self.body.split("## The golden path", 1)[1].split("```sh\n", 1)[1].split("```", 1)[0]
        cmds = [ln.split("#")[0].strip() for ln in block.strip().split("\n")]
        self.assertEqual([c.split()[1] for c in cmds], ["deploy", "status", "invoke", "env", "guide"])

    def test_every_command_runs_as_written(self) -> None:
        cmds = commands(self.body)
        self.assertGreater(len(cmds), 15)  # the extraction found them (it isn't vacuous)
        problems = []
        for cmd in cmds:
            line = cmd
            if PLACEHOLDER.search(line):
                problems.append(f"{cmd}: placeholder")
                continue
            try:
                shlex.split(line)
            except ValueError as e:
                problems.append(f"{cmd}: doesn't parse ({e})")
                continue
            ok, out = runnable(line)
            if not ok:
                problems.append(f"{cmd}: c2 refuses it: {out.strip()}")
        self.assertEqual(problems, [], "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
