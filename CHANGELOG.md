# Changelog

All notable changes to c2 are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- A Codex plugin (`.codex-plugin/plugin.json`, with the marketplace file `.agents/plugins/marketplace.json`) and a
  Gemini CLI extension (`gemini-extension.json`). Both carry the same skill as the Claude Code plugin, from the one
  copy in `skills/`. The README's "Use it from an agent" has the install commands.
- An icon for directory listings (`assets/`), and links to the docs, support, privacy policy and terms in the
  Claude Code plugin's manifest.

### Changed

- The Claude Code plugin is now the folder `plugins/cerebellum-cloud/`, with its own manifest, icon, README, license
  and a copy of the skill. It was the repository root. Anthropic's plugin directory reads the plugin folder as the
  plugin and takes code files only from Verified organizations, so its validation blocked the root on
  `pyproject.toml`. The install commands are the same, and a person who installs the plugin now gets five files
  instead of the CLI's source.
- The package's Homepage link on PyPI points to the site's front page. It pointed to the console, which sends a
  visitor who isn't signed in to the sign-in page.

### Fixed

- When `aws` or `gcloud` isn't on the PATH, the hint for making links by hand asks for one link per file in a folder
  (`aws s3 presign` and `gcloud storage sign-url` sign one file each, and gcloud refuses a folder), and for S3 links
  that last 2 hours (`--expires-in 7200`; the AWS CLI's default is 1 hour).

## 0.2.2 - 2026-12-08

### Added

- `c2 deploy` and `c2 inspect` take `s3://bucket/path` and `gs://bucket/path`: a folder with the model's files, one
  archive, or one file. c2 makes read-only signed links (12 hours) by running your own `aws` or `gcloud` CLI on
  your machine. It never reads, prints or stores a credential, and never prints a link. The model is named after
  the last part of the path unless `--name` is given. New error code `bucket_error` (the CLI is missing or not
  signed in, or the path holds no files, or more than 64).
- `c2 keys create NAME --show` prints a new inference key once, only to a person at a terminal. With a coding
  agent, in CI, with `--json`, or without a terminal on stdin, stdout and stderr, it is a usage error and no key
  is made. If the key can't be printed, it is revoked.

### Changed

- `c2 guide`, `c2 guide deploy`, `c2 guide auth`, `c2 guide errors` and the skill cover bucket paths and `--show`
  (agents never run `--show`, and never ask for cloud credentials).

## 0.2.1 - 2026-12-08

### Changed

- `c2 guide`, `c2 guide deploy` and the skill tell an agent to ask which model to deploy when the person has not
  named one, and to pick one itself only if the person says to. `acme/receipts-9b` in the examples stands for the
  person's own repo.

## 0.2.0 - 2026-12-08

### Added

- A new look for a person at a terminal. `c2 deploy` shows each step as it happens, with a spinner and a clock,
  a progress bar while the weights copy, and a check mark and the time when a step is done. Results are a
  headline, aligned facts and the commands to run next, in place of `label: value` lines. Lists are tables with a
  colored status. Errors lead with what went wrong. `--help` has color.
- `c2 invoke` writes the answer as it arrives, under a spinner that says whether the model is waking, and shows
  the tokens, cost and time to the first token dimmed below it, apart from the answer.
- Every link c2 prints at a terminal is clickable where the terminal draws links (the endpoint, checkout and
  Hugging Face links as well as the sign-in link).
- `C2_PLAIN=1` gives a person the plain output; `NO_COLOR=1` keeps the layout without color. `TERM=dumb` is plain.

### Changed

- At a terminal, `c2 deploy` stays until the model is ready, as with `--wait`. `--no-wait` returns once the
  deploy has started. Ctrl-C stops watching, never the deploy.
- Nothing changes for agents, pipes, CI and `--json`: the plain lines, the `next:` line, the JSON and the exit
  codes are the same bytes as before. c2 uses the new look only when stdout and stderr are both a terminal and no
  coding agent or CI is detected.

## 0.1.1 - 2026-12-08

### Added

- Sign-in at a terminal opens the approve page in your browser, and still prints the link and the code. Only for a
  person: an agent, CI, a pipe or `--json` never opens a browser, and neither does an SSH session or a machine
  with no desktop. `C2_NO_BROWSER=1` (or `BROWSER=none`) turns it off; `BROWSER` names another browser command.
- The sign-in link is a clickable link in terminals that draw them (iTerm2, VS Code, Ghostty, kitty, WezTerm,
  Alacritty, Windows Terminal, GNOME Terminal and other VTE terminals).

### Changed

- The "Signed in" note no longer ends with "(not shown)".
- The README, `c2 guide` and the skill lead with `pipx install cerebellum-cloud` and `uv tool install
  cerebellum-cloud`. A plain `pip install` outside a virtual environment is refused by the Python that Homebrew,
  Debian and Ubuntu ship (`externally-managed-environment`).

- When an agent's sandbox blocks the network (the connection fails with `PermissionError`, as in Codex's default
  sandbox), `network_error` now says so and asks to allow network access, and c2 no longer retries it.

## 0.1.0 - 2026-12-06

### Added

- Commands: `deploy`, `inspect`, `status`, `invoke`, `env`, `logs`, `usage`, `delete`, `login`, `logout`, `whoami`,
  `link huggingface`, `keys list|create|revoke`, `billing [add]` and `guide`.
- Sign-in by link (the OAuth device flow), with the key saved per API URL. The sign-in block shows the code beside
  the link (the approve page asks for it when opened from another network), and c2 says which account it signed in
  as.
- `C2_API_KEY`, `C2_API_URL`, `C2_CONFIG_DIR` and `C2_DEBUG`.
- Output for agents: `key: value` lines ending with one `next:` line, exit codes 0 to 4, and `--json`.
- One distribution: `pip install cerebellum-cloud`, or `uvx cerebellum-cloud` with nothing installed. It installs
  the command `c2` and the same program as the command `cerebellum-cloud`. The name `c2` on PyPI belongs to another
  project.
- The `cerebellum-cloud` Agent Skill (`skills/cerebellum-cloud/SKILL.md`), `c2 skill install [--project] [--agent NAME]`
  and `c2 skill show`, and a Claude Code plugin and marketplace in `.claude-plugin/`.
