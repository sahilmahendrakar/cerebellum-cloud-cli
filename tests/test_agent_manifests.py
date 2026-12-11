"""The Codex plugin, its marketplace, the Gemini CLI extension, and the icons the three manifests point at.

The repository carries the same skill for three tools. The root is the Codex plugin (.codex-plugin/plugin.json with
.agents/plugins/marketplace.json) and the Gemini CLI extension (gemini-extension.json), both reading skills/. The
Claude Code plugin is the folder plugins/cerebellum-cloud/ (tests/test_plugin.py), with its own copy of the skill. Checked against the limits OpenAI documents for a public submission
(https://developers.openai.com/plugins/deploy/submission), the marketplace fields in
https://developers.openai.com/codex/plugins/build, and the extension reference at
https://geminicli.com/docs/extensions/reference/. docs/agent-packaging.md says how each was tested with the real tool.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile
from typing import Any, Dict, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import c2
from tests.base import ROOT

CODEX_KEYS = {"name": str, "version": str, "description": str, "author": dict, "homepage": str, "repository": str,
              "license": str, "keywords": list, "skills": str, "interface": dict}
INTERFACE_KEYS = {"displayName": str, "shortDescription": str, "longDescription": str, "developerName": str, "category": str,
                  "capabilities": list, "websiteURL": str, "supportURL": str, "privacyPolicyURL": str, "termsOfServiceURL": str,
                  "defaultPrompt": list, "brandColor": str, "brandColorDark": str, "composerIcon": str, "composerIconDark": str,
                  "logo": str, "logoDark": str}
GEMINI_KEYS = {"name": str, "version": str, "description": str}
KEBAB = r"^[a-z0-9]+(-[a-z0-9]+)*$"
CLAUDE_PLUGIN = ("plugins", "cerebellum-cloud", ".claude-plugin", "plugin.json")  # the Claude Code plugin's manifest


def load(*parts: str) -> Dict[str, Any]:
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return json.load(f)


def png_size(rel: str) -> Tuple[int, int]:
    """Width and height of a PNG inside the repository, read from its header."""
    assert rel.startswith("./") and ".." not in rel and "\\" not in rel, rel
    path = os.path.join(ROOT, *rel[2:].split("/"))
    assert os.path.isfile(path) and not os.path.islink(path), rel
    assert os.path.getsize(path) <= 5 * 1024 * 1024, rel
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR", f"{rel} is not a PNG"
    return struct.unpack(">II", head[16:24])


class Icons(unittest.TestCase):
    def test_every_icon_is_a_square_png_inside_the_repository(self) -> None:
        claude, codex = load(*CLAUDE_PLUGIN), load(".codex-plugin", "plugin.json")["interface"]
        # the Claude Code plugin's icon is a path inside its own folder; the Codex ones are from the repository root
        self.assertTrue(claude["icon"].startswith("./"))
        paths = ["./plugins/cerebellum-cloud/" + claude["icon"][2:]]
        paths += [codex[k] for k in ("composerIcon", "composerIconDark", "logo", "logoDark") if k in codex]
        for rel in paths:
            w, h = png_size(rel)
            self.assertEqual(w, h, rel)
            self.assertTrue(48 <= w <= 4096, rel)
        with open(os.path.join(ROOT, *paths[0][2:].split("/")), "rb") as a, open(os.path.join(ROOT, *codex["logo"][2:].split("/")), "rb") as b:
            self.assertEqual(a.read(), b.read(), "one listing icon for both directories")


class CodexPlugin(unittest.TestCase):
    def check_types(self, obj: Dict[str, Any], known: Dict[str, Any], where: str) -> None:
        self.assertEqual(sorted(set(obj) - set(known)), [], f"{where}: fields this test doesn't know")
        for k, v in obj.items():
            self.assertIsInstance(v, known[k], f"{where}.{k}")

    def test_manifest(self) -> None:
        p, claude = load(".codex-plugin", "plugin.json"), load(*CLAUDE_PLUGIN)
        self.check_types(p, CODEX_KEYS, "plugin.json")
        for k in ("name", "version", "description", "author", "skills", "interface"):  # required in the Codex format
            self.assertIn(k, p)
        self.assertRegex(p["name"], KEBAB)
        self.assertLessEqual(len(p["name"]), 64)
        self.assertEqual(p["version"], c2.__version__, "the plugin's version is c2's, like the Claude Code plugin's")
        for k in ("name", "description", "repository", "license", "keywords", "homepage", "author"):
            self.assertEqual(p[k], claude[k], f"{k} is the same in both plugins")
        self.assertLessEqual(len(p["description"]), 4000)
        self.assertLessEqual(len(p["author"]["name"]), 120)
        self.assertLessEqual(len(p["keywords"]), 25)
        # the skill is the one in skills/: no second copy to keep in step
        self.assertEqual(p["skills"], "./skills/")
        # only .codex-plugin/plugin.json lives in that folder, and nothing that keeps a plugin out of the public
        # directory (app references, lifecycle hooks) is declared
        self.assertEqual(os.listdir(os.path.join(ROOT, ".codex-plugin")), ["plugin.json"])
        self.assertFalse(os.path.exists(os.path.join(ROOT, ".app.json")))
        self.assertFalse(os.path.exists(os.path.join(ROOT, "plugin.json")),
                         "a root plugin.json would be read as a portable manifest in place of .codex-plugin/plugin.json")

    def test_listing_fields_fit_the_submission_limits(self) -> None:
        i = load(".codex-plugin", "plugin.json")["interface"]
        self.check_types(i, INTERFACE_KEYS, "interface")
        for k in ("displayName", "shortDescription", "longDescription", "developerName", "category", "capabilities",
                  "composerIcon", "logo"):
            self.assertIn(k, i)
        self.assertLessEqual(len(i["displayName"]), 30)
        self.assertLessEqual(len(i["shortDescription"]), 30)
        self.assertLessEqual(len(i["longDescription"]), 4000)
        self.assertLessEqual(len(i["developerName"]), 80)
        self.assertLessEqual(len(i["capabilities"]), 20)
        self.assertTrue(all(isinstance(c, str) and 0 < len(c) <= 120 for c in i["capabilities"]))
        for k in ("websiteURL", "supportURL", "privacyPolicyURL", "termsOfServiceURL"):
            self.assertRegex(i[k], r"^https://[^@\s]+$")
            self.assertLessEqual(len(i[k]), 1024)
        prompts = i["defaultPrompt"]
        self.assertTrue(1 <= len(prompts) <= 3)
        self.assertEqual(len(set(prompts)), len(prompts))
        self.assertTrue(all(isinstance(q, str) and 0 < len(q) <= 128 and "@" not in q for q in prompts))
        for k in ("brandColor", "brandColorDark"):
            self.assertRegex(i[k], r"^#[0-9A-Fa-f]{6}$")
        # no price, limit or timing in the listing: those change, and the docs are where they are kept
        self.assertNotRegex(json.dumps(i), r"\$\s?\d|\d+\s?(GB|ms|seconds|minutes)\b")

    def test_marketplace(self) -> None:
        m, claude = load(".agents", "plugins", "marketplace.json"), load(".claude-plugin", "marketplace.json")
        self.assertEqual(sorted(m), ["interface", "name", "plugins"])
        self.assertEqual(m["name"], claude["name"], "one marketplace name: PLUGIN@MARKETPLACE is the same in Claude Code and Codex")
        self.assertTrue(m["interface"]["displayName"])
        self.assertEqual(len(m["plugins"]), 1)
        entry = m["plugins"][0]
        self.assertEqual(sorted(entry), ["category", "name", "policy", "source"])
        self.assertEqual(entry["name"], load(".codex-plugin", "plugin.json")["name"])
        # a local source is relative to the repository root, starts with ./ and stays inside it: here it is the root
        self.assertEqual(entry["source"], {"source": "local", "path": "./"})
        self.assertIn(entry["policy"]["installation"], {"AVAILABLE", "INSTALLED_BY_DEFAULT", "NOT_AVAILABLE"})
        self.assertIn(entry["policy"]["authentication"], {"ON_INSTALL", "ON_USE"})
        self.assertEqual(entry["category"], load(".codex-plugin", "plugin.json")["interface"]["category"])


class CodexZip(unittest.TestCase):
    def test_the_zip_for_the_directory_holds_the_plugin_and_nothing_else(self) -> None:
        spec = importlib.util.spec_from_file_location("codex_zip", os.path.join(ROOT, "scripts", "codex_zip.py"))
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)  # type: ignore[union-attr]
        tmp = tempfile.mkdtemp(prefix="c2-zip-")
        self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.devnull, "w") as quiet:
            out, sys.stdout = sys.stdout, quiet
            try:
                self.assertEqual(script.main([tmp]), 0)
            finally:
                sys.stdout = out
        (name,) = os.listdir(tmp)
        self.assertEqual(name, f"cerebellum-cloud-codex-plugin-{c2.__version__}.zip")
        with zipfile.ZipFile(os.path.join(tmp, name)) as z:
            names = z.namelist()
            manifest = json.loads(z.read(".codex-plugin/plugin.json"))
        self.assertEqual(sorted(names), sorted(
            [".codex-plugin/plugin.json", "LICENSE", "skills/cerebellum-cloud/SKILL.md"]
            + [manifest["interface"][k][2:] for k in ("composerIcon", "composerIconDark", "logo")]))


class GeminiExtension(unittest.TestCase):
    def test_manifest(self) -> None:
        g, claude = load("gemini-extension.json"), load(*CLAUDE_PLUGIN)
        self.assertEqual(sorted(set(g) - set(GEMINI_KEYS)), [])
        for k, kind in GEMINI_KEYS.items():
            self.assertIsInstance(g[k], kind, k)
        self.assertRegex(g["name"], KEBAB)  # lowercase letters, digits and dashes
        self.assertEqual(g["name"], claude["name"])
        self.assertEqual(g["version"], c2.__version__)
        self.assertEqual(g["description"], claude["description"])

    def test_it_adds_the_skill_and_nothing_else(self) -> None:
        # Gemini CLI loads skills/<name>/SKILL.md from an extension by itself. A GEMINI.md at the root would be put in
        # every session's context, and commands/, hooks/, agents/ or policies/ would add behavior nobody reviewed.
        for other in ("GEMINI.md", "commands", "hooks", "agents", "policies", ".env"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, other)), other)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "skills", "cerebellum-cloud", "SKILL.md")))


class OneDescription(unittest.TestCase):
    def test_the_install_lines_in_the_readme_name_each_tool_once(self) -> None:
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            text = f.read()
        market = load(".claude-plugin", "marketplace.json")["name"]
        self.assertIn(f"codex plugin marketplace add {c2.__repo__}", text)
        self.assertIn(f"codex plugin add cerebellum-cloud@{market}", text)
        self.assertIn(f"gemini extensions install https://github.com/{c2.__repo__}", text)
        self.assertIsNone(re.search(r"gemini extensions install (?!https://github\.com/)", text))


if __name__ == "__main__":
    unittest.main()
