"""Opening the sign-in link in a person's browser, and the clickable (OSC 8) link: the pure parts, in process."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from c2 import browser

LINK = "https://www.cerebellumlabs.ai/cloud/device/?code=WDJB-MJHT"


class Tty:
    def __init__(self, tty: bool = True):
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


class Opener(unittest.TestCase):
    def test_each_system_has_its_own_opener(self) -> None:
        self.assertEqual(browser.opener({}, "darwin"), ["open"])
        self.assertEqual(browser.opener({}, "win32"), ["rundll32", "url.dll,FileProtocolHandler"])

    @unittest.skipIf(sys.platform == "win32", "a script without an extension stands in for xdg-open")
    def test_linux_needs_a_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tool = os.path.join(d, "xdg-open")
            with open(tool, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(tool, os.stat(tool).st_mode | stat.S_IXUSR)
            self.assertIsNone(browser.opener({"PATH": d}, "linux"))  # no DISPLAY: a server, a container
            self.assertEqual(browser.opener({"PATH": d, "DISPLAY": ":0"}, "linux"), ["xdg-open"])
            self.assertEqual(browser.opener({"PATH": d, "WAYLAND_DISPLAY": "wayland-0"}, "linux"), ["xdg-open"])
        self.assertIsNone(browser.opener({"PATH": "/nonexistent", "DISPLAY": ":0"}, "linux"))  # no xdg-open

    def test_opt_outs(self) -> None:
        for env in ({"C2_NO_BROWSER": "1"}, {"C2_NO_BROWSER": "true"}, {"BROWSER": "none"}, {"BROWSER": "false"},
                    {"C2_NO_BROWSER": "1", "BROWSER": "firefox"}):
            self.assertIsNone(browser.opener(env, "darwin"), env)
        for env in ({"C2_NO_BROWSER": "0"}, {"C2_NO_BROWSER": ""}, {"C2_NO_BROWSER": "false"}):
            self.assertEqual(browser.opener(env, "darwin"), ["open"], env)

    def test_never_over_ssh(self) -> None:
        for var in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
            self.assertIsNone(browser.opener({var: "10.0.0.1 22"}, "darwin"), var)
            self.assertIsNone(browser.opener({var: "10.0.0.1 22", "BROWSER": "firefox"}, "linux"), var)

    def test_browser_variable_is_a_command(self) -> None:
        self.assertEqual(browser.opener({"BROWSER": "firefox --new-tab"}, "linux"), ["firefox", "--new-tab"])
        self.assertEqual(browser.opener({"BROWSER": "firefox" + os.pathsep + "lynx"}, "linux"), ["firefox"])
        self.assertIsNone(browser.opener({"BROWSER": "'unclosed"}, "linux"))


class OpenLink(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="c2-browser-")
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.seen = os.path.join(self.tmp, "seen")

    def fake(self, body: str) -> str:
        path = os.path.join(self.tmp, "fake-browser")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o700)
        return path

    @unittest.skipIf(sys.platform == "win32", "a shell script stands in for the browser")
    def test_the_link_reaches_the_browser_as_one_argument(self) -> None:
        env = {"PATH": os.environ.get("PATH", ""), "BROWSER": self.fake(f'printf "%s\\n" "$#" "$1" > "{self.seen}"')}
        self.assertTrue(browser.open_link(LINK, env))
        with open(self.seen) as f:
            self.assertEqual(f.read().split("\n")[:2], ["1", LINK])

    @unittest.skipIf(sys.platform == "win32", "a shell script stands in for the browser")
    def test_a_browser_that_fails_or_is_missing_is_not_an_error(self) -> None:
        env = {"PATH": os.environ.get("PATH", "")}
        self.assertFalse(browser.open_link(LINK, {**env, "BROWSER": self.fake("exit 3")}))
        self.assertFalse(browser.open_link(LINK, {**env, "BROWSER": os.path.join(self.tmp, "no-such-browser")}))

    @unittest.skipIf(sys.platform == "win32", "a shell script stands in for the browser")
    def test_only_a_web_link_is_opened(self) -> None:
        env = {"PATH": os.environ.get("PATH", ""), "BROWSER": self.fake(f'echo "$1" > "{self.seen}"')}
        for link in ("file:///etc/passwd", "http://example.com/x", "javascript:alert(1)", "-a Calculator",
                     "https://example.com/a b", "https://example.com/\x1b]8;;", "https://exämple.com/", "mailto:a@b.co", ""):
            self.assertFalse(browser.open_link(link, env), link)
        self.assertFalse(os.path.exists(self.seen))
        self.assertTrue(browser.open_link("http://127.0.0.1:8000/cloud/device/?code=AAAA-BBBB", env))

    @unittest.skipIf(sys.platform == "win32", "a shell script stands in for the browser")
    def test_nothing_is_opened_when_opted_out(self) -> None:
        env = {"PATH": os.environ.get("PATH", ""), "BROWSER": self.fake(f'echo "$1" > "{self.seen}"'), "C2_NO_BROWSER": "1"}
        self.assertFalse(browser.open_link(LINK, env))
        self.assertFalse(os.path.exists(self.seen))


class Hyperlinks(unittest.TestCase):
    def test_known_terminals(self) -> None:
        yes = ({"TERM_PROGRAM": "iTerm.app"}, {"TERM_PROGRAM": "vscode"}, {"TERM_PROGRAM": "ghostty"}, {"TERM": "xterm-kitty"},
               {"TERM": "alacritty"}, {"VTE_VERSION": "7600"}, {"WT_SESSION": "x"})
        no = ({}, {"TERM_PROGRAM": "Apple_Terminal"}, {"TERM": "xterm-256color"}, {"VTE_VERSION": "4800"},
              {"TERM_PROGRAM": "iTerm.app", "TMUX": "/tmp/tmux-1/default,1,0"}, {"TERM_PROGRAM": "iTerm.app", "TERM": "screen"},
              {"TERM_PROGRAM": "iTerm.app", "TERM": "dumb"})
        for env in yes:
            self.assertTrue(browser.supports_hyperlinks(env, Tty(), "linux"), env)
        for env in no:
            self.assertFalse(browser.supports_hyperlinks(env, Tty(), "linux"), env)

    def test_never_into_a_pipe(self) -> None:
        self.assertFalse(browser.supports_hyperlinks({"TERM_PROGRAM": "iTerm.app"}, Tty(False), "darwin"))
        self.assertFalse(browser.supports_hyperlinks({"TERM_PROGRAM": "iTerm.app"}, object(), "darwin"))

    def test_the_text_stays_the_whole_link(self) -> None:
        self.assertEqual(browser.hyperlink(LINK), f"\x1b]8;;{LINK}\x1b\\{LINK}\x1b]8;;\x1b\\")
        self.assertEqual(browser.hyperlink("https://example.com/a b"), "https://example.com/a b")  # not wrapped


if __name__ == "__main__":
    unittest.main()
