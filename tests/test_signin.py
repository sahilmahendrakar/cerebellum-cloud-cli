"""Link sign-in (device flow) in every state, saved-key refusal, C2_API_KEY, and the terminal path on a pty."""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import threading
import time
import unittest

from tests.base import CliTest


class DeviceFlow(CliTest):
    def test_pending_then_approved_carries_on_in_the_same_run(self) -> None:
        r = self.c2("whoami")
        self.assertEqual(r.code, 3)
        r = self.c2("whoami")  # not approved yet: the same link again
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        self.stub.approve()
        r = self.c2("whoami")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertEqual(r.field("account"), "ada@example.com")
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "pending.json")))

    def test_slow_down_shows_the_same_link(self) -> None:
        first = self.c2("whoami")
        self.stub.fault("/v1/auth/token", status=400, code="slow_down", message="Polling too fast.", retry_after_s=5)
        r = self.c2("whoami")
        self.assertEqual(r.code, 3, r.out)
        self.assertEqual(r.field("link"), first.field("link"))

    def test_denied_is_reported_once_and_no_new_link_is_opened(self) -> None:
        first = self.c2("whoami")
        self.stub.deny()
        r = self.c2("whoami")
        self.assertEqual(r.code, 3, r.out)
        self.assertContract(r)
        self.assertEqual(r.lines, ["error: login_denied", "message: The person denied this sign-in. Nothing was granted.",
                                   "ask: The sign-in was denied in the browser. Ask the person whether to try again.", "next: c2 login"])
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 1)  # no new link in the same run
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "pending.json")))
        j = self.c2("whoami", "--json")  # the next run starts fresh: a new link
        self.assertEqual(j.code, 3)
        self.assertNotEqual(j.json["next"]["person"]["link"], first.field("link"))
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 2)

    def test_denied_in_json(self) -> None:
        self.c2("login")
        self.stub.deny()
        r = self.c2("login", "--json")
        self.assertEqual(r.code, 3)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["status"], "needs_person")
        self.assertEqual(r.json["error"]["code"], "login_denied")
        self.assertEqual(r.json["next"]["run"], "c2 login")

    def test_expired_starts_a_new_link(self) -> None:
        first = self.c2("whoami")
        self.stub.expire_devices()
        r = self.c2("whoami")
        self.assertEqual(r.code, 3)
        self.assertEqual(r.field("note"), "The last link expired. This is a new one.")
        self.assertNotEqual(r.field("link"), first.field("link"))

    def test_locally_expired_code_is_not_polled(self) -> None:
        self.c2("whoami")
        path = os.path.join(self.cfg, "pending.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for v in data["entries"].values():
            v["expires_at"] = time.time() - 10
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        r = self.c2("whoami")
        self.assertEqual(r.code, 3)
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/token")), 0)
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 2)

    def test_key_limit_keeps_the_code(self) -> None:
        self.c2("whoami")
        self.stub.approve()
        self.stub.fault("/v1/auth/token", status=409, code="key_limit", message="You have 25 active management keys.",
                        next={"person": {"link": "https://www.cerebellumlabs.ai/cloud/keys/", "ask": "Revoke a management key on the Keys page."}})
        r = self.c2("whoami")
        self.assertEqual(r.code, 3, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "key_limit")
        self.assertEqual(r.field("link"), "https://www.cerebellumlabs.ai/cloud/keys/")
        self.assertEqual(r.next, "c2 whoami")
        r = self.c2("whoami")
        self.assertEqual(r.code, 0, r.out)

    def test_starting_sign_in_is_tried_once(self) -> None:
        for fault in ({"drop": True}, {"status": 502, "code": "server_error"}, {"status": 503, "code": "busy", "retry_after_s": 1}):
            with self.subTest(fault=fault):
                before = len(self.stub.seen("POST", "/v1/auth/device"))
                self.stub.fault("/v1/auth/device", method="POST", **fault)
                r = self.c2("whoami")
                self.assertEqual(r.code, 1, r.out)
                self.assertContract(r)
                self.assertEqual(r.next, "c2 whoami")
                posts = self.stub.seen("POST", "/v1/auth/device")[before:]
                self.assertEqual(len(posts), 1)
                self.assertNotIn("idempotency-key", posts[0]["headers"])
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "pending.json")))

    def test_device_request_carries_a_clean_device_name(self) -> None:
        self.c2("login")
        body = self.stub.seen("POST", "/v1/auth/device")[0]["body"]
        # already in the form the API keeps: letters, digits and . _ - only, 40 at most
        self.assertRegex(body.get("device_name", ""), r"^[A-Za-z0-9._-]{1,40}$")
        self.assertNotIn("device_code", json.dumps(body))

    def test_device_request_sends_only_a_known_agent(self) -> None:
        for extra, want in (({"CLAUDECODE": None, "COPILOT_MODEL": "gpt"}, "copilot"),
                            ({"CLAUDECODE": None, "AI_AGENT": "Some Bot"}, None)):
            with self.subTest(extra=extra):
                before = len(self.stub.seen("POST", "/v1/auth/device"))
                r = self.c2("login", env=self.env(**extra))
                self.assertEqual(r.code, 3, r.out)
                post = self.stub.seen("POST", "/v1/auth/device")[before]
                self.assertEqual(post["body"].get("agent"), want)
                ua = post["headers"]["user-agent"]
                self.assertTrue(ua.endswith(f"; agent: {want})") if want else "agent:" not in ua, ua)
                os.remove(os.path.join(self.cfg, "pending.json"))

    def test_signed_in_as_the_accounts_email(self) -> None:
        self.c2("whoami")
        self.stub.approve()
        r = self.c2("whoami")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertIn("note: Signed in as ada@example.com. The key is saved in ", r.err)
        self.assertEqual(r.field("account"), "ada@example.com")
        self.assertNotIn("ada@example.com", r.next or "")
        with open(os.path.join(self.cfg, "credentials.json"), encoding="utf-8") as f:
            entry = json.load(f)["entries"][self.stub.url]
        self.assertEqual(entry["email"], "ada@example.com")

    def test_a_link_being_made_at_once_is_tried_once_more(self) -> None:
        # 429 device_pending with retry_after_s 1: another link from this address was being made at that moment
        busy = {"limit": {"name": "device_pending", "max": 5, "window": "at once"}}
        self.stub.fault("/v1/auth/device", method="POST", status=429, code="rate_limit_exceeded", retry_after_s=1,
                        message="Another sign-in link from this address is being created right now. Try again in a second.", more=busy)
        r = self.c2("login")
        self.assertEqual(r.code, 3, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 2)
        # twice in a row: tried once more only, then reported with the API's words
        os.remove(os.path.join(self.cfg, "pending.json"))
        self.stub.fault("/v1/auth/device", method="POST", times=2, status=429, code="rate_limit_exceeded", retry_after_s=1,
                        message="Another sign-in link from this address is being created right now. Try again in a second.", more=busy)
        r = self.c2("login")
        self.assertEqual(r.code, 1, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "rate_limit_exceeded")
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 4)
        self.assertEqual(r.next, "c2 login")

    def test_a_long_limit_on_new_links_is_not_waited_out(self) -> None:
        for name in ("device_pending", "device_codes", "device_codes_wide"):
            with self.subTest(limit=name):
                before = len(self.stub.seen("POST", "/v1/auth/device"))
                self.stub.fault("/v1/auth/device", method="POST", status=429, code="rate_limit_exceeded", retry_after_s=540,
                                message="Rate limit reached: 30 new sign-in links per 10 minutes from one network. Try again in 9 minutes.",
                                more={"limit": {"name": name, "max": 30, "window": "10 minutes"}})
                r = self.c2("deploy", "acme/receipts-9b")
                self.assertEqual(r.code, 1, r.out)
                self.assertContract(r)
                self.assertEqual(r.field("error"), "rate_limit_exceeded")
                self.assertEqual(r.field("retry_after"), "540 s")
                self.assertEqual(r.next, "c2 deploy acme/receipts-9b")
                self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")) - before, 1)

    def test_link_sign_in_off_points_to_c2_api_key(self) -> None:
        off = {"person": {"link": "https://www.cerebellumlabs.ai/cloud/keys/",
                          "ask": "Link sign-in is off right now. Create a management key on the Keys page of the Cerebellum Cloud console "
                                 "and give it to me as the environment variable C2_API_KEY, not in chat."}}
        self.stub.fault("/v1/auth/device", method="POST", status=503, code="management_api_off", retry_after_s=300, next=off,
                        message="Link sign-in is switched off on this server for now. A person can create a management key on the Keys page instead.")
        for json_mode in (False, True):
            with self.subTest(json_mode=json_mode):
                if json_mode:
                    self.stub.fault("/v1/auth/device", method="POST", status=503, code="management_api_off", retry_after_s=300, next=off,
                                    message="Link sign-in is switched off.")
                r = self.c2("deploy", "acme/receipts-9b", *(["--json"] if json_mode else []))
                self.assertEqual(r.code, 3, r.out)
                self.assertContract(r, json_mode=json_mode)
                if json_mode:
                    self.assertEqual(r.json["error"]["code"], "management_api_off")
                    self.assertEqual(r.json["next"]["person"]["link"], "https://www.cerebellumlabs.ai/cloud/keys/")
                    continue
                self.assertEqual(r.field("error"), "management_api_off")
                self.assertEqual(r.field("hint"), "Sign-in by link is off. A management key in C2_API_KEY works without it (c2 guide auth).")
                self.assertEqual(r.field("link"), "https://www.cerebellumlabs.ai/cloud/keys/")
                self.assertEqual(r.next, "c2 deploy acme/receipts-9b")
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "pending.json")))

    def test_management_api_off_on_collect_keeps_the_apis_words(self) -> None:
        self.c2("whoami")
        self.stub.approve()
        self.stub.fault("/v1/auth/token", method="POST", status=503, code="management_api_off", retry_after_s=300,
                        message="The management API is switched off for now. Calling models still works. Try again later.",
                        next={"person": {"link": "https://www.cerebellumlabs.ai/cloud/", "ask": "Use the Cerebellum Cloud console while the API is off."}})
        r = self.c2("whoami")
        self.assertEqual(r.code, 3, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "management_api_off")
        self.assertIsNone(r.field("hint"))  # no key helps while the whole management API is off: no C2_API_KEY hint
        self.assertEqual(r.field("link"), "https://www.cerebellumlabs.ai/cloud/")
        r = self.c2("whoami")  # back on: the approved code is still collected
        self.assertEqual(r.code, 0, r.out)

    def test_login_in_json(self) -> None:
        r = self.c2("login", "--json")
        self.assertEqual(r.code, 3)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["next"]["run"], "c2 login")
        self.assertGreater(r.json["expires_in"], 500)
        self.stub.approve()
        r = self.c2("login", "--json")
        self.assertEqual(r.code, 0)
        self.assertEqual(r.json["status"], "signed_in")

    def test_parallel_first_runs_show_one_link(self) -> None:
        self.stub.fault("/v1/auth/device", method="POST", sleep=1.0)  # a slow answer widens the race
        ps = [subprocess.Popen([sys.executable, "-m", "c2", "whoami"], cwd=self.work, env=self.env(), stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True) for _ in range(6)]
        outs = [p.communicate(timeout=120) for p in ps]
        self.assertEqual([p.returncode for p in ps], [3] * 6, outs)
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 1, outs)
        self.assertEqual(len(self.stub.devices), 1)
        links = {next(ln for ln in o.splitlines() if ln.startswith("link: ")) for o, _ in outs}
        self.assertEqual(len(links), 1, links)
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "pending.lock")))
        with self.stub.lock:  # the person approves right after the six polls: the next poll would be too soon
            for d in self.stub.devices.values():
                d["status"] = "approved"
        r = self.c2("whoami")
        self.assertEqual(r.code, 0, r.out + r.err)  # slow_down: c2 waits once and asks again

    def test_parallel_collector_reuses_the_saved_key(self) -> None:
        self.c2("whoami")
        self.stub.approve()
        pending = os.path.join(self.cfg, "pending.json")
        with open(pending, encoding="utf-8") as f:
            saved_pending = f.read()
        self.assertEqual(self.c2("whoami").code, 0)  # this run collects the key
        with open(pending, "w", encoding="utf-8") as f:  # a second run still holding the same (now used) code
            f.write(saved_pending)
        r = self.c2("whoami")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 1)


class SavedKeys(CliTest):
    def test_revoked_saved_key_is_dropped_and_sign_in_starts_again(self) -> None:
        self.signed_in()
        self.stub.revoke_all()
        r = self.c2("status")
        self.assertEqual(r.code, 3, r.out)
        self.assertContract(r)
        self.assertIn("The saved key was refused", r.err)
        self.assertEqual(r.next, "c2 status")
        self.stub.approve()
        r = self.c2("status")
        self.assertEqual(r.code, 0, r.out)

    def test_expired_saved_key_is_never_sent(self) -> None:
        self.signed_in()
        path = os.path.join(self.cfg, "credentials.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["entries"][self.stub.url]["expires_at"] = "2020-01-01T00:00:00Z"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        n = len(self.stub.requests)
        r = self.c2("status")
        self.assertEqual(r.code, 3)
        self.assertIn("expired", r.err)
        self.assertTrue(all("authorization" not in x["headers"] for x in self.stub.requests[n:]))

    def test_logout_revokes_and_removes(self) -> None:
        key = self.signed_in()
        r = self.c2("logout")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.field("revoked"), "yes")
        self.assertEqual(r.next, "c2 --help")  # not c2 login: signing back in is not the obvious next step
        self.assertTrue(self.stub.keys[key]["revoked"])
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "credentials.json")))
        r = self.c2("logout")
        self.assertEqual(r.code, 0)
        self.assertTrue((r.field("signed_out") or "").startswith("already"))

    def test_logout_removes_the_key_even_when_the_api_fails(self) -> None:
        self.signed_in()
        self.stub.fault("/v1/keys/current", status=500, times=5, message="Down.")
        r = self.c2("logout")
        self.assertEqual(r.code, 0)
        self.assertTrue((r.field("revoked") or "").startswith("no (server_error)"))
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "credentials.json")))


class EnvironmentKey(CliTest):
    def test_c2_api_key_wins_and_is_never_saved(self) -> None:
        key = self.stub.add_key("management")
        r = self.c2("whoami", C2_API_KEY=key)
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("key_source"), "C2_API_KEY")
        self.assertFalse(os.path.exists(os.path.join(self.cfg, "credentials.json")))
        self.assertEqual(self.stub.seen("GET", "/v1/account")[0]["headers"]["authorization"], f"Bearer {key}")

    def test_c2_api_key_wins_over_a_saved_key(self) -> None:
        saved = self.signed_in()
        env_key = self.stub.add_key("management")
        self.c2("whoami", C2_API_KEY=env_key)
        self.assertEqual(self.stub.requests[-1]["headers"]["authorization"], f"Bearer {env_key}")
        self.assertNotEqual(saved, env_key)

    def test_invalid_env_key_is_not_replaced_by_sign_in(self) -> None:
        r = self.c2("status", C2_API_KEY="cb_mk_" + "x" * 32)
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "invalid_api_key")
        self.assertIn("C2_API_KEY", r.field("hint") or "")
        self.assertEqual(r.field("link"), "https://www.cerebellumlabs.ai/cloud/keys/")
        self.assertEqual(self.stub.seen("POST", "/v1/auth/device"), [])

    def test_inference_key_on_a_management_command(self) -> None:
        key = self.stub.add_key("inference")
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        r = self.c2("deploy", "acme/other", C2_API_KEY=key)
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "key_scope")
        self.assertEqual(r.next, "c2 deploy acme/other")
        # but it can call models and read their endpoint
        self.assertEqual(self.c2("invoke", "receipts-9b", "hi", C2_API_KEY=key).code, 0)
        self.assertEqual(self.c2("env", "receipts-9b", C2_API_KEY=key).code, 0)
        r = self.c2("status", C2_API_KEY=key)
        self.assertEqual(r.code, 0)
        self.assertEqual(r.field("balance"), "unknown (it needs a management key)")

    def test_inference_key_lists_ready_models_when_it_may_not_list_all(self) -> None:
        sk = self.stub.add_key("inference")
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.stub.add_model("other-9b", "acme/other-9b", plan="stall")
        self.stub.fault("/v1/models", method="GET", status=403, code="key_scope", message="This route needs a management key.")
        r = self.c2("status", C2_API_KEY=sk)
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r)
        self.assertIn("receipts-9b", r.out)
        self.assertNotIn("other-9b", r.out)
        self.assertEqual(r.field("note"), "This key lists ready models only; a management key lists every model and the balance.")
        self.assertEqual(r.field("balance"), "unknown (it needs a management key)")
        self.assertEqual(r.next, "c2 invoke receipts-9b \"Say hello\"")
        gets = [x["query"] for x in self.stub.seen("GET", "/v1/models") if x["path"] == "/v1/models"]
        self.assertEqual(gets, [{"status": "all"}, {}])

    def test_env_key_with_control_characters_is_refused_locally(self) -> None:
        r = self.c2("status", C2_API_KEY="cb_mk_abc\r\nX-Evil: 1")
        self.assertEqual(r.code, 1)
        self.assertEqual(r.field("error"), "invalid_api_key")
        self.assertEqual(self.stub.requests, [])


@unittest.skipIf(sys.platform == "win32", "pty is POSIX only")
@unittest.skipIf(sys.platform == "win32", "a pty is POSIX only")
class TerminalSignIn(CliTest):
    def in_pty(self, *args: str, env: dict, timeout: float = 90) -> tuple:
        import pty

        main, sub = pty.openpty()
        p = subprocess.Popen([sys.executable, "-m", "c2", *args], stdin=sub, stdout=sub, stderr=sub, env=env, cwd=self.work)
        os.close(sub)
        out = b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            ready, _, _ = select.select([main], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(main, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if p.poll() is not None and not ready:
                break
        p.wait(10)
        os.close(main)
        return p.returncode, out.decode("utf-8", "replace").replace("\r\n", "\n")

    def person_env(self, **extra: str) -> dict:
        env = self.env(**extra)
        env.pop("CLAUDECODE", None)  # a person, no agent
        return env

    def test_person_at_a_terminal_waits_and_carries_on(self) -> None:
        self.stub.approve_after_polls = 2
        code, text = self.in_pty("whoami", env=self.person_env())
        self.assertEqual(code, 0, text)
        self.assertIn("Sign in to Cerebellum Cloud: open this link and press Approve.", text)
        lines = text.splitlines()
        link = next((ln for ln in lines if "/cloud/device/?code=" in ln), "")
        code_line = next((ln for ln in lines if "Code: " in ln), "")
        # the link and the code indented under the sentence, the code (typed on another network) beside the link
        self.assertRegex(link, r"^  https://www\.cerebellumlabs\.ai/cloud/device/\?code=[A-Z]{4}-[A-Z]{4}$")
        self.assertEqual(code_line, f"  Code: {link[-9:]} (if the page asks for it)")
        self.assertIn("note: Signed in as ada@example.com.", text)
        self.assertIn("account: ada@example.com", text)
        self.assertNotIn("status: needs_person", text)
        self.assertTrue(text.rstrip().splitlines()[-1].startswith("next: "))
        for secret in list(self.stub.keys) + list(self.stub.devices):
            self.assertNotIn(secret, text)

    def fake_browser(self) -> tuple:
        """A stand-in for the browser: a script that writes the link it was given into a file."""
        seen = os.path.join(self.tmp, "browser-opened")
        script = os.path.join(self.tmp, "fake-browser")
        with open(script, "w") as f:
            f.write(f'#!/bin/sh\nprintf "%s" "$1" > "{seen}"\n')
        os.chmod(script, 0o700)
        return script, seen

    def test_person_at_a_terminal_gets_the_page_opened(self) -> None:
        script, seen = self.fake_browser()
        self.stub.approve_after_polls = 2
        code, text = self.in_pty("whoami", env=self.person_env(C2_NO_BROWSER="", BROWSER=script))
        self.assertEqual(code, 0, text)
        self.assertIn("Sign in to Cerebellum Cloud: press Approve on the page that opened in your browser.", text)
        self.assertIn("If no page opened, open this link:", text)
        link = next((ln for ln in text.splitlines() if "/cloud/device/?code=" in ln), "")
        self.assertRegex(link, r"^  https://www\.cerebellumlabs\.ai/cloud/device/\?code=[A-Z]{4}-[A-Z]{4}$")  # still printed
        with open(seen) as f:
            self.assertEqual(f.read(), link.strip())
        self.assertIn("account: ada@example.com", text)

    def test_no_browser_when_asked_not_to(self) -> None:
        script, seen = self.fake_browser()
        self.stub.approve_after_polls = 1
        code, text = self.in_pty("whoami", env=self.person_env(C2_NO_BROWSER="1", BROWSER=script))
        self.assertEqual(code, 0, text)
        self.assertIn("Sign in to Cerebellum Cloud: open this link and press Approve.", text)
        self.assertFalse(os.path.exists(seen))

    def test_an_agent_on_a_terminal_never_opens_a_browser(self) -> None:
        script, seen = self.fake_browser()
        for marker in ({"CLAUDECODE": "1"}, {"CI": "true"}, {"AI_AGENT": "aider"}):
            env = self.person_env(C2_NO_BROWSER="", BROWSER=script)
            env.update(marker)
            code, text = self.in_pty("whoami", env=env)
            self.assertEqual(code, 3, text)
            self.assertIn("status: needs_person", text)
            self.assertNotIn("\x1b]8;;", text)
            self.assertFalse(os.path.exists(seen), marker)

    def test_no_browser_without_a_terminal_or_with_json(self) -> None:
        script, seen = self.fake_browser()
        env = self.person_env(C2_NO_BROWSER="", BROWSER=script)
        r = self.c2("whoami", env=env)  # pipes, not a terminal
        self.assertEqual(r.code, 3, r.out + r.err)
        self.assertFalse(os.path.exists(seen))
        code, text = self.in_pty("whoami", "--json", env=env)
        self.assertEqual(code, 3, text)
        self.assertFalse(os.path.exists(seen))

    def test_link_is_clickable_where_the_terminal_can(self) -> None:
        self.stub.approve_after_polls = 1
        code, text = self.in_pty("whoami", env=self.person_env(TERM_PROGRAM="iTerm.app", TERM="xterm-256color"))
        self.assertEqual(code, 0, text)
        self.assertRegex(text, r"\x1b\]8;;(https://www\.cerebellumlabs\.ai/cloud/device/\?code=[A-Z]{4}-[A-Z]{4})\x1b\\\1\x1b\]8;;\x1b\\")
        self.stub.approve_after_polls = 1
        self.c2("logout", env=self.person_env())
        code, text = self.in_pty("whoami", env=self.person_env(TERM_PROGRAM="Apple_Terminal", TERM="xterm-256color"))
        self.assertEqual(code, 0, text)
        self.assertNotIn("\x1b]8;;", text)

    def test_approval_after_the_command_budget_still_signs_in(self) -> None:
        # the clock is shortened: a 4 s command budget stands for the real 50 s, approval at ~7 s for one at ~60 s
        self.stub.device_interval = 1
        timer = threading.Timer(7.0, self.stub.approve)
        timer.start()
        self.addCleanup(timer.cancel)
        t0 = time.time()
        code, text = self.in_pty("whoami", env=self.person_env(_C2_BUDGET_S="4"))
        self.assertEqual(code, 0, text)
        self.assertGreaterEqual(time.time() - t0, 7)
        self.assertIn("account: ada@example.com", text)  # the command ran after the approval, on a fresh budget
        self.assertNotIn("error:", text)
