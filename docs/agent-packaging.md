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
