# Changelog

All notable changes to c2 are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/).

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
