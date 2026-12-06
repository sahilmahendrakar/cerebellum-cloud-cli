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

## Where c2 skill install writes it

`c2 skill install` writes `<folder>/cerebellum-cloud/SKILL.md` under the home folder, or with `--project` under
the top of the current git repository (or the current folder outside one). It supports only agents whose
folders are documented, and agents that read the same folder share one copy:

| Agent | Folder (user and project) | Found by | Documentation |
| --- | --- | --- | --- |
| Claude Code | `.claude/skills` | `~/.claude`, `claude`, `CLAUDECODE` | [code.claude.com/docs/en/skills](https://code.claude.com/docs/en/skills) |
| Codex | `.agents/skills` | `~/.codex` or `CODEX_HOME`, `codex` | [developers.openai.com/codex/skills](https://developers.openai.com/codex/skills) (now learn.chatgpt.com/docs/build-skills) |
| Cursor | `.agents/skills` | `~/.cursor`, `cursor`, `cursor-agent` | [cursor.com/docs/skills](https://cursor.com/docs/skills) (redirected to docs.grok.com when checked) |
| Gemini CLI | `.agents/skills` (the documented alias of `.gemini/skills`) | `~/.gemini`, `gemini` | [geminicli.com/docs/cli/skills](https://geminicli.com/docs/cli/skills/) |
| OpenCode | `.agents/skills` | `~/.config/opencode`, `opencode` | [opencode.ai/docs/skills](https://opencode.ai/docs/skills/) |
| GitHub Copilot | `.agents/skills` | `~/.copilot`, `copilot` | [docs.github.com: add skills](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills) |
| Amp | `.agents/skills` | `~/.config/amp`, `amp` | [ampcode.com/docs/customize/skills](https://ampcode.com/docs/customize/skills) |
| Cline | `.cline/skills` | `~/.cline`, `cline` | [docs.cline.bot/features/skills](https://docs.cline.bot/features/skills) |

Aider, Augment and Replit, which c2 recognizes as agents, are reported as not supported: no documentation c2
checked gives them a skill folder. To add an agent, add a row to `AGENTS` in `src/c2/commands/skill.py`, with
the page that confirms its folder.

c2 never writes through a symlink. `npx skills add` links each agent's folder to one copy, so after it, `c2 skill
install` reports those folders as `skipped` and leaves them to that tool.

## npx skills

[The skills CLI](https://github.com/vercel-labs/skills) installs from a GitHub `owner/repo`
(`npx skills add sahilmahendrakar/cerebellum-cloud-cli -g` for every project, without `-g` for the current one). It finds skills in a
repository's `skills/` folder and in the skills a `.claude-plugin/` manifest declares
([creating skills](https://github.com/vercel-labs/skills/blob/main/docs/creating-skills.md)), so this repository
needs no extra file for it. Its agent folders are in
[docs/agents.md](https://github.com/vercel-labs/skills/blob/main/docs/agents.md).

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
claude plugin install cerebellum-cloud --marketplace sahilmahendrakar/cerebellum-cloud-cli   # from a shell, Claude Code 2.1.292 or later
```

In a session: `/plugin install cerebellum-cloud --marketplace sahilmahendrakar/cerebellum-cloud-cli` (2.1.275 or later), or
`/plugin marketplace add sahilmahendrakar/cerebellum-cloud-cli` and then `/plugin install cerebellum-cloud@cerebellumlabs`.
Third-party marketplaces don't auto-update by default; `claude plugin update cerebellum-cloud@cerebellumlabs`
updates it. Once the plugin is listed in Anthropic's directory, it can move to the official marketplace.

## The repository slug

The repository is `sahilmahendrakar/cerebellum-cloud-cli`. The slug is defined once, as `__repo__` in `src/c2/__init__.py`;
`python scripts/set_repo_slug.py OWNER/NAME` rewrites every file that repeats it (the list is in the script),
and `tests/test_plugin.py` fails when a copy disagrees or a new file mentions it without being on that list.

## The package name

c2 is published on PyPI as `cerebellum-cloud`: the name `c2` there belongs to another project, so `pip install`
or `uvx` with that name would run someone else's code. The distribution installs the command `c2` and the same
program under the distribution's name, which is what `uvx cerebellum-cloud` runs. The import package stays `c2`
(`python -m c2`), and the skill and the plugin keep their own name, `cerebellum-cloud`.

The name is defined once, as `__dist__` in `src/c2/__init__.py`; the code reads it from there (`c2 --version`,
the help, the guide, and the `next:` lines when c2 runs from uvx). `python scripts/set_dist_name.py NAME` rewrites
every file that repeats it (the list is in the script). `tests/test_dist_name.py` fails when a copy disagrees, when
a new file names the distribution without being on that list, and when any file tells someone to install or run
`c2` from PyPI.
