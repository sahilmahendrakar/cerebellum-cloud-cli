"""What a person sees at a terminal (c2.ui and the fancy Printer), in process: no subprocess, no API.

The plain contract (tests/test_contract.py and the rest) must not change; these tests cover the layout a person
gets, and that it is only chosen when it is safe to.
"""

from __future__ import annotations

import os
import re
import sys
import unittest
from typing import Any, Callable, List, Optional
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from c2 import help as helptext
from c2 import ui
from c2.output import Printer, Result, fail

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\]8;[^\x1b\x07]*(?:\x1b\\|\x07)")
SGR = re.compile(r"\x1b\[[0-9;]*m")
SECRET = "cb_sk_" + "AbCdEfGhIjKlMnOpQrStUvWxYzAbCdEf"


def strip(text: str) -> str:
    return ANSI.sub("", text)


class FakeTTY:
    """A terminal stream: isatty() is True, and every write is kept."""

    def __init__(self, encoding: str = "utf-8", tty: bool = True):
        self.encoding = encoding
        self.tty = tty
        self.writes: List[str] = []

    def isatty(self) -> bool:
        return self.tty

    def write(self, text: str) -> int:
        self.writes.append(text)
        return len(text)

    def flush(self) -> None:
        pass

    @property
    def text(self) -> str:
        return "".join(self.writes)


def style(colors: int = 0, unicode: bool = True, links: bool = False) -> ui.Style:
    return ui.Style(ui.Term(fancy=True, colors=colors, unicode=unicode, links=links))


PERSON = {"TERM": "xterm-256color"}


class Detect(unittest.TestCase):
    def setUp(self) -> None:  # these are the rules everywhere; the Windows console has its own tests below
        patch = mock.patch.object(ui, "_WINDOWS", False)
        patch.start()
        self.addCleanup(patch.stop)

    def detect(self, env: Optional[dict] = None, json_mode: bool = False, agent: Optional[str] = None,
               out: Any = None, err: Any = None) -> ui.Term:
        return ui.detect(PERSON if env is None else env, json_mode, agent, out or FakeTTY(), err or FakeTTY())

    def test_a_person_at_a_terminal_is_fancy(self) -> None:
        t = self.detect()
        self.assertTrue(t.fancy)
        self.assertEqual(t.colors, 256)
        self.assertTrue(t.unicode)

    def test_a_windows_console_that_reads_escapes_is_fancy(self) -> None:
        with mock.patch.object(ui, "_WINDOWS", True), mock.patch.object(ui, "_enable_windows_vt", return_value=True):
            t = self.detect()
        self.assertTrue(t.fancy)
        self.assertEqual(t.colors, 1 << 24)

    def test_a_windows_console_that_does_not_is_plain(self) -> None:
        with mock.patch.object(ui, "_WINDOWS", True), mock.patch.object(ui, "_enable_windows_vt", return_value=False):
            self.assertEqual(self.detect(), ui.Term())

    def test_plain_whenever_it_is_not_safe(self) -> None:
        cases = {
            "json": dict(json_mode=True),
            "agent": dict(agent="claude-code"),
            "ci": dict(agent="ci"),
            "C2_PLAIN": dict(env={**PERSON, "C2_PLAIN": "1"}),
            "C2_PLAIN=true": dict(env={**PERSON, "C2_PLAIN": "true"}),
            "TERM=dumb": dict(env={"TERM": "dumb"}),
            "stdout piped": dict(out=FakeTTY(tty=False)),
            "stderr piped": dict(err=FakeTTY(tty=False)),
            "no isatty": dict(out=object()),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                t = self.detect(**kw)
                self.assertEqual(t, ui.Term(), name)
                self.assertFalse(t.fancy)
                self.assertEqual(t.colors, 0)
                self.assertFalse(t.links)

    def test_c2_plain_off_values_keep_it_fancy(self) -> None:
        for value in ("", "0", "no"):
            with self.subTest(value=value):
                self.assertTrue(self.detect(env={**PERSON, "C2_PLAIN": value}).fancy)

    def test_color_levels(self) -> None:
        self.assertEqual(self.detect(env={**PERSON, "NO_COLOR": "1"}).colors, 0)
        self.assertTrue(self.detect(env={**PERSON, "NO_COLOR": "1"}).fancy)  # the layout stays
        self.assertEqual(self.detect(env={"TERM": "xterm", "COLORTERM": "truecolor"}).colors, 1 << 24)
        self.assertEqual(self.detect(env={"TERM": "xterm", "COLORTERM": "24bit"}).colors, 1 << 24)
        self.assertEqual(self.detect(env={"TERM": "screen-256color"}).colors, 256)
        self.assertEqual(self.detect(env={"TERM": "xterm"}).colors, 16)
        self.assertEqual(self.detect(env={}).colors, 16)
        # NO_COLOR wins over everything
        self.assertEqual(self.detect(env={"TERM": "xterm-256color", "COLORTERM": "truecolor", "NO_COLOR": "x"}).colors, 0)

    def test_an_ascii_only_stream_gets_no_unicode(self) -> None:
        self.assertFalse(self.detect(out=FakeTTY(encoding="ascii")).unicode)
        self.assertFalse(self.detect(err=FakeTTY(encoding="ascii")).unicode)
        self.assertFalse(self.detect(out=FakeTTY(encoding="latin-1")).unicode)
        self.assertTrue(self.detect(out=FakeTTY(encoding="utf-8")).unicode)

    def test_links_only_where_the_terminal_draws_them(self) -> None:
        # Windows Terminal draws them on every system (it also hosts WSL), so this holds on each CI machine
        self.assertTrue(self.detect(env={**PERSON, "WT_SESSION": "1"}).links)
        self.assertFalse(self.detect(env={**PERSON, "TERM_PROGRAM": "Apple_Terminal"}).links)
        self.assertFalse(self.detect(env={**PERSON, "WT_SESSION": "1", "TMUX": "/tmp/x"}).links)


class Styles(unittest.TestCase):
    def test_each_color_level(self) -> None:
        self.assertEqual(style(1 << 24).accent("x"), "\x1b[38;2;79;147;230mx\x1b[0m")
        self.assertEqual(style(256).accent("x"), "\x1b[38;5;75mx\x1b[0m")
        self.assertEqual(style(16).accent("x"), "\x1b[36mx\x1b[0m")
        self.assertEqual(style(16).err("x"), "\x1b[31mx\x1b[0m")
        self.assertEqual(style(256).bold("x"), "\x1b[1mx\x1b[0m")
        self.assertEqual(style(256).ok(""), "")  # nothing to color: no sequence

    def test_no_color_writes_no_escape_at_all(self) -> None:
        s = style(0, links=False)
        out = [s.accent("a"), s.ok("b"), s.warn("c"), s.err("d"), s.dim("e"), s.bold("f"), s.bar(0.4), s.bar(1.0),
               s.link("https://www.cerebellumlabs.ai/cloud/"), s.linkify("see https://www.cerebellumlabs.ai/cloud/ now"),
               ui.headline(s, "ok", "done", "tail"), ui.status_cell(s, "ready"), ui.status_cell(s, "paused", always=True)]
        for x in out:
            self.assertNotIn("\x1b", x)
        self.assertEqual(s.accent("a"), "a")

    def test_ascii_fallbacks(self) -> None:
        s = style(0, unicode=False)
        self.assertEqual((s.ok_mark, s.fail_mark, s.warn_mark), ("+", "x", "!"))
        self.assertEqual((s.arrow, s.sep, s.dot, s.half, s.ring), ("->", "-", "*", "~", "o"))
        self.assertEqual(s.frames, "|/-\\")
        everything = s.ok_mark + s.fail_mark + s.arrow + s.sep + s.dot + s.half + s.ring + s.frames + s.bar(0.5) + s.frame(0.0)
        everything.encode("ascii")  # nothing outside ASCII
        u = style(0)
        self.assertEqual(u.ok_mark, "✓")
        self.assertIn(u.frame(0.0), u.frames)

    def test_bar_is_always_its_width(self) -> None:
        for frac in (-1, 0, 0.01, 0.5, 0.99, 1, 2):
            with self.subTest(frac=frac):
                self.assertEqual(ui.visible_len(style(256).bar(frac, 18)), 18)


class Links(unittest.TestCase):
    URL = "https://www.cerebellumlabs.ai/cloud/device/?code=ABCD-EFGH"

    def test_osc8_only_when_the_terminal_has_it(self) -> None:
        on = style(0, links=True).link(self.URL)
        self.assertEqual(on, f"\x1b]8;;{self.URL}\x1b\\{self.URL}\x1b]8;;\x1b\\")
        off = style(256, links=False).link(self.URL)
        self.assertNotIn("\x1b]8", off)
        self.assertEqual(strip(off), self.URL)

    def test_the_address_is_always_the_visible_text(self) -> None:
        for links in (True, False):
            for colors in (0, 256):
                with self.subTest(links=links, colors=colors):
                    self.assertEqual(strip(style(colors, links=links).link(self.URL)), self.URL)

    def test_an_unsafe_address_never_goes_inside_the_sequence(self) -> None:
        bad = "javascript:alert(1)"
        self.assertNotIn("\x1b]8", style(0, links=True).link(bad))

    def test_linkify_leaves_sentence_punctuation_out(self) -> None:
        s = style(0, links=True)
        for text, url in (("Open https://a.example/x.", "https://a.example/x"),
                          ("Open https://a.example/x, then", "https://a.example/x"),
                          ("(see https://a.example/x)", "https://a.example/x"),
                          ("see https://a.example/wiki/A_(b)!", "https://a.example/wiki/A_(b)"),
                          ("Go: https://a.example/?q=1;", "https://a.example/?q=1")):
            with self.subTest(text=text):
                out = s.linkify(text)
                self.assertEqual(strip(out), text)  # the words are unchanged
                self.assertIn(f"\x1b]8;;{url}\x1b\\{url}\x1b]8;;\x1b\\", out)
        self.assertEqual(s.linkify("no address here"), "no address here")
        self.assertNotIn("\x1b", style(0, links=False).linkify("Open https://a.example/x."))


class Text(unittest.TestCase):
    def test_visible_len(self) -> None:
        self.assertEqual(ui.visible_len("abc"), 3)
        self.assertEqual(ui.visible_len("\x1b[1mabc\x1b[0m"), 3)
        self.assertEqual(ui.visible_len("\x1b[38;2;1;2;3mab\x1b[0m"), 2)
        self.assertEqual(ui.visible_len(style(0, links=True).link("https://a.example/")), len("https://a.example/"))
        self.assertEqual(ui.visible_len("日本"), 4)
        self.assertEqual(ui.visible_len("é"), 1)
        self.assertEqual(ui.visible_len(""), 0)

    def test_fit_is_never_longer_than_the_width(self) -> None:
        s = style(256, links=True)
        texts = ["plain words that go on for a while", s.bold("bold ") + s.accent("accent text that is long") + " tail",
                 "日本語のテキストです日本語", s.link("https://www.cerebellumlabs.ai/cloud/device/?code=ABCD-EFGH") + " after",
                 "x" * 200]
        for text in texts:
            for width in (1, 5, 10, 20, 40):
                with self.subTest(text=text[:20], width=width):
                    cut = ui.fit(text, width)
                    self.assertLessEqual(ui.visible_len(cut), width)
                    if ui.visible_len(text) > width:
                        self.assertTrue(strip(cut).endswith("…"))
                        self.assertTrue(cut.endswith("\x1b[0m") or cut.endswith("\x1b]8;;\x1b\\"))
                        if "\x1b]8;" in text:
                            self.assertTrue(cut.endswith("\x1b]8;;\x1b\\"))  # a link opened is closed
                    else:
                        self.assertEqual(cut, text)

    def test_fit_keeps_sequences_whole(self) -> None:
        cut = ui.fit("\x1b[38;5;75m" + "a" * 50 + "\x1b[0m", 10)
        self.assertTrue(cut.startswith("\x1b[38;5;75m"))
        self.assertEqual(ANSI.sub("", cut), "a" * 9 + "…")
        self.assertNotIn("\x1b", ANSI.sub("", cut))  # no half sequence left behind

    def test_wrap(self) -> None:
        self.assertEqual(ui.wrap("a b c", 3), ["a b", "c"])
        self.assertEqual(ui.wrap("one\ntwo three", 20), ["one", "two three"])
        text = "Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore"
        for width in (12, 20, 33):  # wider than the longest word
            lines = ui.wrap(text, width)
            self.assertTrue(all(ui.visible_len(x) <= width for x in lines), lines)
            self.assertEqual(" ".join(lines), text)

    def test_wrap_keeps_a_long_address_whole(self) -> None:
        url = "https://www.cerebellumlabs.ai/cloud/device/?code=" + "X" * 60
        lines = ui.wrap(f"Open {url} and approve it", 20)
        self.assertIn(url, lines)
        self.assertEqual(" ".join(lines), f"Open {url} and approve it")
        self.assertTrue(all(ui.visible_len(x) <= 20 for x in lines if x != url), lines)

    def test_short(self) -> None:
        cases = [(0, "0s"), (0.01, "0.1s"), (0.6, "0.6s"), (1.4, "1s"), (43, "43s"), (59.4, "59s"), (125, "2m 05s"),
                 (3599, "59m 59s"), (3840, "1h 04m"), (-5, "0s")]
        for seconds, want in cases:
            with self.subTest(seconds=seconds):
                self.assertEqual(ui.short(seconds), want)
        self.assertEqual(ui.short(2.34, precise=True), "2.3s")
        self.assertEqual(ui.short(12.3, precise=True), "12s")

    def test_clock(self) -> None:
        self.assertEqual(ui.clock(0), "0:00")
        self.assertEqual(ui.clock(5.9), "0:05")
        self.assertEqual(ui.clock(65), "1:05")
        self.assertEqual(ui.clock(3700), "61:40")
        self.assertEqual(ui.clock(-3), "0:00")


def lines_of(text: str) -> List[str]:
    return strip(text).rstrip("\n").split("\n")


class Render(unittest.TestCase):
    s = style(0)

    def render(self, r: Result, next_text: str = "", self_cmd: Optional[list] = None, width: int = 100, s: Optional[ui.Style] = None) -> str:
        return ui.render(r, s or self.s, next_text, list(r.next or ["guide"]), self_cmd or ["x"], width)

    def assertNoContract(self, text: str) -> None:
        for ln in lines_of(text):
            self.assertFalse(re.match(r"^[a-z_]+: ", ln), f"a label: value line for an agent: {ln!r}")

    def ready(self) -> Result:
        r = Result(status="ready", next=["env", "receipts-9b", "--write", ".env"])
        r.add("model", "receipts-9b")
        r.add("detected", "full fine-tune of Qwen3.5 9B")
        r.add("status", "ready (3m 52s)")
        r.add("base_url", "https://api.cerebellumlabs.ai/v1")
        r.add("context_length", "262144")
        r.add_raw("test", 'c2 invoke receipts-9b "Say hello"')
        r.human.update(headline=("ok", "receipts-9b is ready", "in 3m 52s"), skip=("model", "status"))
        return r

    def test_a_ready_model(self) -> None:
        text = self.render(self.ready(), "c2 env receipts-9b --write .env", ["deploy", "acme/receipts-9b"])
        lines = lines_of(text)
        self.assertEqual(lines[0], "✓ receipts-9b is ready in 3m 52s")
        self.assertIn("  Model      full fine-tune of Qwen3.5 9B", lines)  # "detected", as a person reads it
        self.assertIn("  Endpoint   https://api.cerebellumlabs.ai/v1", lines)
        self.assertIn("  Context    262,144 tokens", lines)
        self.assertNotIn("Status", strip(text))  # skipped: the headline says it
        self.assertNotIn("receipts-9b\n", strip(text))  # the model line is skipped too
        self.assertIn('  Try it          c2 invoke receipts-9b "Say hello"', lines)
        self.assertEqual(lines[-1], "  Add to an app   c2 env receipts-9b --write .env")
        self.assertNoContract(text)
        self.assertTrue(text.endswith("\n") and not text.endswith("\n\n"))

    def test_an_error(self) -> None:
        r = fail("model_not_found", 'No model called "nope".', next=["status"], hint="c2 status lists your models.").result
        r.add("request_id", "req_123")
        text = self.render(r, "c2 status", ["invoke", "nope", "hi"])
        lines = lines_of(text)
        self.assertEqual(lines[0], '✗ No model called "nope".')
        self.assertEqual(lines[1], "  model_not_found · request req_123")
        self.assertIn("  c2 status lists your models.", lines)
        self.assertEqual(lines[-1], "  See models   c2 status")
        self.assertEqual(strip(text).count("nope"), 1)
        self.assertNoContract(text)
        colored = self.render(r, "c2 status", ["invoke"], s=style(16))
        self.assertIn("\x1b[31m", colored)  # the failure is red

    def test_a_step_for_a_person_with_a_link(self) -> None:
        link = "https://checkout.stripe.com/c/pay/cs_test_a1b2c3"
        r = Result(status="needs_person", exit=3, next=["billing"])
        r.add("ask", "Open this link to add $25 of credits.")
        r.add_raw("link", link)
        r.add("note", "Nothing is charged until you pay on that page.")
        r.person = {"ask": "Open this link to add $25 of credits.", "link": link}
        text = self.render(r, "c2 billing", ["billing", "add", "25"], s=style(0, links=True))
        lines = lines_of(text)
        self.assertEqual(lines[0], "→ Open this link to add $25 of credits.")
        self.assertIn(f"  {link}", lines)
        self.assertIn(f"\x1b]8;;{link}\x1b\\{link}\x1b]8;;\x1b\\", text)
        self.assertEqual(strip(text).count("Open this link"), 1)
        self.assertEqual(strip(text).count(link), 1)
        self.assertEqual(lines[-1], "  See the balance   c2 billing")  # a step for a person always offers the next one
        self.assertNoContract(text)

    def table(self) -> Result:
        r = Result(status="listed", next=["invoke", "receipts-9b", "Say hello"])
        r.add_table("models", [["NAME", "STATUS", "SIZE", "PRICE IN/OUT PER 1M"], ["receipts-9b", "ready", "Small", "$0.75 / $2.25"],
                               ["other-9b", "deploying", "Large", "-"], ["old-9b", "failed", "Small", "-"]])
        r.add("balance", "$4.98")
        r.human["quiet"] = True
        return r

    def test_a_table(self) -> None:
        text = self.render(self.table(), 'c2 invoke receipts-9b "Say hello"', ["status"])
        lines = lines_of(text)
        self.assertEqual(lines[0], "  NAME          STATUS        SIZE    PRICE IN/OUT PER 1M")
        self.assertEqual(lines[1], "  receipts-9b   ● ready       Small   $0.75 / $2.25")
        self.assertEqual(lines[2], "  other-9b      ◐ deploying   Large   -")
        self.assertEqual(lines[3], "  old-9b        ● failed      Small   -")
        self.assertIn("  Balance   $4.98", lines)
        self.assertNotIn("Say hello", strip(text))  # quiet: a list offers no next step
        self.assertNoContract(text)
        colored = self.render(self.table(), "", ["status"], s=style(16))
        self.assertIn("\x1b[32m● \x1b[0mready", colored)
        self.assertIn("\x1b[31m● \x1b[0mfailed", colored)

    def test_a_wide_table_becomes_a_list(self) -> None:
        text = self.render(self.table(), "", ["status"], width=30)
        lines = lines_of(text)
        self.assertIn("  Name                  receipts-9b", lines)
        self.assertIn("  Status                ● ready", lines)
        self.assertIn("  Price in/out per 1m   $0.75 / $2.25", lines)
        self.assertIn("  Status                ◐ deploying", lines)
        self.assertTrue(all(ui.visible_len(x) <= 40 for x in lines), lines)
        self.assertNotIn("NAME", strip(text))

    def test_quiet_drops_the_next_command_but_an_error_keeps_it(self) -> None:
        r = Result(next=["status"])
        r.add("account", "ada@example.com")
        self.assertIn("c2 status", strip(self.render(r, "c2 status")))
        r.human["quiet"] = True
        self.assertNotIn("c2 status", strip(self.render(r, "c2 status")))
        e = fail("server_error", "Down.", next=["status"]).result
        e.human["quiet"] = True
        self.assertIn("c2 status", strip(self.render(e, "c2 status")))

    def test_a_streamed_answer_is_not_shown_twice(self) -> None:
        r = Result(status="answered", next=["env", "m", "--write", ".env"])
        r.add_block("answer", "Hello there, friend.")
        self.assertIn("  Hello there, friend.", lines_of(self.render(r, "c2 env m --write .env")))
        r.human["streamed"] = True
        self.assertNotIn("Hello there", strip(self.render(r, "c2 env m --write .env")))

    def test_stats_replace_the_tokens_line(self) -> None:
        r = Result(status="answered", next=["env", "m"])
        r.add_raw("tokens", "12 in, 9 out   cost: $0.00   first_token: 0.1 s")
        r.human.update(stats="12 tokens in · 9 out · first token 0.1s", quiet=True)
        text = strip(self.render(r, "c2 env m"))
        self.assertIn("  12 tokens in · 9 out · first token 0.1s", text.split("\n"))
        self.assertNotIn("12 in, 9 out", text)
        self.assertNotIn("Tokens", text)

    def test_run_again_when_next_is_the_same_command(self) -> None:
        r = fail("busy", "Busy. Try again.", next=["status", "m"]).result
        self.assertEqual(lines_of(self.render(r, "c2 status m", ["status", "m"]))[-1], "  Run again   c2 status m")
        self.assertEqual(lines_of(self.render(r, "c2 status m", ["deploy", "a/m"]))[-1], "  Check it   c2 status m")

    def test_text_of_c2_s_own(self) -> None:
        r = Result(next=["guide"], human={"text": "c2 0.2.0 (cerebellum-cloud)", "quiet": True})
        self.assertEqual(self.render(r, "c2 guide"), "c2 0.2.0 (cerebellum-cloud)\n")
        self.assertEqual(self.render(Result(human={"quiet": True}), "c2 guide"), "")


class StreamedAnswer(unittest.TestCase):
    def make(self, width: int = 22) -> tuple:
        out: List[str] = []
        gaps: List[int] = []
        st = ui.Stream(out.append, lambda: gaps.append(1), width)
        return st, out, gaps

    def test_wraps_at_the_width(self) -> None:
        st, out, gaps = self.make(22)  # 20 columns of text after the indent
        words = "the quick brown fox jumps over the lazy dog and keeps on running far away".split(" ")
        for w in words:
            st.feed(w + " ")
        st.close()
        text = "".join(out)
        self.assertTrue(text.endswith("\n"))
        lines = text.rstrip("\n").split("\n")
        self.assertGreater(len(lines), 2)
        for ln in lines:
            self.assertTrue(ln.startswith("  "), ln)
            self.assertLessEqual(len(ln.rstrip()) - 2, st.width, ln)
        self.assertEqual(" ".join(x.strip() for x in lines), " ".join(words))
        self.assertEqual(gaps, [1])

    def test_holds_a_partial_word_until_its_end(self) -> None:
        st, out, _ = self.make(60)
        st.feed("Hello wor")
        self.assertEqual("".join(out).rstrip(" "), "  Hello")
        st.feed("ld")
        self.assertNotIn("world", "".join(out))
        self.assertNotIn("wor", "".join(out))
        st.feed(" again")
        self.assertIn("world", "".join(out))
        st.close()
        self.assertEqual("".join(out), "  Hello world again\n")
        self.assertEqual(st.chars, len("Helloworldagain"))

    def test_a_key_split_across_chunks_reaches_the_writer_whole(self) -> None:
        st, out, _ = self.make(100)
        st.feed("key: " + SECRET[:10])
        st.feed(SECRET[10:] + " end")
        st.close()
        self.assertTrue(any(SECRET in x for x in out), out)  # one write holds it, so redaction sees all of it

    def test_close_flushes_and_ends_the_line(self) -> None:
        st, out, _ = self.make(60)
        st.feed("tail")
        self.assertEqual(out, [])
        st.close()
        self.assertEqual("".join(out), "  tail\n")

    def test_leading_whitespace_is_dropped(self) -> None:
        st, out, gaps = self.make(60)
        st.feed("\n\n   ")
        st.feed("  \n hi there")
        st.close()
        self.assertEqual("".join(out), "  hi there\n")
        self.assertEqual(gaps, [1])

    def test_newlines_keep_the_indent(self) -> None:
        st, out, _ = self.make(60)
        st.feed("one\ntwo\n")
        st.close()
        self.assertTrue("".join(out).startswith("  one\n  two"))

    def test_nothing_written_for_an_empty_answer(self) -> None:
        st, out, gaps = self.make(60)
        st.feed("   ")
        st.close()
        self.assertEqual(out, [])
        self.assertEqual(gaps, [])


class FakeLive:
    def __init__(self) -> None:
        self.line: Optional[Callable[[], str]] = None
        self.cleared = 0

    def set(self, line: Callable[[], str], delay: float = 0.0) -> None:
        self.line = line

    def clear(self) -> None:
        self.line = None
        self.cleared += 1


class Checklist(unittest.TestCase):
    def make(self) -> tuple:
        out: List[str] = []
        gaps: List[int] = []
        live = FakeLive()
        steps = ui.Steps(out.append, lambda: gaps.append(1), live, style(0))  # type: ignore[arg-type]
        return steps, out, gaps, live

    def test_a_finished_step_gets_the_mark_and_its_time(self) -> None:
        steps, out, gaps, live = self.make()
        steps.title("Deploying", "acme/receipts-9b")
        steps.title("Deploying", "acme/receipts-9b")  # once only
        self.assertEqual(out, ["Deploying acme/receipts-9b\n\n"])
        self.assertEqual(gaps, [1])
        steps.begin("Reading the model")
        self.assertIsNotNone(live.line)
        self.assertIn("Reading the model", live.line())  # type: ignore[misc]
        self.assertIn("0:00", live.line())  # type: ignore[misc]
        steps.begin("Copying weights", ("2", "download"), "step 2 of 5")
        self.assertRegex(out[-1], r"^  ✓ Reading the model +\d+(\.\d)?s\n$")
        steps.progress(done=6.2e9, total=18.1e9)
        line = live.line()  # type: ignore[misc]
        self.assertIn("6.2 of 18.1 GB", line)
        self.assertIn("step 2 of 5", line)
        steps.end("ok")
        self.assertRegex(out[-1], r"^  ✓ Copying weights · 18\.1 GB +\d+(\.\d)?s\n$")
        self.assertIsNone(live.line)
        self.assertEqual(steps.label, "")

    def test_failed(self) -> None:
        steps, out, _, live = self.make()
        steps.begin("Starting the engine")
        steps.end("failed")
        self.assertRegex(out[-1], r"^  ✗ Starting the engine +\d+(\.\d)?s\n$")
        self.assertEqual(live.cleared, 1)

    def test_left_says_still_running(self) -> None:
        steps, out, _, _ = self.make()
        steps.begin("Copying weights")
        steps.end("left")
        self.assertRegex(out[-1], r"^  ○ Copying weights +still running\n$")

    def test_end_without_a_step_only_clears(self) -> None:
        steps, out, _, live = self.make()
        steps.end("failed")
        self.assertEqual(out, [])
        self.assertEqual(live.cleared, 1)

    def test_a_warning(self) -> None:
        steps, out, _, _ = self.make()
        steps.warn("The API didn't answer (timeout). Trying again in 2 s.")
        self.assertEqual(out, ["  ! The API didn't answer (timeout). Trying again in 2 s.\n"])


class Help(unittest.TestCase):
    def test_paint_help_keeps_every_word(self) -> None:
        texts = {"top": helptext.top(), **{name: helptext.command(name) for name in helptext.COMMANDS}}
        for s in (style(256), style(16), style(1 << 24), style(0)):
            for name, text in texts.items():
                with self.subTest(command=name, colors=s.term.colors):
                    painted = ui.paint_help(s, text)
                    self.assertEqual(strip(painted), text)
                    if not s.term.colors:
                        self.assertEqual(painted, text)
        self.assertNotEqual(ui.paint_help(style(256), helptext.top()), helptext.top())


class FancyPrinter(unittest.TestCase):
    def make(self, screen: bool = False, **term: Any) -> tuple:
        out = FakeTTY()
        err = out if screen else FakeTTY()
        t = ui.Term(fancy=True, colors=term.get("colors", 256), unicode=True, links=term.get("links", False))
        p = Printer(False, out=out, err=err, term=t)
        self.addCleanup(p.close)
        return p, out, err

    def test_plain_unless_the_term_is_fancy(self) -> None:
        out, err = FakeTTY(), FakeTTY()
        p = Printer(False, out=out, err=err)
        self.assertFalse(p.fancy)
        self.assertIsNone(p.live)
        r = Result(next=["status"])
        r.add("account", "ada@example.com")
        p.emit(r)
        self.assertEqual(out.text, "account: ada@example.com\nnext: c2 status\n")
        j = Printer(True, out=FakeTTY(), err=FakeTTY(), term=ui.Term(fancy=True, colors=256))
        self.assertFalse(j.fancy)  # --json is never fancy, whatever the term says

    def test_emit_writes_no_contract_lines(self) -> None:
        p, out, err = self.make()
        r = Result(next=["status"])
        r.add("account", "ada@example.com")
        r.add("plan", "free")
        self.assertEqual(p.emit(r), 0)
        text = strip(out.text)
        self.assertIn("Account", text)
        self.assertIn("ada@example.com", text)
        self.assertIn("c2 status", text)
        for ln in (strip(out.text) + strip(err.text)).split("\n"):
            self.assertFalse(ln.startswith("next:"), ln)
            self.assertFalse(re.match(r"^[a-z_]+: ", ln), ln)

    def test_emit_returns_the_exit_code(self) -> None:
        p, out, _ = self.make()
        self.assertEqual(p.emit(fail("x", "Failed.", exit=4).result), 4)
        self.assertIn("✗", out.text)

    def test_gap_never_doubles_a_blank_line(self) -> None:
        p, screen, _ = self.make(screen=True)
        for _ in range(3):
            p.gap()
        p.progress("one")
        p.gap()
        p.gap()
        p.title("A title")
        p.gap()
        p.note("a note")
        p.gap()
        p.progress_link("https://www.cerebellumlabs.ai/cloud/")
        p.gap()
        p.done("Done", "tail")
        r = Result(next=["status"])
        r.add("account", "ada@example.com")
        p.emit(r)
        visible = strip(screen.text).replace("\r", "")
        self.assertNotIn("\n\n\n", visible)
        self.assertTrue(visible.startswith("\n"))
        self.assertFalse(visible.startswith("\n\n\n"))

    def test_everything_written_is_redacted(self) -> None:
        p, out, err = self.make()
        p.spin("Working", delay=0)
        p.progress(f"progress {SECRET}")
        p.note(f"note {SECRET}")
        p.done(f"done {SECRET}", f"tail {SECRET}")
        p.title(f"title {SECRET}")
        p.progress_link(f"https://a.example/?k={SECRET}")
        p.steps.title("Deploying", SECRET)
        p.steps.begin("Copying weights")
        p.steps.warn(f"warn {SECRET}")
        st = p.answer()
        st.feed(f"answer {SECRET[:8]}")
        st.feed(f"{SECRET[8:]} more")
        st.close()
        r = Result(next=["status"])
        r.add("account", f"key {SECRET}")
        r.add_block("answer", f"block {SECRET}")
        r.add("note", f"a sentence {SECRET}")
        p.emit(r)
        everything = out.text + err.text
        self.assertNotIn(SECRET, everything)
        self.assertNotRegex(everything, r"cb_[a-z]{2}_[A-Za-z0-9]{8,}")
        self.assertIn("[redacted]", everything)

    def test_the_live_line_is_redacted(self) -> None:
        # The spinner and the step under way are drawn by ui.Live straight to the stream. Their text is c2's own words
        # plus names and step labels from the API; output.py promises that every byte goes through text.redact.
        p, out, err = self.make()
        p.spin(f"Calling {SECRET}", delay=0)
        p.steps.begin(f"step {SECRET}")
        p.emit(Result(next=["status"]))
        self.assertNotIn(SECRET, out.text + err.text, "the live line (ui.Live._draw) is written without text.redact")

    def test_the_cursor_comes_back(self) -> None:
        p, _, err = self.make()
        p.spin("Working", delay=0)
        self.assertIn("\x1b[?25l", err.text)
        r = Result(next=["status"])
        r.add("account", "ada@example.com")
        p.emit(r)
        self.assertGreater(err.text.rfind("\x1b[?25h"), err.text.rfind("\x1b[?25l"))
        n = len(err.writes)
        p.close()  # twice is safe and writes nothing more
        self.assertEqual(len(err.writes), n)

    def test_the_cursor_comes_back_after_steps_fail(self) -> None:
        p, _, err = self.make()
        p.steps.title("Deploying", "acme/flaky-9b")
        p.steps.begin("Starting the engine")
        p.emit(fail("deploy_failed", "The engine didn't start in time.").result)
        self.assertIn("✗ Starting the engine", strip(err.text))
        self.assertGreater(err.text.rfind("\x1b[?25h"), err.text.rfind("\x1b[?25l"))

    def test_no_cursor_sequence_when_nothing_was_drawn(self) -> None:
        p, out, err = self.make()
        p.spin("Loading", delay=10)  # never drawn: the result comes first
        r = Result(next=["status"])
        r.add("account", "ada@example.com")
        p.emit(r)
        self.assertNotIn("\x1b[?25", out.text + err.text)

    def test_progress_links_are_clickable_where_the_terminal_can(self) -> None:
        url = "https://www.cerebellumlabs.ai/cloud/device/?code=ABCD-EFGH"
        p, _, err = self.make(links=True)
        p.progress_link(url)
        self.assertIn(f"\x1b]8;;{url}\x1b\\{url}\x1b]8;;\x1b\\", err.text)
        p2, _, err2 = self.make(links=False)
        p2.progress_link(url)
        self.assertNotIn("\x1b]8", err2.text)
        self.assertIn(url, err2.text)

    def test_no_color_has_no_sgr(self) -> None:
        p, out, err = self.make(colors=0)
        p.steps.title("Deploying", "acme/receipts-9b")
        p.steps.begin("Reading the model")
        p.steps.end("ok")
        r = Result(next=["status"])
        r.add("account", "ada@example.com")
        r.human["headline"] = ("ok", "Signed in", "")
        p.emit(r)
        self.assertNotRegex(out.text + err.text, SGR)
        self.assertIn("✓ Signed in", strip(out.text))


if __name__ == "__main__":
    unittest.main()
