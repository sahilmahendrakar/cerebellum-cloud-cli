"""Every command, every exit code, and every documented error code, in text and JSON."""

from __future__ import annotations

import os

from tests.base import CliTest

SITE = "https://www.cerebellumlabs.ai"


class Signed(CliTest):
    def setUp(self) -> None:
        super().setUp()
        self.key = self.stub.add_key("management", name="ci")

    def run_c2(self, *args: str, **extra: str):
        return self.c2(*args, C2_API_KEY=self.key, **extra)


class Deploy(Signed):
    def test_needs_review_stops_and_names_the_review_command(self) -> None:
        r = self.run_c2("deploy", "acme/mistral-review", "--wait")
        self.assertEqual(r.code, 3, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("status"), "needs_review")
        self.assertIsNone(r.field("error"))
        self.assertTrue((r.field("message") or "").startswith("This model can't deploy automatically."), r.out)
        self.assertEqual(r.lines[-2:], ["ask: Ask the person whether to submit this model for review.",
                                        "next: c2 deploy acme/mistral-review --request-review"])
        r = self.run_c2("status", "mistral-review")  # the same question, from the model's own fields
        self.assertEqual(r.code, 3, r.out)
        self.assertEqual(r.next, "c2 deploy acme/mistral-review --name mistral-review --request-review")
        r = self.run_c2("deploy", "acme/mistral-review", "--request-review")
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("status"), "requested")
        self.assertEqual(r.next, "c2 status mistral-review")
        self.assertEqual(self.stub.seen("POST", "/v1/models")[-1]["body"]["request_review"], True)

    def test_needs_review_json(self) -> None:
        r = self.run_c2("deploy", "acme/mistral-review", "--json")
        self.assertEqual(r.code, 3)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["status"], "needs_person")
        self.assertEqual(r.json["model"]["status"], "needs_review")
        self.assertFalse(r.json["ok"])
        self.assertEqual(r.json["next"], {"run": "c2 deploy acme/mistral-review --request-review",
                                          "person": {"ask": "Ask the person whether to submit this model for review.", "link": ""}})

    def test_blocked_repo_lists_each_blocker(self) -> None:
        r = self.run_c2("deploy", "acme/blocked-9b")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("status"), "failed")
        self.assertEqual(r.field("error"), "not_deployable")
        self.assertEqual(r.field("blocker"), "remote_code: The model needs trust_remote_code, which we don't run.")
        self.assertEqual(r.next, "c2 deploy acme/blocked-9b")

    def test_private_repo_needs_hugging_face(self) -> None:
        self.stub.hf_linked = False
        r = self.run_c2("deploy", "acme/private-9b")
        self.assertEqual(r.code, 3, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "repo_not_found")
        self.assertEqual(r.field("link"), f"{SITE}/cloud/auth/hf/link/?next=%2Fcloud%2Fdevice%2F")
        self.assertEqual(r.next, "c2 deploy acme/private-9b")
        # the repo exists, so nothing tells the agent to check its name
        self.assertEqual(r.field("hint"), "The repo is private. Connect Hugging Face with an account that can read it, using the link, "
                                          "then send the same request again.")
        self.assertNotIn("repo name", r.out)

    def test_a_repo_that_may_not_exist_says_to_check_the_name(self) -> None:
        self.stub.hf_linked = False
        r = self.run_c2("deploy", "acme/missing-9b")
        self.assertEqual(r.code, 3, r.out)
        self.assertEqual(r.field("error"), "repo_not_found")
        self.assertTrue((r.field("hint") or "").startswith("Check the repo name."), r.out)

    def test_private_repo_seen_through_status_names_the_deploy(self) -> None:
        # after the person connects Hugging Face, the deploy runs again: status alone would only show the failure
        self.stub.hf_linked = False
        self.run_c2("deploy", "acme/private-9b")
        for args in (("status", "private-9b"), ("status", "private-9b", "--wait")):
            r = self.run_c2(*args)
            self.assertEqual(r.code, 3, r.out)
            self.assertContract(r)
            self.assertEqual(r.field("error"), "repo_not_found")
            self.assertEqual(r.field("link"), f"{SITE}/cloud/auth/hf/link/?next=%2Fcloud%2Fdevice%2F")
            self.assertEqual(r.next, "c2 deploy acme/private-9b --name private-9b")

    def test_redeploy_from_status_keeps_the_name_whatever_the_api_naming_rule(self) -> None:
        # the model was deployed under a name the API would not pick by itself (its rule differs from any copy)
        self.stub.hf_linked = False
        self.stub.name_prefix = "v2-"
        self.run_c2("deploy", "acme/private-9b", "--name", "private-9b")
        r = self.run_c2("status", "private-9b")
        self.assertEqual(r.code, 3, r.out)
        self.assertEqual(r.next, "c2 deploy acme/private-9b --name private-9b")
        # inspect: the API's suggested_name is its default, so the deploy it names needs no --name
        r = self.run_c2("inspect", "acme/receipts-9b-GGUF")
        self.assertEqual(r.next, "c2 deploy acme/receipts-9b-GGUF")

    def test_failed_deploy_retries_with_the_same_command(self) -> None:
        r = self.run_c2("deploy", "acme/flaky-9b", "--wait")
        self.assertEqual(r.code, 1, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("status"), "failed (step 4 of 5: starting the engine)")
        self.assertEqual(r.field("error"), "deploy_failed")
        self.assertEqual(r.next, "c2 deploy acme/flaky-9b --wait")  # the user's own command, run again
        r = self.run_c2("deploy", "acme/flaky-9b", "--wait")
        self.assertEqual(r.code, 0, r.out)
        self.assertTrue((r.field("status") or "").startswith("ready"))

    def test_name_taken(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        r = self.run_c2("deploy", "other/receipts-9b")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "name_taken")
        # the API's suggested_name, never a name c2 makes up or a placeholder
        self.assertEqual(r.next, "c2 deploy other/receipts-9b --name receipts-9b-2")
        self.stub.add_model("receipts-9b-2", "acme/receipts-9b")
        r = self.run_c2("deploy", "other/receipts-9b", "--name", "receipts-9b-2")
        self.assertEqual(r.next, "c2 deploy other/receipts-9b --name receipts-9b-2-2")  # the API's rule: a number is added
        # the suggestion skips every used name: receipts-9b-2 and -3 are taken, so the answer for receipts-9b is -4
        self.stub.add_model("receipts-9b-3", "acme/receipts-9b")
        r = self.run_c2("deploy", "other/receipts-9b")
        self.assertEqual(r.next, "c2 deploy other/receipts-9b --name receipts-9b-4")
        # running the suggestion works
        r = self.run_c2("deploy", "other/receipts-9b", "--name", "receipts-9b-4")
        self.assertEqual(r.code, 0, r.out)

    def test_name_taken_follows_the_apis_suggestion_only(self) -> None:
        for suggested, want in (("receipts-alt", "c2 deploy other/receipts-9b --name receipts-alt"), (None, "c2 status"),
                                ("Bad Name; rm", "c2 status")):
            with self.subTest(suggested=suggested):
                self.stub.fault("/v1/models", method="POST", status=409, code="name_taken", message="You already have a model called receipts-9b.",
                                next={"hint": "Pick another name, or delete the model that has this one."},
                                more={"param": "name", "name": "receipts-9b", "suggested_name": suggested})
                r = self.run_c2("deploy", "other/receipts-9b")
                self.assertEqual(r.code, 1, r.out)
                self.assertContract(r)
                self.assertEqual(r.next, want)

    def test_insufficient_credits_is_a_person_step(self) -> None:
        self.stub.credits = 0
        r = self.run_c2("deploy", "acme/receipts-9b")
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "insufficient_credits")
        self.assertEqual(r.field("link"), f"{SITE}/cloud/billing/")
        self.assertEqual(r.field("ask"), "Add credits to your Cerebellum Cloud account.")
        self.assertRegex(r.field("request_id") or "", r"^req_")
        self.assertEqual(r.next, "c2 deploy acme/receipts-9b")

    def test_waitlisted(self) -> None:
        r = self.run_c2("deploy", "acme/waitlist-9b", "--wait")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.field("status"), "waitlisted")
        self.assertIn("waitlist", r.field("hint") or "")
        self.assertEqual(r.field("note"), "Nothing can be run for this model now. It deploys when capacity opens, and that takes time; "
                                          "c2 status shows when it changes.")
        self.assertEqual(r.next, "c2 status waitlist-9b")
        self.run_c2("deploy", "acme/mistral-review")
        r = self.run_c2("deploy", "acme/mistral-review", "--request-review")
        self.assertEqual((r.code, r.field("status"), r.next), (0, "requested", "c2 status mistral-review"))
        self.assertTrue((r.field("note") or "").startswith("Nothing can be run for this model now. Cerebellum reviews it by hand"))
        self.assertNotRegex(r.out, r"\d+\s*(hours?|days?|minutes?)")  # no timing promise

    def test_paused_needs_a_person(self) -> None:
        m = self.stub.add_model("receipts-9b", "acme/receipts-9b")
        m.status = "paused"
        r = self.run_c2("status", "receipts-9b")
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        self.assertEqual(r.field("link"), f"{SITE}/cloud/billing/")
        self.assertEqual(r.next, "c2 status receipts-9b")

    def test_download_links_need_a_name_and_are_never_printed(self) -> None:
        link = "https://bucket.example.com/m.safetensors?X-Amz-Signature=deadbeefdeadbeef"
        r = self.run_c2("deploy", link)
        self.assertEqual(r.code, 2)
        self.assertNotIn("deadbeef", r.out + r.err)
        r = self.run_c2("deploy", link, "--name", "receipts")
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r)
        self.assertNotIn("deadbeef", r.out + r.err)
        self.assertEqual(self.stub.seen("POST", "/v1/models")[0]["body"]["source"], [link])
        self.stub.credits = 0
        r = self.run_c2("deploy", link, "--name", "other")
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        # the signed links are never echoed: next: is a safe command, and running the same one again is said in words
        self.assertEqual(r.next, "c2 status other")
        self.assertTrue((r.field("again") or "").startswith("Run the same command again."), r.out)
        self.assertNotIn("<", r.next)
        self.assertNotIn("deadbeef", r.out + r.err)

    def test_a_long_or_multi_line_prompt_is_not_echoed(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.stub.chat_error = "model_unavailable"
        for args, stdin in ((["invoke", "receipts-9b", "x" * 300], ""), (["invoke", "receipts-9b", "line one\nline two"], ""),
                            (["invoke", "receipts-9b", "-"], "from stdin"), (["invoke", "receipts-9b", "hi", "--system", "a\nb"], "")):
            with self.subTest(args=args[2:]):
                r = self.c2(*args, stdin=stdin, C2_API_KEY=self.key, _C2_BUDGET_S="5")
                self.assertEqual(r.code, 1, r.out)
                self.assertContract(r)
                self.assertEqual(r.next, "c2 status receipts-9b")
                self.assertTrue((r.field("again") or "").startswith("Run the same command again."), r.out)
        r = self.c2("invoke", "receipts-9b", "short one", C2_API_KEY=self.key, _C2_BUDGET_S="5")
        self.assertEqual(r.next, 'c2 invoke receipts-9b "short one"')  # short and one line: the user's own command
        self.assertIsNone(r.field("again"))

    def test_local_folder_is_a_usage_error(self) -> None:
        os.makedirs(os.path.join(self.work, "out", "checkpoint-500"))
        with open(os.path.join(self.work, "out", "checkpoint-500", "config.json"), "w") as f:
            f.write("{}")
        for src in ("./out/checkpoint-500", "out/checkpoint-500", "/tmp/model"):
            r = self.run_c2("deploy", src)
            self.assertEqual(r.code, 2, src)
            self.assertContract(r)
            self.assertIn("push it to a Hugging Face repo, or give an s3:// or gs:// path or download links", r.field("message") or "")
        self.assertEqual(self.stub.seen("POST", "/v1/models"), [])

    def test_name_and_revision_go_to_the_api(self) -> None:
        r = self.run_c2("deploy", "acme/receipts-9b@v2", "--name", "receipts-v2")
        self.assertEqual(r.code, 0, r.out)
        body = self.stub.seen("POST", "/v1/models")[0]["body"]
        self.assertEqual(body, {"source": "acme/receipts-9b@v2", "name": "receipts-v2", "wait": 20})


    def test_inspecting_first_then_prints_what_was_found(self) -> None:
        # the API answers the POST with `status: inspecting` (nothing known yet); deploy keeps reading the model
        self.stub.post_hold_s = 0.2
        self.stub.inspect_s = 2.5
        r = self.run_c2("deploy", "acme/receipts-9b")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("detected"), "full fine-tune of Qwen3.5 9B (9.65B parameters)")
        self.assertEqual(r.field("weights"), "safetensors, bf16, 18.1 GB")
        self.assertEqual(r.field("price"), "$0.75 in, $2.25 out per 1M tokens")
        self.assertTrue((r.field("status") or "").startswith("importing"), r.out)
        self.assertEqual(r.next, "c2 status receipts-9b --wait")
        self.assertTrue(any("wait" in x["query"] for x in self.stub.seen("GET", "/v1/models/receipts-9b")))

    def test_inspecting_first_then_blocked(self) -> None:
        self.stub.post_hold_s = 0.2
        self.stub.inspect_s = 1.5
        r = self.run_c2("deploy", "acme/blocked-9b")
        self.assertEqual(r.code, 1, r.out)
        self.assertEqual(r.field("error"), "not_deployable")

    def test_inspecting_past_the_budget_says_so(self) -> None:
        self.stub.post_hold_s = 0.2
        self.stub.inspect_s = 600
        r = self.run_c2("deploy", "acme/receipts-9b", _C2_BUDGET_S="8")
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("status"), "inspecting (step 1 of 5: reading the model)")
        self.assertIn("still reading the model", r.field("note") or "")
        self.assertIsNone(r.field("detected"))
        self.assertEqual(r.next, "c2 status receipts-9b --wait")


class Inspect(Signed):
    def test_gguf(self) -> None:
        r = self.run_c2("inspect", "acme/receipts-9b-GGUF")
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r)
        self.assertEqual(r.lines[:6], [
            "detected: full fine-tune of Qwen3.5 9B (9B parameters)",
            "weights: GGUF, Q4_K_M, 5.6 GB",
            "engine: llama.cpp",
            "size: Small",
            "price: $0.75 in, $2.25 out per 1M tokens",
            "cold_start: about 10-20 s, longer when GPUs are scarce",
        ])
        self.assertEqual(r.field("deploys"), "yes, at once")
        self.assertEqual(r.next, "c2 deploy acme/receipts-9b-GGUF")
        self.assertEqual(self.stub.seen("POST", "/v1/models"), [])

    def test_blocked(self) -> None:
        r = self.run_c2("inspect", "acme/blocked-9b")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("deploys"), "no")
        self.assertEqual(r.field("error"), "not_deployable")
        self.assertTrue((r.field("blocker") or "").startswith("no_chat_template: "))

    def test_needs_review(self) -> None:
        r = self.run_c2("inspect", "acme/mistral-review")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.field("deploys"), "needs review")
        self.assertEqual(r.next, "c2 deploy acme/mistral-review")  # which stops to ask the person

    def test_still_inspecting_exits_4(self) -> None:
        r = self.run_c2("inspect", "acme/slow-9b")
        self.assertEqual(r.code, 4)
        self.assertContract(r)
        self.assertEqual(r.next, "c2 inspect acme/slow-9b")


class Status(Signed):
    def test_list(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        r = self.run_c2("status")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.lines[:3], ["models:", "  NAME         STATUS  SIZE   PRICE IN/OUT PER 1M", "  receipts-9b  ready   Small  $0.75 / $2.25"])
        self.assertEqual(r.field("balance"), "$4.98")
        r = self.run_c2("status", "--json")
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["models"][0]["name"], "receipts-9b")

    def test_empty_list(self) -> None:
        r = self.run_c2("status")
        self.assertEqual((r.code, r.field("models"), r.next), (0, "none yet", "c2 guide deploy"))

    def test_unknown_model(self) -> None:
        r = self.run_c2("status", "nope")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "model_not_found")
        self.assertEqual(r.next, "c2 status")


class Invoke(Signed):
    def setUp(self) -> None:
        super().setUp()
        self.stub.add_model("receipts-9b", "acme/receipts-9b")

    def test_multi_line_answer_is_indented(self) -> None:
        self.stub.answer = "Line one\nLine two\n\nLine four"
        r = self.run_c2("invoke", "receipts-9b", "hi")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.lines[:4], ["answer: Line one", "  Line two", "", "  Line four"])

    def test_long_answer_is_cut(self) -> None:
        self.stub.answer = "\n".join(f"line {i}" for i in range(100))
        r = self.run_c2("invoke", "receipts-9b", "hi")
        self.assertContract(r)
        self.assertRegex(r.field("cut") or "", r"^\d+ more characters not shown$")
        self.assertLessEqual(len(r.lines), 30)

    def test_management_api_off_still_calls_the_model(self) -> None:
        # the API: "The management API is switched off for now. Calling models still works." Reading the model (for
        # its price) is a management call then, so invoke goes ahead without it
        self.stub.fault("/v1/models/receipts-9b", method="GET", status=503, code="management_api_off", retry_after_s=300,
                        message="The management API is switched off for now. Calling models still works. Try again later.",
                        next={"person": {"link": "https://www.cerebellumlabs.ai/cloud/", "ask": "Use the Cerebellum Cloud console while the API is off."}})
        r = self.run_c2("invoke", "receipts-9b", "hi")
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r)
        self.assertEqual(r.field("answer"), "Hello! How can I help?")
        self.assertNotIn("cost:", r.field("tokens") or "")
        # any other refusal of the read still stops the command
        self.stub.fault("/v1/models/receipts-9b", method="GET", status=404, code="model_not_found", message="No model or deploy with this name.")
        r = self.run_c2("invoke", "receipts-9b", "hi")
        self.assertEqual(r.code, 1, r.out)
        self.assertEqual(r.field("error"), "model_not_found")

    def test_prompt_from_stdin_and_options(self) -> None:
        r = self.run_c2("invoke", "receipts-9b", "-", "--system", "Be brief.", "--max-tokens", "16", stdin="What is 2+2?")
        self.assertEqual(r.code, 0)
        body = self.stub.seen("POST", "/v1/chat/completions")[0]["body"]
        self.assertEqual(body["messages"], [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "What is 2+2?"}])
        self.assertEqual(body["max_tokens"], 16)

    def test_model_not_ready(self) -> None:
        self.stub.add_model("moving", "acme/moving", plan="ready").status = "importing"
        r = self.run_c2("invoke", "moving", "hi")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "model_not_ready")
        self.assertEqual(r.next, "c2 status moving --wait")

    def test_sleeping_model_out_of_time_exits_4(self) -> None:
        self.stub.models["receipts-9b"].awake = False
        self.stub.first_token_delay = 4
        r = self.run_c2("invoke", "receipts-9b", "hi", _C2_BUDGET_S="2")
        self.assertEqual(r.code, 4, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "timeout")
        self.assertEqual(r.field("message"), "No answer yet. A sleeping model wakes on the first request; run the same command again.")
        self.assertEqual(r.field("cold_start"), "about 10-20 s, longer when GPUs are scarce")  # the API's words, not ours
        self.assertEqual(r.next, "c2 invoke receipts-9b hi")
        j = self.run_c2("invoke", "receipts-9b", "hi", "--json", _C2_BUDGET_S="2")
        self.assertEqual(j.code, 4)
        self.assertEqual((j.json["status"], j.json["error"]["code"], j.json["awake"]), ("no_answer", "timeout", False))

    def test_no_answer_claims_a_wake_only_when_the_api_said_asleep(self) -> None:
        self.stub.first_token_delay = 4
        for awake in (True, None):
            with self.subTest(awake=awake):
                self.stub.models["receipts-9b"].awake = awake
                r = self.run_c2("invoke", "receipts-9b", "hi", _C2_BUDGET_S="2")
                self.assertEqual(r.code, 4, r.out + r.err)
                self.assertContract(r)
                self.assertTrue((r.field("message") or "").startswith("No answer yet"), r.out)
                self.assertNotRegex(r.out.lower(), r"asleep|sleeping|wakes|waking|cold_start:")

    def test_keep_alive_comments_do_not_hold_it_past_the_budget(self) -> None:
        self.stub.models["receipts-9b"].awake = False
        self.stub.keepalive_s = 5
        r = self.run_c2("invoke", "receipts-9b", "hi", _C2_BUDGET_S="2")
        self.assertEqual(r.code, 4, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "timeout")
        self.assertIsNone(r.field("answer"))  # not an "(empty)" answer

    def test_stream_error(self) -> None:
        self.stub.answer = "one two three four five six"
        self.stub.stream_error = {"message": "The model stopped answering.", "type": "api_error", "code": "stream_interrupted"}
        r = self.run_c2("invoke", "receipts-9b", "hi")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "stream_interrupted")
        self.assertEqual(r.field("answer"), "one two three")


class Env(Signed):
    def setUp(self) -> None:
        super().setUp()
        self.stub.add_model("receipts-9b", "acme/receipts-9b")

    def test_without_write(self) -> None:
        r = self.run_c2("env", "receipts-9b")
        self.assertEqual(r.lines, ["base_url: https://api.cerebellumlabs.ai/v1", "model: receipts-9b", "next: c2 env receipts-9b --write .env"])
        self.assertEqual(self.stub.seen("POST", "/v1/keys"), [])


class Account(Signed):
    def test_whoami(self) -> None:
        r = self.run_c2("whoami")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.field("balance"), "$4.98 (free $4.98, paid $0.00)")
        self.assertEqual(r.field("hugging_face"), "linked as ada-hf")
        self.assertEqual(r.field("key"), 'management key "ci", no expiry')

    def test_usage(self) -> None:
        r = self.run_c2("usage", "--days", "2")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertEqual(r.field("total"), "3 requests, 41 in, 15 out, $0.000064")
        self.assertEqual(self.stub.seen("GET", "/v1/usage")[0]["query"], {"days": "2"})
        self.assertEqual(r.next, "c2 logs receipts-9b")

    def test_logs(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        r = self.run_c2("logs", "receipts-9b", "--errors", "--limit", "5")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertIn("context_length_exceeded", r.out)
        self.assertEqual(self.stub.seen("GET", "/v1/requests")[0]["query"], {"model": "receipts-9b", "limit": "5", "errors": "true"})
        self.assertEqual(r.next, "c2 guide errors")
        # the log keeps only the code: the hint quotes its guide entry and the model's context length, from the API
        self.assertEqual(r.field("hint"), "context_length_exceeded (the failed request): shorten the prompt or lower --max-tokens "
                                          "(c2 guide errors, Calling). receipts-9b takes 262,144 tokens in all: the prompt plus "
                                          "max_tokens must fit in that.")
        self.assertTrue(all(len(ln) <= 100 for ln in r.lines if ln.startswith("  ")), r.out)

    def failed_rows(self, *codes: str) -> None:
        self.stub.request_log = [
            {"object": "request", "id": f"req_{i}", "request_id": f"req_{i}", "created_at": "2026-12-04T10:04:00.000Z", "model": "m",
             "status": 400 if c == "context_length_exceeded" else 200 if not c else 502, "error_code": c or None, "stream": False,
             "input_tokens": None if c else 12, "output_tokens": None if c else 6, "cost_usd": None, "latency_ms": 35, "ttft_ms": None,
             "cold": False, "source": "api", "key_id": None} for i, c in enumerate(codes)]

    def test_logs_hint_names_the_most_frequent_error(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.failed_rows("timeout", "context_length_exceeded", "", "context_length_exceeded", "context_length_exceeded")
        r = self.run_c2("logs", "receipts-9b")
        self.assertEqual(r.code, 0, r.out)
        self.assertContract(r)
        self.assertTrue((r.field("hint") or "").startswith("context_length_exceeded (3 of 4 failed requests): shorten the prompt"), r.out)
        self.assertEqual(r.next, "c2 guide errors")
        j = self.run_c2("logs", "receipts-9b", "--json")
        self.assertEqual(j.json["top_error"], {"code": "context_length_exceeded", "count": 3, "guide": "shorten the prompt or lower --max-tokens"})

    def test_logs_hint_for_other_codes_needs_no_model_call(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        for codes, hint in ((("upstream_502", "upstream_502", "timeout"), "upstream_502 (2 of 3 failed requests): no answer (or a cut one): run "
                             "the same command again (c2 guide errors, Calling)."),
                            (("rate_limited",), "rate_limited (the failed request): wait retry_after, then run it again (c2 guide errors, Calling)."),
                            (("client_closed",), "client_closed (the failed request): see c2 guide errors.")):
            with self.subTest(codes=codes):
                self.failed_rows(*codes)
                before = len(self.stub.seen("GET", "/v1/models/"))
                r = self.run_c2("logs", "receipts-9b", "--errors")
                self.assertEqual(r.field("hint"), hint)
                self.assertEqual(len(self.stub.seen("GET", "/v1/models/")), before)

    def test_logs_hint_without_the_context_length_when_the_model_cant_be_read(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.stub.fault("/v1/models/receipts-9b", method="GET", status=500, code="server_error", times=5)
        r = self.run_c2("logs", "receipts-9b", "--errors")
        self.assertEqual(r.code, 0, r.out)
        self.assertEqual(r.field("hint"), "context_length_exceeded (the failed request): shorten the prompt or lower --max-tokens "
                                          "(c2 guide errors, Calling).")

    def test_logs_without_failures_has_no_hint(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        self.failed_rows("", "")
        r = self.run_c2("logs", "receipts-9b")
        self.assertIsNone(r.field("hint"))
        self.assertEqual(r.next, "c2 usage")

    def test_billing(self) -> None:
        r = self.run_c2("billing")
        self.assertEqual((r.code, r.field("balance")), (0, "$4.98 (free $4.98, paid $0.00)"))
        r = self.run_c2("billing", "add", "25")
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        self.assertEqual(r.field("link"), "https://checkout.stripe.com/c/pay/cs_test_a1b2c3")
        self.assertEqual(r.next, "c2 billing")
        r = self.run_c2("billing", "add", "2")
        self.assertEqual((r.code, r.field("error")), (1, "invalid_request"))
        self.stub.credits = 0  # out of credits: say how to add some, but don't make the checkout the next step
        r = self.run_c2("billing")
        self.assertEqual(r.code, 0)
        self.assertIn("c2 billing add 5 makes a checkout link", r.field("hint") or "")
        self.assertEqual(r.next, "c2 status")

    def test_link_huggingface(self) -> None:
        r = self.run_c2("link", "hf")
        self.assertEqual((r.code, r.field("hugging_face")), (0, "linked as ada-hf"))
        self.stub.hf_linked = False
        r = self.run_c2("link", "huggingface")
        self.assertEqual(r.code, 3)
        self.assertContract(r)
        self.assertEqual(r.next, "c2 link huggingface")

    def test_keys(self) -> None:
        r = self.run_c2("keys", "list")
        self.assertEqual(r.code, 0)
        self.assertContract(r)
        self.assertIn("ci", r.out)
        self.assertEqual(r.next, "c2 status")  # never a revoke
        inference = self.stub.add_key("inference", name="old")
        kid = self.stub.keys[inference]["id"]
        r = self.run_c2("keys", "revoke", kid)
        self.assertEqual((r.code, r.field("revoked")), (0, kid))
        self.assertTrue(self.stub.keys[inference]["revoked"])
        other = self.stub.add_key("management", name="laptop")
        r = self.run_c2("keys", "revoke", self.stub.keys[other]["id"])
        self.assertEqual((r.code, r.field("error")), (3, "key_scope"))  # only a person revokes another management key
        r = self.run_c2("keys", "revoke", self.stub.keys[self.key]["id"])
        self.assertEqual((r.code, r.field("error")), (1, "key_scope"))
        r = self.run_c2("keys", "revoke", "00000000-0000-0000-0000-000000000000")
        self.assertEqual((r.code, r.field("error"), r.next), (1, "key_not_found", "c2 keys list"))

    def test_delete_without_yes_deletes_nothing(self) -> None:
        self.stub.add_model("receipts-9b", "acme/receipts-9b")
        r = self.run_c2("delete", "receipts-9b")
        self.assertEqual(r.code, 2)
        self.assertContract(r)
        self.assertEqual(r.lines, ["error: usage", "message: Deleting receipts-9b is permanent. Add --yes to delete it.",
                                   "usage: c2 delete MODEL --yes", "next: c2 status receipts-9b"])
        self.assertIn("receipts-9b", self.stub.models)
        self.assertEqual(self.stub.requests, [])  # a usage error: no call at all
        r = self.run_c2("delete", "receipts-9b", "--json")
        self.assertEqual((r.code, r.json["error"]["code"], r.json["next"]["run"]), (2, "usage", "c2 status receipts-9b"))


class Errors(Signed):
    """Each documented management error code reaches the output with its code, message and one next: line."""

    CASES = [
        ("/v1/account", 401, "not_signed_in", 3),
        ("/v1/account", 401, "invalid_api_key", 3),
        ("/v1/account", 403, "key_scope", 3),
        ("/v1/account", 400, "invalid_request", 1),
        ("/v1/account", 403, "model_limit", 3),
        ("/v1/account", 404, "not_found", 1),
        ("/v1/account", 422, "idempotency_key_reused", 1),
        ("/v1/account", 403, "key_limit", 1),
        ("/v1/account", 503, "management_api_off", 3),
        ("/v1/account", 500, "server_error", 1),
        ("/v1/account", 503, "busy", 1),
        ("/v1/account", 429, "rate_limit_exceeded", 1),
    ]

    def test_each_code(self) -> None:
        nexts = {
            "model_limit": {"person": {"link": f"{SITE}/cloud/billing/", "ask": "Add at least $5 of credits to run more than one model at a time."},
                            "call": {"method": "GET", "path": "/v1/models?status=all"}},
            "management_api_off": {"person": {"link": f"{SITE}/cloud/", "ask": "Use the Cerebellum Cloud console while the API is off."}},
            "not_signed_in": {"person": {"link": f"{SITE}/cloud/keys/", "ask": "Create a management key."}},
            "invalid_api_key": {"person": {"link": f"{SITE}/cloud/keys/", "ask": "Create a management key."}},
            "key_scope": {"person": {"link": f"{SITE}/cloud/keys/", "ask": "Create a management key."}},
            "key_limit": {"call": {"method": "GET", "path": "/v1/keys"}, "hint": "Revoke a key you no longer use."},
        }
        for path, status, code, exit_code in self.CASES:
            with self.subTest(code=code):
                self.stub.fault(path, status=status, code=code, message=f"Message for {code}.", next=nexts.get(code),
                                retry_after_s=120 if status in (429, 503) else None, times=3)
                r = self.run_c2("whoami")
                self.stub.faults.clear()
                self.assertEqual(r.code, exit_code, r.out)
                self.assertContract(r)
                self.assertEqual(r.field("error"), code)
                self.assertEqual(r.field("message"), f"Message for {code}.")

    def test_each_code_json(self) -> None:
        self.stub.fault("/v1/account", status=500, code="server_error", message="Broken.", times=3)
        r = self.run_c2("whoami", "--json")
        self.assertEqual(r.code, 1)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["error"]["code"], "server_error")
        self.assertEqual(r.json["error"]["http_status"], 500)

    def test_unknown_code_and_fields_never_crash(self) -> None:
        self.stub.fault("/v1/account", status=418, code="brand_new_code", message="Something new.",
                        next={"call": {"method": "PATCH", "path": "/v2/whatever"}, "zzz": 1}, more={"extra": {"a": [1]}})
        r = self.run_c2("whoami")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "brand_new_code")
        self.assertEqual(r.next, "c2 guide errors")

    def test_html_answer(self) -> None:
        self.stub.fault("/v1/account", html=True, status=200, times=3)
        r = self.run_c2("whoami")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "bad_response")
        self.assertEqual(r.next, "c2 whoami")

    def test_network_down(self) -> None:
        r = self.run_c2("whoami", C2_API_URL="http://127.0.0.1:9/v1")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "network_error")
        self.assertEqual(r.next, "c2 whoami")

    def test_timeout(self) -> None:
        self.stub.fault("/v1/account", sleep=5, times=3)
        r = self.run_c2("whoami", _C2_BUDGET_S="2")
        self.assertEqual(r.code, 1)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "timeout")


class Usage(CliTest):
    """Wrong usage prints the right usage and exits 2, without calling the API."""

    def test_wrong_usage(self) -> None:
        cases = [
            (["deploy"], "c2 deploy --help"),
            (["deploy", "acme/x", "--name", "Bad Name"], "c2 deploy --help"),
            (["deploy", "acme/x", "--timeout", "5"], "c2 deploy --help"),
            (["status", "--wait"], "c2 status --help"),
            (["invoke", "receipts-9b"], "c2 invoke --help"),
            (["invoke", "receipts-9b", "hi", "--max-tokens", "0"], "c2 invoke --help"),
            (["env"], "c2 env --help"),
            (["logs", "m", "--limit", "500"], "c2 logs --help"),
            (["usage", "--days", "abc"], "c2 usage --help"),
            (["delete"], "c2 delete --help"),
            (["link", "github"], "c2 link --help"),
            (["keys", "create", "prod"], "c2 keys --help"),
            (["keys", "create", "prod", "--show", "--write", ".env"], "c2 keys --help"),
            (["keys", "list", "--show"], "c2 keys --help"),
            (["keys", "create", "prod", "--show"], "c2 keys create prod --write .env"),  # an agent: never shown
            (["keys"], "c2 keys --help"),
            (["billing", "add", "ten"], "c2 billing --help"),
            (["guide", "nope"], "c2 guide --help"),
            (["frobnicate"], "c2 --help"),
            (["deploy", "acme/x", "--api-key", "cb_mk_x"], "c2 deploy --help"),
            (["status", "--wai"], "c2 status --help"),
            (["keys", "revoke", "0b6c4f9e"], "c2 keys --help"),  # a prefix is not an id
            (["keys", "revoke", "0b6c4f9e-2d1a-4c3b-9e8f-7a6b5c4d3e2f0"], "c2 keys --help"),
            (["keys", "revoke", "../account"], "c2 keys --help"),
        ]
        for args, nxt in cases:
            with self.subTest(args=args):
                r = self.c2(*args)
                self.assertEqual(r.code, 2, r.out)
                self.assertContract(r)
                self.assertEqual(r.field("error"), "usage")
                self.assertTrue(r.field("usage"), r.out)
                self.assertEqual(r.next, nxt)
        self.assertEqual(self.stub.requests, [])

    def test_wrong_usage_json(self) -> None:
        r = self.c2("deploy", "--json")
        self.assertEqual(r.code, 2)
        self.assertContract(r, json_mode=True)
        self.assertEqual(r.json["error"]["code"], "usage")

    def test_bad_api_url(self) -> None:
        for url in ("http://api.example.com/v1", "ftp://x/v1", "https://user:pw@api.example.com/v1", "https://api.example.com/v1?x=1"):
            with self.subTest(url=url):
                r = self.c2("status", C2_API_URL=url)
                self.assertEqual(r.code, 2)
                self.assertContract(r)
                self.assertEqual(r.field("error"), "invalid_config")
