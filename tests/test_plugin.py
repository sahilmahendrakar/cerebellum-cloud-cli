"""The Claude Code plugin and its marketplace: .claude-plugin/plugin.json and .claude-plugin/marketplace.json.

Checked against the fields Claude Code documents (https://code.claude.com/docs/en/plugins-reference and
https://code.claude.com/docs/en/plugins/marketplace-reference): types, the required keys, the name rules, path
rules for sources, and that the plugin exposes the cerebellum-cloud skill from its default skills/ folder.
Also: the repository slug is defined once (c2.__repo__) and every copy of it agrees.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from typing import Any, Dict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import c2
from tests.base import ROOT

PLUGIN_KEYS = {  # plugin.json top-level fields and their JSON types
    "$schema": str, "name": str, "displayName": str, "version": str, "description": str, "author": dict, "homepage": str,
    "repository": str, "license": str, "keywords": list, "metadata": dict, "icon": str, "documentationUrl": str,
    "supportUrl": str, "privacyPolicyUrl": str, "termsOfServiceUrl": str, "defaultEnabled": bool, "engines": dict,
    "dependencies": list, "network": dict, "userConfig": dict, "skills": (str, list), "commands": (str, list, dict),
    "agents": (str, list), "hooks": (str, list, dict), "mcpServers": (str, list, dict), "lspServers": (str, list, dict),
    "outputStyles": (str, list), "workflows": (str, list), "experimental": dict, "channels": list, "types": str,
}
MARKETPLACE_KEYS = {"$schema": str, "name": str, "owner": dict, "plugins": list, "description": str, "version": str, "metadata": dict,
                    "forceRemoveDeletedPlugins": bool, "allowCrossMarketplaceDependenciesOn": list, "renames": dict}
ENTRY_KEYS = {"name": str, "source": (str, dict), "description": str, "version": str, "category": str, "tags": list, "strict": bool,
              "relevance": dict, "dependencies": list, "engines": dict, "defaultEnabled": bool, "displayName": str, "metadata": dict,
              "author": dict, "homepage": str, "repository": str, "license": str, "keywords": list, "skills": (str, list)}
RESERVED_MARKETPLACES = {"claude-code-marketplace", "claude-code-plugins", "claude-plugins-official", "anthropic-marketplace",
                         "anthropic-plugins", "agent-skills", "anthropic-agent-skills", "life-sciences", "knowledge-work-plugins",
                         "claude-community", "claude-plugins-community", "inline", "builtin", "skills-dir", "synced"}
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")  # each part of a plugin id (plugin@marketplace)


def load(name: str) -> Dict[str, Any]:
    with open(os.path.join(ROOT, ".claude-plugin", name), encoding="utf-8") as f:
        return json.load(f)


def slug_script():
    spec = importlib.util.spec_from_file_location("set_repo_slug", os.path.join(ROOT, "scripts", "set_repo_slug.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


class Manifests(unittest.TestCase):
    def check_types(self, obj: Dict[str, Any], known: Dict[str, Any], where: str) -> None:
        self.assertEqual(sorted(set(obj) - set(known)), [], f"{where}: fields Claude Code doesn't document")
        for k, v in obj.items():
            self.assertIsInstance(v, known[k], f"{where}.{k}")

    def test_plugin_json(self) -> None:
        p = load("plugin.json")
        self.check_types(p, PLUGIN_KEYS, "plugin.json")
        self.assertEqual(p["name"], "cerebellum-cloud")
        self.assertRegex(p["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$")  # kebab-case
        self.assertNotRegex(p["name"], r"(?i)^(claude|anthropic|anthropics|cc-plugin)-|\b(claude|anthropic)\b")
        self.assertEqual(p["version"], c2.__version__, "the plugin's version is c2's: users get the skill of each release")
        self.assertIsInstance(p["author"].get("name"), str)
        self.assertLessEqual(set(p["author"]), {"name", "email", "url"})
        self.assertRegex(p["homepage"], r"^https://")
        self.assertEqual(p["repository"], f"https://github.com/{c2.__repo__}")
        self.assertEqual(p["license"], "MIT")
        self.assertTrue(all(isinstance(k, str) for k in p["keywords"]))
        # the skill loads from the default skills/ folder: nothing points elsewhere, and the folder holds it
        self.assertNotIn("skills", p)
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "skills", "cerebellum-cloud", "SKILL.md")))
        self.assertEqual(os.listdir(os.path.join(ROOT, "skills")), ["cerebellum-cloud"])
        # the plugin root has no other component folders or a root SKILL.md that would change what loads
        for other in ("commands", "agents", "hooks", "bin", "SKILL.md", ".mcp.json", "CLAUDE.md"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, other)), other)

    def test_marketplace_json(self) -> None:
        m = load("marketplace.json")
        self.check_types(m, MARKETPLACE_KEYS, "marketplace.json")
        for k in ("name", "owner", "plugins"):
            self.assertIn(k, m)
        self.assertRegex(m["name"], ID_RE)
        self.assertNotIn("..", m["name"])
        self.assertNotIn(m["name"], RESERVED_MARKETPLACES)
        self.assertNotRegex(m["name"].lower(), r"claude|anthropic|^claudeai-")
        self.assertTrue(m["owner"].get("name"))
        self.assertLessEqual(set(m["owner"]), {"name", "email", "url"})
        self.assertTrue(m.get("description"))
        self.assertEqual(len(m["plugins"]), 1)
        entry = m["plugins"][0]
        self.check_types(entry, ENTRY_KEYS, "plugins[0]")
        self.assertEqual(entry["name"], load("plugin.json")["name"])
        self.assertRegex(entry["name"], ID_RE)
        # a relative source starts with ./ and stays inside the marketplace root: here it is the root itself
        self.assertTrue(entry["source"].startswith("./"))
        self.assertNotIn("..", entry["source"])
        self.assertNotIn("\\", entry["source"])
        root = os.path.normpath(os.path.join(ROOT, entry["source"]))
        self.assertTrue(os.path.isfile(os.path.join(root, ".claude-plugin", "plugin.json")))
        self.assertNotIn("version", entry, "plugin.json holds the version (an entry version only draws a warning)")


class RepoSlug(unittest.TestCase):
    def test_slug_is_defined_once_and_every_copy_agrees(self) -> None:
        script = slug_script()
        self.assertRegex(c2.__repo__, script.SLUG_RE)
        self.assertEqual(script.current(), c2.__repo__)
        found = {}
        patterns = [r"github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?(?=[\s\"')`/#]|$)",
                    r"npx skills add ([A-Za-z0-9-]+/[A-Za-z0-9._-]+)", r"--marketplace ([A-Za-z0-9-]+/[A-Za-z0-9._-]+)",
                    r"marketplace add ([A-Za-z0-9-]+/[A-Za-z0-9._-]+)"]
        skip = {".git", ".ruff_cache", "__pycache__", "dist", "build", ".venv"}
        for folder, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in skip and not d.endswith(".egg-info")]
            for name in files:
                if not name.endswith((".md", ".json", ".toml", ".py", ".txt", ".yml", ".yaml")):
                    continue
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, ROOT)
                if rel.startswith("tests" + os.sep):
                    continue
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                slugs = {s for p in patterns for s in re.findall(p, text)}
                ours = {s for s in slugs if s.split("/")[0].lower().startswith("cerebellum")}
                if c2.__repo__ in text or ours:
                    found[rel] = ours
        for rel, slugs in found.items():
            self.assertLessEqual(slugs, {c2.__repo__}, f"{rel} names another slug for this repository")
            self.assertIn(rel, script.FILES, f"{rel} has the slug but scripts/set_repo_slug.py doesn't rewrite it")
        self.assertIn(os.path.join(".claude-plugin", "plugin.json"), found)

    def test_the_script_rewrites_every_copy(self) -> None:
        script = slug_script()
        tmp = tempfile.mkdtemp(prefix="c2-slug-")
        self.addCleanup(shutil.rmtree, tmp, True)
        for rel in script.FILES:
            os.makedirs(os.path.dirname(os.path.join(tmp, rel)) or tmp, exist_ok=True)
            shutil.copyfile(os.path.join(ROOT, rel), os.path.join(tmp, rel))
        script.ROOT = tmp
        self.assertEqual(script.main(["bad slug"]), 2)
        self.assertEqual(script.main(["example-org/c2-cli"]), 0)
        self.assertEqual(script.current(), "example-org/c2-cli")
        for rel in script.FILES:
            with open(os.path.join(tmp, rel), encoding="utf-8") as f:
                self.assertNotIn(c2.__repo__, f.read(), rel)
        with open(os.path.join(tmp, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["repository"], "https://github.com/example-org/c2-cli")


if __name__ == "__main__":
    unittest.main()
