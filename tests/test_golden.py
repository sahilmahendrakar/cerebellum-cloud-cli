"""The golden path end to end, in text and JSON, and running every step again."""

from __future__ import annotations

import os
import re

from tests.base import CliTest


class GoldenPath(CliTest):
    def test_sign_in_deploy_wait_invoke_env(self) -> None:
        # 1. no sign-in: a link for a person, exit 3, and the same command as next:
        r = self.c2("deploy", "acme/receipts-9b")
        self.assertEqual(r.code, 3, r.out)
        self.assertContract(r)
        self.assertEqual(r.lines[0], "status: needs_person")
        # the code is shown as well as the link: from another network the page asks the person to type it
        code = r.field("code") or ""
        self.assertRegex(code, r"^[A-Z]{4}-[A-Z]{4}$")
        self.assertEqual(r.field("ask"), f"Open the link and press Approve. If the page asks for a code, it is {code}. "
                                         "New here? Sign up on the same page.")
        self.assertEqual(r.field("link"), f"https://www.cerebellumlabs.ai/cloud/device/?code={code}")
        self.assertEqual([ln.split(":")[0] for ln in r.lines], ["status", "ask", "link", "code", "expires_in", "next"])
        self.assertEqual(r.field("expires_in"), "10 min")
        self.assertEqual(r.next, "c2 deploy acme/receipts-9b")
        self.assertEqual(self.stub.seen("POST", "/v1/models"), [])
        device = self.stub.seen("POST", "/v1/auth/device")[0]
        self.assertEqual(device["body"]["agent"], "claude-code")
        self.assertTrue(device["body"]["client"].startswith("c2-cli/"))
        self.assertIn("(python ", device["headers"]["user-agent"])
        self.assertTrue(device["headers"]["user-agent"].endswith("; agent: claude-code)"))

        # 2. the person approves; the same command signs in and deploys in one run
        self.stub.approve()
        r = self.c2("deploy", "acme/receipts-9b")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.lines[:7], [
            "model: receipts-9b",
            "detected: full fine-tune of Qwen3.5 9B (9.65B parameters)",
            "weights: safetensors, bf16, 18.1 GB",
            "engine: vLLM",
            "size: Small",
            "price: $0.75 in, $2.25 out per 1M tokens",
            "status: importing (step 2 of 5: copying weights, 6.2 of 18.1 GB)",
        ])
        self.assertEqual(r.next, "c2 status receipts-9b --wait")
        self.assertIn("Signed in", r.err)
        self.assertEqual(len(self.stub.seen("POST", "/v1/models")), 1)

        # 3. wait until ready: steps on stderr, the endpoint on stdout
        r = self.c2("status", "receipts-9b", "--wait")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("status"), "ready (3 min 52 s)")
        self.assertEqual(r.field("base_url"), "https://api.cerebellumlabs.ai/v1")
        self.assertEqual(r.field("context_length"), "262144")
        self.assertEqual(r.field("features"), "tool calling, thinking")
        self.assertEqual(r.field("cold_start"), "about 10-20 s, longer when GPUs are scarce")
        self.assertEqual(r.field("test"), 'c2 invoke receipts-9b "Say hello"')
        self.assertEqual(r.next, "c2 env receipts-9b --write .env")
        steps = [ln for ln in r.err.splitlines() if ln.startswith("[")]
        self.assertEqual([re.sub(r"^\[\d+:\d\d\] ", "", s) for s in steps], [
            "step 2 of 5: copying weights, 6.2 of 18.1 GB", "step 3 of 5: checking the files",
            "step 4 of 5: starting the engine", "step 5 of 5: warming up"])

        # 4. one test request
        r = self.c2("invoke", "receipts-9b", "Say hello")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("answer"), "Hello! How can I help?")
        self.assertRegex(r.field("tokens") or "", r"^12 in, 9 out   cost: \$0\.000029   first_token: \d+\.\d s$")
        self.assertEqual(r.next, "c2 env receipts-9b --write .env")
        chat = self.stub.seen("POST", "/v1/chat/completions")[0]["body"]
        self.assertEqual(chat["stream"], True)
        self.assertEqual(chat["stream_options"], {"include_usage": True})
        self.assertEqual(chat["max_tokens"], 256)

        # 5. wire it into an app
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.lines, [
            "wrote: .env (CEREBELLUM_API_KEY, CEREBELLUM_BASE_URL, CEREBELLUM_MODEL)",
            'key: created "receipts-9b-app", inference only, not shown',
            "gitignore: not in a git repository",
            "next: c2 guide call",
        ])
        with open(os.path.join(self.work, ".env"), encoding="utf-8") as f:
            text = f.read()
        self.assertRegex(text, r"CEREBELLUM_API_KEY=cb_sk_[A-Za-z0-9]{32}\n")
        self.assertIn("CEREBELLUM_BASE_URL=https://api.cerebellumlabs.ai/v1\n", text)
        self.assertIn("CEREBELLUM_MODEL=receipts-9b\n", text)
        if os.name != "nt":
            self.assertEqual(os.stat(os.path.join(self.work, ".env")).st_mode & 0o777, 0o600)
        self.assertEqual(self.stub.seen("POST", "/v1/keys")[0]["body"], {"name": "receipts-9b-app"})
        self.assertTrue(self.stub.seen("POST", "/v1/keys")[0]["headers"].get("idempotency-key"))

    def test_golden_path_json(self) -> None:
        r = self.c2("deploy", "acme/receipts-9b", "--json")
        self.assertEqual(r.code, 3)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["status"], "needs_person")
        self.assertEqual(r.json["next"]["run"], "c2 deploy acme/receipts-9b")
        person = r.json["next"]["person"]
        self.assertEqual(set(person), {"ask", "link", "code"})
        self.assertRegex(person["code"], r"^[A-Z]{4}-[A-Z]{4}$")
        self.assertIn(person["code"], person["ask"])
        self.assertTrue(person["link"].endswith(f"?code={person['code']}"))
        self.stub.approve()
        r = self.c2("deploy", "acme/receipts-9b", "--wait", "--json")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["status"], "ready")
        self.assertEqual(r.json["model"]["name"], "receipts-9b")
        self.assertEqual(r.json["next"], {"run": "c2 env receipts-9b --write .env"})
        self.assertEqual(r.err.count("[0:"), 0, "no progress lines in JSON mode")
        r = self.c2("invoke", "receipts-9b", "Say hello", "--json")
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["answer"], "Hello! How can I help?")
        self.assertAlmostEqual(r.json["cost_usd"], 12 * 0.75 / 1e6 + 9 * 2.25 / 1e6)
        r = self.c2("env", "receipts-9b", "--write", ".env", "--json")
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["variables"], ["CEREBELLUM_API_KEY", "CEREBELLUM_BASE_URL", "CEREBELLUM_MODEL"])
        self.assertTrue(r.json["key"]["created"])


class RunAgain(CliTest):
    def test_deploy_twice_finds_the_same_model(self) -> None:
        self.signed_in()
        first = self.c2("deploy", "acme/receipts-9b")
        second = self.c2("deploy", "acme/receipts-9b")
        self.assertEqual((first.code, second.code), (0, 0))
        self.assertContract(second)
        self.assertEqual(len(self.stub.models), 1)
        self.assertEqual(second.field("model"), "receipts-9b")
        self.assertNotIn("name_taken", second.out)
        self.c2("status", "receipts-9b", "--wait")
        third = self.c2("deploy", "acme/receipts-9b")
        self.assertEqual(third.field("status"), "ready (3 min 52 s)")
        self.assertEqual(third.next, "c2 env receipts-9b --write .env")
        # every POST /v1/models carried its own Idempotency-Key
        keys = [x["headers"].get("idempotency-key") for x in self.stub.seen("POST", "/v1/models")]
        self.assertEqual(len(set(keys)), 3)

    def test_env_twice_keeps_the_key(self) -> None:
        self.signed_in()
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.c2("env", "receipts-9b", "--write", ".env")
        with open(os.path.join(self.work, ".env"), encoding="utf-8") as f:
            before = f.read()
        r = self.c2("env", "receipts-9b", "--write", ".env")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.field("wrote"), ".env (already up to date)")
        self.assertEqual(r.field("key"), "kept the existing key (--new-key makes a new one)")
        with open(os.path.join(self.work, ".env"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(len(self.stub.seen("POST", "/v1/keys")), 1)
        r = self.c2("env", "receipts-9b", "--write", ".env", "--new-key")
        self.assertEqual(r.code, 0)
        self.assertIn("the old key stays active", r.field("key") or "")
        self.assertEqual(len(self.stub.seen("POST", "/v1/keys")), 2)
        with open(os.path.join(self.work, ".env"), encoding="utf-8") as f:
            self.assertNotEqual(f.read(), before)

    def test_login_twice(self) -> None:
        self.signed_in()
        r = self.c2("login")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.field("signed_in"), "yes, through saved sign-in")
        self.assertEqual(r.field("account"), "ada@example.com")
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 1)

    def test_pending_link_is_shown_again_not_replaced(self) -> None:
        a = self.c2("status")
        b = self.c2("status")
        self.assertEqual((a.code, b.code), (3, 3))
        self.assertEqual(a.field("link"), b.field("link"))
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/device")), 1)
        self.assertEqual(len(self.stub.seen("POST", "/v1/auth/token")), 1)
        self.assertEqual(b.next, "c2 status")

    def test_delete_twice(self) -> None:
        self.signed_in()
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        r = self.c2("delete", "receipts-9b", "--yes")
        self.assertEqual((r.code, r.field("deleted")), (0, "receipts-9b"))
        r = self.c2("delete", "receipts-9b", "--yes")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertTrue((r.field("deleted") or "").startswith("no: there is no model called receipts-9b"))

    def test_keys_create_twice_keeps_the_key(self) -> None:
        self.signed_in()
        r = self.c2("keys", "create", "prod", "--write", "prod.env")
        self.assertEqual(r.code, 0, r.out)
        r = self.c2("keys", "create", "prod", "--write", "prod.env")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertTrue((r.field("key") or "").startswith("kept"))
        self.assertEqual(len(self.stub.seen("POST", "/v1/keys")), 1)
