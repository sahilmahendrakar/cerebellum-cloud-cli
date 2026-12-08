"""The c2 command line: parse, run one command, print one result, exit with the contract's code."""

from __future__ import annotations

import argparse
import os
import re
import sys
import traceback
from importlib import resources
from typing import Any, List, NoReturn, Optional, Sequence, Tuple

from c2 import __dist__, __version__, bucket, ui
from c2 import help as helptext
from c2.config import ConfigError
from c2.context import Ctx, make_printer, why_not_a_person
from c2.credentials import UnsafeDir
from c2.http import ApiError, NetError
from c2.nextstep import SLUG_RE, UUID_RE
from c2.output import USAGE, Exit, Printer, Result, fail
from c2.source import Source, SourceError
from c2.source import parse as parse_source
from c2.text import clean

TOPICS = ("deploy", "call", "errors", "auth")
MAX_PROMPT_IN_NEXT = 200


class UsageError(Exception):
    def __init__(self, command: Optional[str], message: str, next: Optional[List[Any]] = None):
        self.command = command
        self.message = message
        self.next = next  # instead of COMMAND --help
        super().__init__(message)


class HelpRequested(Exception):
    def __init__(self, command: Optional[str]):
        self.command = command
        super().__init__(command or "")


class Parser(argparse.ArgumentParser):
    """argparse that never prints or exits by itself: wrong usage becomes a UsageError for this command."""

    def __init__(self, *args: Any, command: Optional[str] = None, **kwargs: Any):
        kwargs.setdefault("add_help", False)
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)
        self.command = command

    def error(self, message: str) -> NoReturn:
        raise UsageError(self.command, message)


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    p.add_argument("-h", "--help", action="store_true", default=argparse.SUPPRESS)


def build() -> Parser:
    root = Parser(prog="c2")
    _common(root)
    root.add_argument("--version", action="store_true", default=False)
    sub = root.add_subparsers(dest="command", parser_class=Parser)

    def cmd(name: str, *aliases: str) -> Parser:
        p = sub.add_parser(name, aliases=list(aliases), command=name)
        _common(p)
        return p

    p = cmd("deploy")
    p.add_argument("source", nargs="*")
    p.add_argument("--name")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--no-wait", action="store_true")
    p.add_argument("--request-review", action="store_true")
    p.add_argument("--timeout", type=_minutes)
    p = cmd("inspect")
    p.add_argument("source", nargs="*")
    p = cmd("status")
    p.add_argument("model", nargs="?")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--timeout", type=_minutes)
    p = cmd("invoke")
    p.add_argument("model", nargs="?")
    p.add_argument("prompt", nargs="?")
    p.add_argument("--system")
    p.add_argument("--max-tokens", type=_count(1, 32768), default=256)
    p = cmd("env")
    p.add_argument("model", nargs="?")
    p.add_argument("--write")
    p.add_argument("--new-key", action="store_true")
    p = cmd("logs")
    p.add_argument("model", nargs="?")
    p.add_argument("--errors", action="store_true")
    p.add_argument("--limit", type=_count(1, 200), default=20)
    p = cmd("usage")
    p.add_argument("--days", type=_count(1, 90), default=7)
    p = cmd("delete")
    p.add_argument("model", nargs="?")
    p.add_argument("--yes", action="store_true")
    for name in ("login", "logout", "whoami"):
        cmd(name)
    p = cmd("link")
    p.add_argument("target", nargs="?")
    p = cmd("keys")
    p.add_argument("action", nargs="?")
    p.add_argument("arg", nargs="?")
    p.add_argument("--write")
    p.add_argument("--show", action="store_true")
    p = cmd("billing")
    p.add_argument("action", nargs="?")
    p.add_argument("amount", nargs="?")
    p = cmd("guide")
    p.add_argument("topic", nargs="?")
    p = cmd("skill")
    p.add_argument("action", nargs="?")
    p.add_argument("--project", action="store_true")
    p.add_argument("--agent", action="append", default=[])
    return root


def _minutes(v: str) -> float:
    try:
        x = float(v)
    except ValueError:
        raise argparse.ArgumentTypeError("--timeout takes minutes, such as 15") from None
    if not (0 < x <= 24 * 60):
        raise argparse.ArgumentTypeError("--timeout takes minutes, from more than 0 to 1440")
    return x


def _count(lo: int, hi: int):
    def parse(v: str) -> int:
        if not re.fullmatch(r"\d+", v.strip()) or not (lo <= int(v) <= hi):
            raise argparse.ArgumentTypeError(f"must be a whole number from {lo} to {hi}")
        return int(v)

    return parse


# ------------------------------------------------------------------------------------------------ checks


def _model(args: argparse.Namespace, command: str) -> str:
    name = args.model
    if not name:
        raise UsageError(command, "MODEL is required.")
    if not SLUG_RE.match(name):
        raise UsageError(command, f"{clean(name, 80)} isn't a model name: 1 to 63 lowercase letters, digits, dots, dashes or underscores.")
    return name


def _source(args: argparse.Namespace, command: str) -> Source:
    try:
        return parse_source(list(args.source))
    except SourceError as e:
        raise UsageError(command, str(e)) from None


AGAIN = "Run the same command again."
# For a person at a terminal: what the spinner says while a command's first call is out, and the commands whose
# result needs no next step offered (lists and reads; an error always offers one).
SPIN = {"env": "Loading", "logs": "Loading requests", "usage": "Loading usage", "whoami": "Loading", "keys": "Loading",
        "billing": "Loading", "link": "Loading", "logout": "Signing out"}
QUIET = ("logs", "usage", "whoami", "keys", "billing", "logout", "delete")


def self_cmd(command: str, args: argparse.Namespace, src: Optional[Source]) -> Tuple[List[Any], bool]:
    """The command as the user ran it, rebuilt from what was parsed, and whether it can be printed as is.

    It can't when it holds signed download links, a prompt that is long, many lines or read from stdin, or a
    system message like that: those are never echoed. Then the command returned is a safe one to run instead
    (``c2 status MODEL``), and the caller says "Run the same command again." in words.
    """
    out: List[Any] = [command]
    if command in ("deploy", "inspect") and src is not None:
        if src.links:
            return (["status", args.name] if command == "deploy" and args.name else ["status"]), False
        out += [src.shown]
        if command == "deploy":
            out += ["--name", args.name] if args.name else []
            out += ["--wait"] if args.wait else []
            out += ["--request-review"] if args.request_review else []
            out += ["--timeout", _fmt_min(args.timeout)] if args.timeout else []
    elif command == "status":
        out += [args.model] if args.model else []
        out += ["--wait"] if args.wait else []
        out += ["--timeout", _fmt_min(args.timeout)] if args.timeout else []
    elif command == "invoke":
        if not (_echoable(args.prompt) and (args.system is None or _echoable(args.system))) or getattr(args, "prompt_from_stdin", False):
            return ["status", args.model], False
        out += [args.model, args.prompt]
        out += ["--system", args.system] if args.system is not None else []
        out += ["--max-tokens", str(args.max_tokens)] if args.max_tokens != 256 else []
    elif command == "env":
        out += [args.model] + (["--write", args.write] if args.write else []) + (["--new-key"] if args.new_key else [])
    elif command == "logs":
        out += [args.model] + (["--errors"] if args.errors else []) + (["--limit", str(args.limit)] if args.limit != 20 else [])
    elif command == "usage":
        out += ["--days", str(args.days)] if args.days != 7 else []
    elif command == "delete":
        out += [args.model] + (["--yes"] if args.yes else [])
    elif command == "link":
        out += ["huggingface"]
    elif command == "keys":
        out += [x for x in (args.action, args.arg) if x] + (["--write", args.write] if args.write else [])
        out += ["--show"] if args.show else []
    elif command == "billing":
        out += [x for x in (args.action, args.amount) if x]
    elif command == "skill":
        out += [args.action] if args.action else []
        out += (["--project"] if args.project else []) + [x for n in args.agent for x in ("--agent", n)]
    return out, True


def _echoable(text: Optional[str]) -> bool:
    return text is not None and len(text) <= MAX_PROMPT_IN_NEXT and "\n" not in text and "\r" not in text


def _fmt_min(x: float) -> str:
    return str(int(x)) if x == int(x) else str(x)


# ------------------------------------------------------------------------------------------------ running


def guide(topic: Optional[str], printer: Printer) -> Result:
    name = topic or "overview"
    text = resources.files("c2").joinpath("guide", f"{name}.txt").read_text(encoding="utf-8")
    text = text.replace("{version}", __version__).replace("{dist}", __dist__).rstrip("\n")
    r = Result(status="done", data={"topic": name, "text": text})
    order = ["overview", "deploy", "call", "errors", "auth"]
    # the pages in order, then out of the guide: the last page doesn't lead back to the first
    r.next = ["guide", order[order.index(name) + 1]] if name != order[-1] else ["status"]
    if printer.fancy:
        r.human.update(text=text, quiet=True)
    elif not printer.json_mode:
        r.lines = []
        # the guide is c2's own text; its example lines are indented, so none can be taken for a next: line
        printer._write(printer.out, text + "\n\n")
    return r


def _skill(a: argparse.Namespace, env: Any, printer: Printer) -> Result:
    """c2 skill install | show. Needs no API and no sign-in."""
    from c2.commands import skill

    if a.action == "show":
        text = skill.text().rstrip("\n")
        r = Result(status="done", data={"skill": skill.NAME, "version": __version__, "text": text}, next=["skill", "install"])
        if printer.fancy:
            r.human.update(text=text, quiet=True)
        elif not printer.json_mode:
            r.lines = []
            printer._write(printer.out, text + "\n\n")  # c2's own text, like the guide
        return r
    try:
        return skill.install(env, os.getcwd(), a.project, a.agent)
    except skill.NoAgent as e:
        raise UsageError("skill", str(e)) from None


def run(ctx_args: argparse.Namespace, env: Any, printer: Printer) -> Result:
    command = ctx_args.command
    a = ctx_args
    src: Optional[Source] = None
    watch = False
    if command in ("deploy", "inspect"):
        src = _source(a, command)
        if command == "deploy":
            if a.name and not SLUG_RE.match(a.name):
                raise UsageError(command, "--name must be 1 to 63 lowercase letters, digits, dots, dashes or underscores, "
                                          "starting and ending with a letter or digit.")
            if src.links and not a.name:
                raise UsageError(command, "Download links need --name: a name can't be made from links.")
            if src.path is not None and not a.name:
                # the folder's or the archive's own name, as a repo's name is for a repo
                a.name = bucket.default_name(src.path)
                if not a.name:
                    raise UsageError(command, f"Add --name: a model name can't be made from the last part of {src.shown}.")
            if a.wait and a.no_wait:
                raise UsageError(command, "Use --wait or --no-wait, not both.")
            # a person at a terminal watches the deploy; Ctrl-C stops watching, not the deploy
            watch = printer.fancy and not a.no_wait and not a.request_review
            if a.timeout and not (a.wait or watch):
                raise UsageError(command, "--timeout goes with --wait.")
    if command == "status" and a.model:
        _model(a, command)
    if command == "status" and a.timeout and not a.wait:
        raise UsageError(command, "--timeout goes with --wait.")
    if command == "status" and a.wait and not a.model:
        raise UsageError(command, "--wait needs a MODEL.")
    if command in ("invoke", "env", "logs", "delete"):
        _model(a, command)
    if command == "delete" and not a.yes:
        # never prints the delete itself as the next step: deleting is the person's call, made by typing --yes
        raise UsageError(command, f"Deleting {a.model} is permanent. Add --yes to delete it.", next=["status", a.model])
    if command == "invoke":
        if a.prompt is None:
            raise UsageError(command, 'PROMPT is required (use - to read it from stdin).')
        if a.prompt == "-":
            a.prompt = sys.stdin.read()
            a.prompt_from_stdin = True
        if not a.prompt.strip():
            raise UsageError(command, "PROMPT is empty.")
    if command == "link" and (a.target or "").lower() not in ("huggingface", "hf"):
        raise UsageError(command, "c2 link takes huggingface (or hf).")
    if command == "keys":
        _check_keys(a, env, printer.json_mode)
    amount = 0
    if command == "billing":
        if a.action is None and a.amount is None:
            pass
        elif a.action != "add" or a.amount is None or not re.fullmatch(r"\d{1,6}", a.amount or "") or int(a.amount) < 1:
            raise UsageError(command, "c2 billing add takes a whole number of US dollars, such as 25.")
        else:
            amount = int(a.amount)
    if command == "guide":
        if a.topic and a.topic not in TOPICS:
            raise UsageError(command, f"Topics: {', '.join(TOPICS)}.")
        return guide(a.topic, printer)
    if command == "skill":
        from c2.commands import skill

        if a.action not in ("install", "show") or (a.action == "show" and (a.project or a.agent)):
            raise UsageError(command, "Use c2 skill install [--project] [--agent NAME]..., or c2 skill show.")
        if a.action == "install":
            try:
                skill.resolve(a.agent)
            except skill.UnknownAgent as e:
                raise UsageError(command, str(e)) from None
        return _skill(a, env, printer)

    wait = bool(getattr(a, "wait", False)) or watch
    minutes = getattr(a, "timeout", None) or 15.0
    budget = minutes * 60 + 60 if wait else None
    again, echoable = self_cmd(command, a, src)
    ctx = Ctx(env, printer, again, budget_s=budget, source=src.shown if src and not src.links else None,
              model=getattr(a, "model", None) or (getattr(a, "name", None) if command == "deploy" else None))

    if command in SPIN:
        printer.spin(SPIN[command])
    try:
        try:
            result = _dispatch(ctx, command, a, src, minutes, amount, wait)
        except ApiError as e:
            raise ctx.api_failure(e) from None
        except NetError as e:
            raise ctx.net_failure(e) from None
        except KeyboardInterrupt:
            raise fail("interrupted", "Stopped. Running the same command again is safe.", next=list(ctx.self_cmd)) from None
    except Exit as e:
        if not echoable:
            _say_again(e.result, ctx.self_cmd)
        raise
    if not echoable:
        _say_again(result, ctx.self_cmd)
    if command in QUIET:
        result.human.setdefault("quiet", True)
    return result


def _sign_bucket(ctx: Ctx, src: Source) -> None:
    """An s3:// or gs:// source: its signed links are made now, by the person's own AWS CLI or gcloud (c2.bucket).

    The links replace ``src.value`` for the request and are never printed; the path stays what c2 shows.
    """
    p = src.path
    assert p is not None
    what = f"Signing links for {p.shown} with {bucket.TOOLS[p.scheme][1]}"
    if ctx.printer.fancy:
        ctx.printer.spin(what, delay=0)
    else:
        ctx.printer.progress(what)
    try:
        got = bucket.resolve(p, ctx.env, budget_s=max(8.0, min(25.0, ctx.budget.remaining() - 25)))
    except bucket.BucketError as e:
        again = list(ctx.self_cmd) if e.reason in ("tool_failed", "cannot_sign") else ["guide", "deploy"]
        raise fail("bucket_error", e.message, hint=e.hint, next=again, reason=e.reason) from None
    finally:
        ctx.printer.unspin()
    src.value = got.links
    if got.nested:
        ctx.printer.note(f"{got.nested} file{'s' if got.nested != 1 else ''} in sub-folders of {p.shown} "
                         f"{'were' if got.nested != 1 else 'was'} left out: c2 reads the files directly in the folder.")


def _say_again(r: Result, safe: List[Any]) -> None:
    """The command holds signed links or a long prompt, so next: is a safe stand-in: say in words to run it again."""
    if r.next is not None and list(r.next) == list(safe) and r.exit != 0:
        r.add("again", f"{AGAIN} (It isn't printed here: it holds signed links or a long prompt.)")
        r.data["again"] = AGAIN


def _dispatch(ctx: Ctx, command: str, a: argparse.Namespace, src: Optional[Source], minutes: float, amount: int,
              wait: bool) -> Result:
    from c2 import auth
    from c2.commands import account, invoke, models
    from c2.commands import env as envcmd

    if command in ("deploy", "inspect") and src is not None and src.path is not None:
        _sign_bucket(ctx, src)
    if command == "deploy":
        assert src is not None
        return models.deploy(ctx, src, a.name, wait, a.request_review, minutes)
    if command == "inspect":
        assert src is not None
        return models.inspect(ctx, src)
    if command == "status":
        return models.status(ctx, a.model, a.wait, minutes)
    if command == "invoke":
        return invoke.invoke(ctx, a.model, a.prompt, a.system, a.max_tokens)
    if command == "env":
        return envcmd.env(ctx, a.model, a.write, a.new_key)
    if command == "logs":
        return account.logs(ctx, a.model, a.errors, a.limit)
    if command == "usage":
        return account.usage(ctx, a.days)
    if command == "delete":
        return models.delete(ctx, a.model)
    if command == "login":
        return auth.login(ctx)
    if command == "logout":
        return auth.logout(ctx)
    if command == "whoami":
        return account.whoami(ctx)
    if command == "link":
        return account.link_hf(ctx)
    if command == "keys":
        if a.action == "list":
            return envcmd.keys_list(ctx)
        if a.action == "create" and a.show:
            return envcmd.keys_show(ctx, a.arg)
        if a.action == "create":
            return envcmd.keys_create(ctx, a.arg, a.write)
        return envcmd.keys_revoke(ctx, a.arg)
    if command == "billing":
        return account.billing_add(ctx, amount) if amount else account.billing(ctx)
    raise UsageError(None, f"Unknown command: {command}")


def _check_keys(a: argparse.Namespace, env: Any, json_mode: bool) -> None:
    if a.action == "list" and not a.arg and not a.write and not a.show:
        return
    if a.action == "create":
        if not a.arg or not a.arg.strip() or len(a.arg) > 60:
            raise UsageError("keys", "c2 keys create takes a NAME of 1 to 60 characters.")
        if a.write and a.show:
            raise UsageError("keys", "Use --write FILE or --show, not both.")
        if not a.write and not a.show:
            raise UsageError("keys", "c2 keys create needs --write FILE (the key goes into the file, not shown), "
                                     "or --show at a terminal (a person sees the key once).")
        if a.show:
            # Checked before any call, so no key is made: the one key c2 ever prints goes only to a person.
            why = why_not_a_person(env, json_mode)
            if why:
                raise UsageError("keys", f"--show prints a key only to a person at a terminal, and {why}. Keys are never "
                                         "shown to agents, pipes, CI or --json. No key was made. Use c2 keys create NAME "
                                         "--write .env (or c2 env MODEL --write .env): it writes the key into the file "
                                         "without showing it.", next=["keys", "create", a.arg, "--write", ".env"])
        return
    if a.action == "revoke" and a.arg and not a.write and not a.show:
        if not UUID_RE.fullmatch(a.arg):
            raise UsageError("keys", "c2 keys revoke takes a whole key id from c2 keys list "
                                     "(such as 0b6c4f9e-2d1a-4c3b-9e8f-7a6b5c4d3e2f).")
        return
    raise UsageError("keys", "Use c2 keys list, c2 keys create NAME --write FILE (or --show at a terminal), "
                             "or c2 keys revoke ID.")


# ------------------------------------------------------------------------------------------------ main


def _json_requested(argv: Sequence[str]) -> bool:
    for t in argv:
        if t == "--":
            return False
        if t == "--json":
            return True
    return False


def _usage_result(e: UsageError) -> Result:
    command = e.command
    r = Result(status="error", exit=USAGE)
    r.error = {"code": "usage", "message": e.message}
    r.add("error", "usage").add("message", e.message, 400)
    if command and command in helptext.COMMANDS:
        r.add_raw("usage", helptext.COMMANDS[command].usage)
        r.next = e.next or [command, "--help"]
    else:
        r.add_raw("usage", "c2 COMMAND [options]; c2 --help lists the commands")
        r.next = ["--help"]
    return r


def _help(printer: Printer, command: Optional[str]) -> int:
    if command and command in helptext.COMMANDS:
        text = helptext.command(command)
        topic = helptext.COMMANDS[command].guide
        nxt = ["guide", topic] if topic else ["guide"]
    else:
        text, nxt = helptext.top(), ["guide"]
    if printer.json_mode:
        r = Result(status="done", data={"help": text}, next=nxt)
        return printer.emit(r)
    if printer.fancy:
        return printer.emit(Result(next=nxt, human={"text": ui.paint_help(printer.style, text), "quiet": True}))
    printer._write(printer.out, text + "\n\n")
    return printer.emit(Result(next=nxt))


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    env = dict(os.environ)
    printer = make_printer(_json_requested(argv), env)
    try:
        args = build().parse_args(argv)
    except UsageError as e:
        if e.command is None:  # argparse reports unknown options from the top parser
            e.command = next((t for t in argv if t in helptext.COMMANDS), None)
        return printer.emit(_usage_result(e))
    command = getattr(args, "command", None)
    if getattr(args, "help", False) or (command is None and not args.version):
        return _help(printer, command)
    if args.version:
        if printer.json_mode:
            return printer.emit(Result(status="done", data={"version": __version__, "distribution": __dist__}, next=["guide"]))
        if printer.fancy:
            return printer.emit(Result(human={"text": f"{printer.style.bold('c2')} {__version__} ({__dist__})", "quiet": True}))
        printer._write(printer.out, f"c2 {__version__} ({__dist__})\n")
        return printer.emit(Result(next=["guide"]))
    try:
        result = run(args, env, printer)
    except UsageError as e:
        result = _usage_result(e)
    except ConfigError as e:
        result = fail("invalid_config", str(e), exit=USAGE, next=["guide", "auth"]).result
    except UnsafeDir as e:
        result = fail("unsafe_config_dir", str(e), next=["guide", "auth"]).result
    except Exit as e:
        result = e.result
    except KeyboardInterrupt:
        result = fail("interrupted", "Stopped. Running the same command again is safe.", next=_again(args)).result
    except Exception as e:  # noqa: BLE001 (never a raw traceback: it could hold secrets)
        if env.get("C2_DEBUG", "") not in ("", "0", "false"):
            _debug_trace(printer, e)
        result = fail("internal_error", f"c2 hit a bug ({type(e).__name__}). Please report it with C2_DEBUG=1 output.",
                      next=_again(args)).result
    try:
        return printer.emit(result)
    finally:
        printer.close()


DEBUG_FRAMES = 12


def _debug_trace(printer: Printer, e: BaseException) -> None:
    """C2_DEBUG=1: the exception's type and whole message, and its last frames, each line in full (redacted on output)."""
    printer.debug_lines([f"{type(e).__module__}.{type(e).__qualname__}: {e}"])
    text = "".join(traceback.format_exception(type(e), e, e.__traceback__, limit=-DEBUG_FRAMES))
    printer.debug_lines(text.rstrip("\n").split("\n"))


def _again(args: argparse.Namespace) -> List[Any]:
    try:
        return self_cmd(args.command, args, None)[0] if args.command not in ("deploy", "inspect") else ["guide", "errors"]
    except Exception:  # noqa: BLE001
        return ["guide"]
