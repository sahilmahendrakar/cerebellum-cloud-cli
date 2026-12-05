# Security

## Report a vulnerability by email

Write to founders@cerebellumlabs.ai with what you found, how to reproduce it, and the c2 version (`c2 --version`).
Please don't open a public issue for a security problem.

## What c2 does with keys

- Keys are never printed, in text or `--json` output, in errors, or with `C2_DEBUG=1`. Anything that looks like a
  Cerebellum key (`cb_..._...`) or a bearer token is removed from output before it is written.
- No flag takes a key, so a key never lands in a command line or shell history. Keys come from sign-in or from
  `C2_API_KEY`.
- The sign-in key is saved in `credentials.json` in the config folder, created with mode 0600 in a 0700 folder
  and written atomically. A symlinked credentials file is refused. On Windows the file relies on the user
  profile's permissions.
- A saved key is tied to the exact API URL it came from and is only sent to that origin. `C2_API_URL` must be https
  (plain http only for localhost), and c2 never follows redirects, so a key is never sent to another host.
- Inference keys for apps are written into a dotenv file and never shown. c2 refuses to write a key into a file
  that git tracks or into a symlink. Inside a git repository, the file is added to the root `.gitignore` before
  any key is made, and if git still wouldn't ignore it, no key is made (`file_not_ignored`).
- Text from outside (model answers, repo notes, engine errors) has terminal escapes and control characters removed
  before it is printed, so it can't forge a line c2 writes.

## Supported versions

Security fixes go into the latest release.
