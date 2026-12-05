# Agent packaging

A note for maintainers: how c2 reaches coding agents beyond the CLI itself, which formats and folders it relies
on, and where each was confirmed. Agent tools change these often, so check the pages below before changing
anything here. Last checked: December 5, 2026.

## The skill

`skills/cerebellum-cloud/SKILL.md` is an Agent Skill: YAML front matter with `name` and `description`, then
Markdown instructions. It is short on purpose and defers to `c2 guide`, which ships inside c2 and matches the
installed version, so the skill doesn't go stale when the CLI changes.

- The format: the name is 1 to 64 lowercase letters, digits and single hyphens and matches its folder; the
  description is at most 1024 characters; `metadata` maps strings to strings; keep `SKILL.md` under 500 lines.
  [Agent Skills specification](https://agentskills.io/specification).
- Claude Code reads `name`, `description` and its own extra fields, ignores unknown ones, and cuts the listed
  description at 1,536 characters. [Claude Code: skills](https://code.claude.com/docs/en/skills).
- `metadata.c2-version` is c2's version. `c2 skill install` uses it to tell its own older copies, which it
  updates, from files it didn't write or that were changed by hand, which it leaves alone. Bump it with
  `__version__`; a test fails until both agree.

Rules the tests enforce (`tests/test_skill_file.py`): the format above, every `c2` command in the skill parses
with c2's own parser and passes its argument checks, no prices, limits, timings or model names, and the copy
packaged in `src/c2/skill/SKILL.md` is byte for byte the same file. Edit `skills/cerebellum-cloud/SKILL.md`,
then copy it over the packaged one.

## The Claude Code plugin

The repository root is also a Claude Code plugin and a one-plugin marketplace:

- `.claude-plugin/plugin.json` names the plugin `cerebellum-cloud`. Its skill loads from the default `skills/`
  folder, so the manifest lists no components. `version` is c2's version (a test keeps them equal): Claude Code
  keeps users on a pinned version until it changes, so plugin users get the skill of each c2 release. Leave
  `version` out of both files instead if the plugin should follow every commit.
  [Plugin manifest reference](https://code.claude.com/docs/en/plugins-reference),
  [Plugin loading reference](https://code.claude.com/docs/en/plugins/loading.md) ("How Claude Code computes the version").
- `.claude-plugin/marketplace.json` is the marketplace `cerebellumlabs` with one entry whose `source` is `./`,
  the repository root. [Marketplace reference](https://code.claude.com/docs/en/plugins/marketplace-reference.md).
- `claude plugin validate .` passes on Claude Code 2.1.337, also with `--strict`, with one warning: there is
  no icon for a directory listing yet. `tests/test_plugin.py` checks the documented fields without Claude Code.

Installing it ([Install and manage plugins](https://code.claude.com/docs/en/plugins/install.md)):

```sh
claude plugin install cerebellum-cloud --marketplace cerebellumlabs/c2   # from a shell, Claude Code 2.1.292 or later
```

In a session: `/plugin install cerebellum-cloud --marketplace cerebellumlabs/c2` (2.1.275 or later), or
`/plugin marketplace add cerebellumlabs/c2` and then `/plugin install cerebellum-cloud@cerebellumlabs`.
Third-party marketplaces don't auto-update by default; `claude plugin update cerebellum-cloud@cerebellumlabs`
updates it. Once the plugin is listed in Anthropic's directory, it can move to the official marketplace.

## The repository slug

`cerebellumlabs/c2` is not final. It is defined once, as `__repo__` in `src/c2/__init__.py`;
`python scripts/set_repo_slug.py OWNER/NAME` rewrites every file that repeats it (the list is in the script),
and `tests/test_plugin.py` fails when a copy disagrees or a new file mentions it without being on that list.
