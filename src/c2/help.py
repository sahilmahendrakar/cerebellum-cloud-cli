"""Help text, written by hand to fit one screen (40 lines, 80 columns), each command with one example."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from c2 import __dist__, __version__


@dataclass
class Command:
    usage: str
    summary: str
    example: str
    options: List[Tuple[str, str]] = field(default_factory=list)
    guide: str = ""


COMMANDS: Dict[str, Command] = {
    "deploy": Command(
        "c2 deploy SOURCE... [--name NAME] [--wait] [--request-review] [--timeout MIN]",
        "Inspect a model and start its deploy, then return. Safe to run again:\n"
        "the same source and name find the same model. At a terminal, a person\n"
        "sees the steps until it is ready (--no-wait returns at once).",
        "c2 deploy acme/receipts-9b --wait",
        [("SOURCE", "a Hugging Face repo (acme/receipts-9b, @revision, or its URL),\n"
                    "an s3:// or gs:// path (a folder or one archive; c2 signs links\n"
                    "with your own aws or gcloud CLI), or signed https download links"),
         ("--name NAME", "the model's name (default: the repo's or folder's name;\n"
                         "needed for links)"),
         ("--wait", "stay until the model is ready (see --timeout)"),
         ("--no-wait", "at a terminal: return once the deploy has started"),
         ("--request-review", "submit a model that needs our review (ask the person first)"),
         ("--timeout MIN", "how long --wait stays, in minutes (default 15)")],
        "deploy",
    ),
    "inspect": Command(
        "c2 inspect SOURCE...",
        "What a source is: engine, weights, size, price, and whether it deploys.\nDeploys nothing.",
        "c2 inspect acme/receipts-9b-GGUF",
        [("SOURCE", "as for c2 deploy")],
        "deploy",
    ),
    "status": Command(
        "c2 status [MODEL] [--wait] [--timeout MIN]",
        "One model's status and endpoint, or every model and the balance.",
        "c2 status receipts-9b --wait",
        [("--wait", "stay until the model stops moving (ready, failed, ...)"),
         ("--timeout MIN", "how long --wait stays, in minutes (default 15)")],
        "deploy",
    ),
    "invoke": Command(
        'c2 invoke MODEL "PROMPT" [--system TEXT] [--max-tokens N]',
        "Send one test request and print the answer, tokens, cost and time to the\nfirst token.",
        'c2 invoke receipts-9b "Say hello"',
        [("PROMPT", "the user message; - reads it from stdin"),
         ("--system TEXT", "a system message"),
         ("--max-tokens N", "the longest answer, in tokens (default 256)")],
        "call",
    ),
    "env": Command(
        "c2 env MODEL [--write FILE] [--new-key]",
        "The endpoint and model name. With --write, also put them and an inference\n"
        "key in a dotenv file, without showing the key. A key already in the file\nis kept. "
        "In a git repository FILE is added to .gitignore first; if git\nwould still commit it, "
        "no key is made (file_not_ignored).",
        "c2 env receipts-9b --write .env",
        [("--write FILE", "set CEREBELLUM_API_KEY, _BASE_URL and _MODEL in FILE"),
         ("--new-key", "make a new key even if FILE already has one")],
        "call",
    ),
    "logs": Command(
        "c2 logs MODEL [--errors] [--limit N]",
        "Recent requests to a model: time, status, tokens, latency, error code.\nNever prompts or answers. "
        "After failures, hint: says what the most frequent\nerror means (its c2 guide errors entry).",
        "c2 logs receipts-9b --errors",
        [("--errors", "only failed requests"), ("--limit N", "how many, 1 to 200 (default 20)")],
        "call",
    ),
    "usage": Command(
        "c2 usage [--days N]",
        "Requests, tokens and spend per model, and the balance.",
        "c2 usage --days 30",
        [("--days N", "how many days, today included, 1 to 90 (default 7)")],
        "call",
    ),
    "delete": Command(
        "c2 delete MODEL --yes",
        "Delete a model and its endpoint, permanently. Without --yes it deletes\nnothing (exit 2).",
        "c2 delete receipts-9b --yes",
        [("--yes", "really delete")],
        "deploy",
    ),
    "login": Command("c2 login", "Sign in by link (any command does this when it needs to).", "c2 login", [], "auth"),
    "logout": Command("c2 logout", "Revoke the saved key and remove it from this machine.", "c2 logout", [], "auth"),
    "whoami": Command("c2 whoami", "The account, balance, key kind and expiry, and the Hugging Face link.", "c2 whoami", [], "auth"),
    "link": Command(
        "c2 link huggingface",
        "A link for a person to connect Hugging Face, so private and gated repos\ndeploy. (c2 link hf works too.)",
        "c2 link huggingface",
        [],
        "deploy",
    ),
    "keys": Command(
        "c2 keys list | c2 keys create NAME (--write FILE | --show) | c2 keys revoke ID",
        "Inference keys for apps. --write puts a new key into FILE as\nCEREBELLUM_API_KEY without showing it; "
        "in a git repository FILE is added\nto .gitignore first. --show prints it once, only to a person at a\n"
        "terminal: never to agents, pipes, CI or --json.",
        "c2 keys create production --write .env.production",
        [("list", "every key: id, name, kind, created, last used, expiry"),
         ("create NAME --write FILE", "a new inference key, written to FILE"),
         ("create NAME --show", "a new inference key, shown once at a terminal"),
         ("revoke ID", "revoke an inference key (ids from c2 keys list)")],
        "auth",
    ),
    "billing": Command(
        "c2 billing | c2 billing add AMOUNT",
        "The balance, or a checkout link for a person to add AMOUNT dollars.",
        "c2 billing add 25",
        [("add AMOUNT", "whole US dollars; nothing is charged until the person pays")],
        "errors",
    ),
    "skill": Command(
        "c2 skill install [--project] [--agent NAME]... | c2 skill show",
        "The cerebellum-cloud skill tells coding agents when and how to use c2.\n"
        "install writes it for each agent found on this machine; running it again\n"
        "updates it. It never replaces a file it didn't write. show prints it.",
        "c2 skill install",
        [("install", "for your user (~/.claude/skills, ~/.agents/skills, ...)"),
         ("--project", "into this project instead (.claude/skills, .agents/skills)"),
         ("--agent NAME", "only this agent; repeat for more: claude-code, codex,\n"
                          "cursor, gemini-cli, opencode, github-copilot, amp, cline"),
         ("show", "print the skill")],
        "",
    ),
    "guide": Command(
        "c2 guide [deploy|call|errors|auth]",
        "The playbook for agents, for this version of c2.",
        "c2 guide call",
        [],
        "",
    ),
}


def top() -> str:
    return f"""c2 {__version__}: deploy fine-tuned models on Cerebellum Cloud and call them.

Examples
  c2 deploy acme/receipts-9b          inspect a Hugging Face repo and deploy it
  c2 status receipts-9b --wait        stay until it is ready
  c2 env receipts-9b --write .env     wire it into an app (the key isn't shown)

Commands
  deploy SOURCE... [--name N] [--wait]   inspect and deploy; safe to run again
  inspect SOURCE...                      what a source is, its size and price
  status [MODEL] [--wait]                one model, or all models and balance
  invoke MODEL "PROMPT"                  one test request: answer, tokens, cost
  env MODEL [--write FILE]               endpoint, model and a key into a file
  logs MODEL [--errors] [--limit N]      recent requests (never their text)
  usage [--days N]                       requests, tokens and spend per model
  delete MODEL --yes                     delete a model
  login | logout | whoami                sign in by link, sign out, show account
  link huggingface                       connect Hugging Face for private repos
  keys list | create NAME | revoke ID    inference keys for apps
  billing [add AMOUNT]                   balance, or a checkout link
  guide [deploy|call|errors|auth]        the playbook for agents
  skill install [--project] | show       c2 as a skill for coding agents

Options: --json (one JSON object), --version, -h/--help (also per command)
Environment: C2_API_KEY, C2_API_URL, C2_CONFIG_DIR, C2_DEBUG=1,
             C2_NO_BROWSER=1, C2_PLAIN=1, NO_COLOR=1

Exit codes: 0 done, 1 failed, 2 wrong usage, 3 needs a person,
            4 not finished when the wait ended
Agents, pipes and CI get plain lines that end with one next: line.
Running a command again is safe.
With nothing installed, run it as: uvx {__dist__} COMMAND"""


def command(name: str) -> str:
    c = COMMANDS[name]
    lines = [f"usage: {c.usage}", "", c.summary, "", "Example", f"  {c.example}"]
    if c.options:
        lines += ["", "Options"]
        width = max(len(o) for o, _ in c.options)
        for opt, text in c.options:
            parts = text.split("\n")
            lines.append(f"  {opt.ljust(width)}  {parts[0]}")
            lines += [f"  {' ' * width}  {p}" for p in parts[1:]]
    lines += ["", "Global: --json prints one JSON object."]
    return "\n".join(lines)
