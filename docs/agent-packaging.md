# Agent packaging

A note for maintainers: how c2 reaches coding agents beyond the CLI itself, which formats and folders it relies
on, and where each was confirmed. Agent tools change these often, so check the pages below before changing
anything here. Last checked: December 8, 2026.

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

skills.sh has no submission: a skill appears on it from the anonymous install counts the skills CLI sends, once
people run `npx skills add` on the repository ([FAQ](https://skills.sh/docs/faq)). `DISABLE_TELEMETRY=1` or
`DO_NOT_TRACK=1` turns the count off, which is how to try an install without listing anything:
`DISABLE_TELEMETRY=1 npx skills add . --list` in a checkout prints the one skill it finds.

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
- `icon`, `documentationUrl`, `supportUrl`, `privacyPolicyUrl` and `termsOfServiceUrl` are read only by Anthropic's
  directory listing; Claude Code ignores them. `icon` is a path inside the plugin (`./assets/logo.png`).
  [Plugins reference, "Directory listing fields"](https://code.claude.com/docs/en/plugins-reference).
- `claude plugin validate . --strict` passes on Claude Code 2.1.340 with nothing to report. `tests/test_plugin.py`
  checks the documented fields without Claude Code.

Installing it ([Install and manage plugins](https://code.claude.com/docs/en/plugins/install.md)):

```sh
claude plugin install cerebellum-cloud --marketplace sahilmahendrakar/cerebellum-cloud-cli   # from a shell, Claude Code 2.1.292 or later
```

In a session: `/plugin install cerebellum-cloud --marketplace sahilmahendrakar/cerebellum-cloud-cli` (2.1.275 or later), or
`/plugin marketplace add sahilmahendrakar/cerebellum-cloud-cli` and then `/plugin install cerebellum-cloud@cerebellumlabs`.
Third-party marketplaces don't auto-update by default; `claude plugin update cerebellum-cloud@cerebellumlabs`
updates it.

Anthropic's directory takes plugins through the developer portal at claude.ai/directory/manage ("Submit new",
"Plugin bundle", then the repository), not by pull request: `claude-plugins-official` is being reduced to
Anthropic's own plugins. The portal's Validate button runs checks that `claude plugin validate` does not.
[Submit your plugin](https://claude.com/docs/plugins/submit),
[pre-submission checklist](https://claude.com/docs/plugins/pre-submission-checklist). What that checklist means
here, because the plugin folder is the repository root, so every file in the repository is in the plugin:

- No `.DS_Store`, symbolic links, submodules or Git LFS files, and no `export-ignore`, `export-subst` or `filter`
  in `.gitattributes` (validation stops on those).
- Files other than images and fonts stay under 256 KiB, and the repository under 512 files; other binary files
  (`.ico`, `.pdf`, `.zip`) are held for a reviewer.
- The README shows bundled images with Markdown image syntax only.
- No hook, MCP server or `!` line runs a package launcher. The skill tells the agent it may run
  `uvx cerebellum-cloud`; if the portal reports that as an unpinned launcher, that finding decides what to change.

## The Codex plugin

The repository root is also a Codex plugin and its marketplace, with no second copy of the skill:

- `.codex-plugin/plugin.json` is the Codex-format manifest. `"skills": "./skills/"` points at the same folder the
  Claude Code plugin loads. `interface` holds the listing: `displayName` and `shortDescription` are at most 30
  characters each for a public submission, up to three `defaultPrompt` entries of at most 128 characters, and
  `composerIcon` and `logo` are square PNGs in `assets/`. `version` is c2's version, as in the Claude Code plugin.
  [Field reference and limits](https://developers.openai.com/plugins/deploy/submission#automatically-provide-submission-and-review-information).
- There is no root `plugin.json`. Codex would read one as a portable manifest, and then ignore
  `.codex-plugin/plugin.json` if it held `extensions.com.openai`.
  [Package your plugin](https://developers.openai.com/codex/plugins/build).
- `.agents/plugins/marketplace.json` is the marketplace `cerebellumlabs` (the same name as the Claude Code one, so
  the plugin is `cerebellum-cloud@cerebellumlabs` in both tools) with one entry whose source is the local path
  `./`. Codex also reads `.claude-plugin/marketplace.json` as a "legacy-compatible marketplace"; when both exist it
  uses this one.

Installing it:

```sh
codex plugin marketplace add sahilmahendrakar/cerebellum-cloud-cli
codex plugin add cerebellum-cloud@cerebellumlabs
```

In a session, `/plugins` lists it once the marketplace is added. Tested on Codex 0.174.0 with `CODEX_HOME` set to
an empty folder: `codex plugin marketplace add <checkout>`, `codex plugin add cerebellum-cloud@cerebellumlabs`,
`codex plugin list --json` (version and `installed: true`), and `codex debug prompt-input "hi"`, whose output lists
the skill as `cerebellum-cloud:cerebellum-cloud` without calling a model. There is no `codex plugin validate`.

The public directory (ChatGPT and Codex share it) takes a ZIP uploaded at platform.openai.com/plugins by a
verified developer, not a pull request. `python scripts/codex_zip.py` builds that ZIP in `dist/`: the manifest,
`skills/`, the icons the manifest names and the license. A plugin with only skills needs no MCP review, test cases
or demo recording.

## The Gemini CLI extension

`gemini-extension.json` at the repository root makes the repository a Gemini CLI extension: `name`, `version`
(c2's version) and `description`. Gemini CLI loads `skills/<name>/SKILL.md` from an extension by itself, so the
manifest lists nothing. There is no `GEMINI.md` on purpose: Gemini CLI would put it in every session's context,
and the skill is loaded only when it is needed.
[Extension reference](https://geminicli.com/docs/extensions/reference/).

```sh
gemini extensions install https://github.com/sahilmahendrakar/cerebellum-cloud-cli
```

Installing copies the whole repository, and `gemini extensions update cerebellum-cloud` follows the default
branch. Tested on Gemini CLI 0.73.0 with `HOME` set to an empty folder: `gemini extensions validate <checkout>`,
`gemini extensions install <checkout> --consent`, `gemini extensions list` (shows the skill under "Agent skills")
and `gemini skills list --all`.

The gallery at geminicli.com/extensions lists a public repository by itself once it has the GitHub topic
`gemini-cli-extension` and `gemini-extension.json` at its root; a crawler reads tagged repositories daily.
[Releasing extensions](https://geminicli.com/docs/extensions/releasing/). Since June 2026 the docs say that
Antigravity CLI replaced Gemini CLI for people on the free tier and Google One, so fewer people can use this.

`tests/test_agent_manifests.py` checks the three manifests, the marketplace file and the icons without any of
the tools installed.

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
