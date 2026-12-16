"""s3:// and gs:// paths: c2 makes signed links with the person's own aws or gcloud CLI, and never prints one."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import unittest
from typing import Any, Dict, List
from unittest import mock

from c2 import bucket
from c2 import source as source_mod
from tests.base import CliTest, Run

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_cloud.py")
MARK = "deadbeefcafe"
FOLDER = {
    "models/receipts-9b/": 0,  # a folder marker
    "models/receipts-9b/config.json": 700,
    "models/receipts-9b/model.safetensors": 9_000_000,
    "models/receipts-9b/tokenizer.json": 4000,
    "models/receipts-9b/checkpoints/step-100.bin": 5000,  # in a sub-folder: left out
    "models/receipts-9b-old/config.json": 700,  # a sibling whose name starts the same way: never taken
    "packs/receipts-9b.tar.gz": 8_000_000,
}


class Paths(unittest.TestCase):
    def test_parse(self) -> None:
        p = bucket.parse("s3://acme-models/models/receipts-9b/")
        self.assertEqual((p.scheme, p.bucket, p.key), ("s3", "acme-models", "models/receipts-9b/"))
        self.assertEqual(p.shown, "s3://acme-models/models/receipts-9b/")
        self.assertEqual(bucket.parse("GS://acme-models").shown, "gs://acme-models")
        for bad in ("s3://", "s3:///key", "s3://a", "s3://Bucket_Name!/x", "s3://bucket/a?X-Amz-Signature=1", "s3://bucket/a#b",
                    "s3://bucket/a\nb", "gs://bucket/models/*", "gs://bucket/a[1]", "s3://bucket/" + "k" * 901):
            with self.subTest(bad=bad[:40]):
                with self.assertRaises(ValueError):
                    bucket.parse(bad)

    def test_the_name_comes_from_the_last_part(self) -> None:
        for path, name in (("s3://b-1/models/receipts-9b/", "receipts-9b"), ("s3://b-1/models/Receipts-9B", "receipts-9b"),
                           ("gs://b-1/packs/receipts-9b.tar.gz", "receipts-9b"), ("s3://b-1/receipts.v2.zip", "receipts.v2"),
                           ("s3://b-1/m/model-q4.gguf", "model-q4"), ("s3://b-1", None), ("s3://b-1/my models/", None),
                           ("s3://b-1/" + "x" * 64, None), ("s3://b-1/-x-/", None)):
            with self.subTest(path=path[:40]):
                self.assertEqual(bucket.default_name(bucket.parse(path)), name)

    def test_pick_takes_the_files_directly_in_the_folder(self) -> None:
        rows = list(FOLDER.items())
        want = ["models/receipts-9b/config.json", "models/receipts-9b/model.safetensors", "models/receipts-9b/tokenizer.json"]
        for path in ("s3://b-1/models/receipts-9b", "s3://b-1/models/receipts-9b/"):
            self.assertEqual(bucket._pick(bucket.parse(path), rows), (want, 1))
        self.assertEqual(bucket._pick(bucket.parse("s3://b-1/packs/receipts-9b.tar.gz"), rows), (["packs/receipts-9b.tar.gz"], 0))
        self.assertEqual(bucket._pick(bucket.parse("s3://b-1/models"), rows), ([], 5))
        self.assertEqual(bucket._pick(bucket.parse("s3://b-1"), [("a.gguf", 5), ("d/b", 1)]), (["a.gguf"], 1))

    def test_source_parse(self) -> None:
        s = source_mod.parse(["s3://acme-models/models/receipts-9b"])
        self.assertFalse(s.links)
        self.assertEqual(s.shown, "s3://acme-models/models/receipts-9b")
        for args in (["s3://a-b/x", "s3://a-b/y"], ["s3://a-b/x", "acme/receipts-9b"], ["s3://"]):
            with self.assertRaises(source_mod.SourceError):
                source_mod.parse(args)

    def test_only_a_signed_https_link_is_taken_from_the_tool(self) -> None:
        p = bucket.parse("s3://b-1/x")
        for bad in ("http://b-1.s3.amazonaws.com/x?sig=1", "https://b-1.s3.amazonaws.com/x", "not a link", "",
                    "https://b-1.s3.amazonaws.com/x?sig=1\nhttps://evil.example.com/?a=1"):
            with self.subTest(bad=bad[:30]):
                with self.assertRaises(bucket.BucketError) as c:
                    bucket._check_link(bad, p)
                self.assertEqual(c.exception.reason, "cannot_sign")
        self.assertEqual(bucket._check_link(" https://b-1.s3.amazonaws.com/x?sig=1\n", p), "https://b-1.s3.amazonaws.com/x?sig=1")

    def test_the_tool_runs_without_a_shell_and_with_stdin_closed(self) -> None:
        calls: List[Dict[str, Any]] = []

        def run(argv, **kw):
            calls.append({"argv": argv, **kw})
            if argv[1:3] == ["s3api", "list-objects-v2"]:
                out = {"Contents": [{"Key": "m/a b; $(id).safetensors", "Size": 5}]}
            elif argv[1:3] == ["s3api", "get-bucket-location"]:
                out = {"LocationConstraint": "EU"}
            else:
                return subprocess.CompletedProcess(argv, 0, b"https://b-1.s3.eu-west-1.amazonaws.com/k?X-Amz-Signature=abc\n", b"")
            return subprocess.CompletedProcess(argv, 0, json.dumps(out).encode(), b"")

        got = bucket.resolve(bucket.parse("s3://b-1/m/"), {"PATH": "/x", "AWS_PROFILE": "work"}, run=run, which=lambda n, path=None: "/x/aws")
        self.assertEqual((got.files, got.nested, got.tool), (1, 0, "aws"))
        self.assertEqual(calls[-1]["argv"], ["/x/aws", "s3", "presign", "s3://b-1/m/a b; $(id).safetensors", "--expires-in", "43200",
                                             "--region", "eu-west-1"])
        for c in calls:
            self.assertIsInstance(c["argv"], list)
            self.assertNotIn("shell", c)
            self.assertEqual(c["stdin"], subprocess.DEVNULL)
            self.assertEqual(c["env"]["AWS_PROFILE"], "work")  # the person's own sign-in settings reach their tool
            self.assertEqual(c["env"]["AWS_PAGER"], "")

    def test_a_batch_file_tool_never_gets_a_name_cmd_would_read_as_syntax(self) -> None:
        ran: List[Any] = []
        with mock.patch.object(bucket, "_is_batch", lambda tool: True):
            for arg in ('gs://b-1/a"b', "gs://b-1/a&calc", "gs://b-1/%PATH%", "gs://b-1/a|b", "gs://b-1/a^b", "gs://b-1/a!b", "gs://b-1/<a>"):
                with self.subTest(arg=arg):
                    with self.assertRaises(bucket.BucketError) as c:
                        bucket._run(lambda *a, **k: ran.append(a), ["gcloud.cmd", "storage", "sign-url", arg], {}, 5)
                    self.assertEqual(c.exception.reason, "odd_name")
            self.assertEqual(ran, [])
            ok = lambda argv, **k: subprocess.CompletedProcess(argv, 0, b"[]", b"")  # noqa: E731
            self.assertEqual(bucket._run(ok, ["gcloud.cmd", "storage", "objects", "list", "gs://b-1/m/**", "--format=json(name,size)"], {}, 5)[0], 0)

    def test_a_tool_that_hangs_or_can_not_start_is_an_error_not_a_crash(self) -> None:
        def hang(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw["timeout"])

        def gone(argv, **kw):
            raise FileNotFoundError(2, "No such file or directory")

        for run in (hang, gone):
            with self.assertRaises(bucket.BucketError) as c:
                bucket.resolve(bucket.parse("s3://b-1/m/"), {}, run=run, which=lambda n, path=None: "/x/aws")
            self.assertEqual(c.exception.reason, "tool_failed")

    def test_without_the_tool_the_hint_makes_a_link_per_file_for_2_hours(self) -> None:
        # Both tools sign one file per link (gcloud refuses a folder), and aws s3 presign's links last 1 hour unless told.
        folder = "a link for each file in the folder yourself"
        for path, make in (
                ("s3://acme-models/models/receipts-9b", f"{folder} (aws s3 presign s3://acme-models/models/receipts-9b/FILE --expires-in 7200)"),
                ("s3://acme-models/models/receipts-9b/", f"{folder} (aws s3 presign s3://acme-models/models/receipts-9b/FILE --expires-in 7200)"),
                ("s3://acme-models", f"{folder} (aws s3 presign s3://acme-models/FILE --expires-in 7200)"),
                ("gs://acme-models/models/receipts-9b", f"{folder} (gcloud storage sign-url gs://acme-models/models/receipts-9b/FILE --duration=2h)"),
                ("s3://acme-models/packs/receipts-9b.tar.gz", "the link yourself (aws s3 presign s3://acme-models/packs/receipts-9b.tar.gz --expires-in 7200)"),
                ("s3://acme-models/m/pytorch_model.bin", "the link yourself (aws s3 presign s3://acme-models/m/pytorch_model.bin --expires-in 7200)"),
                ("gs://acme-models/m/model-q4.gguf", "the link yourself (gcloud storage sign-url gs://acme-models/m/model-q4.gguf --duration=2h)")):
            with self.subTest(path=path):
                with self.assertRaises(bucket.BucketError) as c:
                    bucket.resolve(bucket.parse(path), {}, run=lambda *a, **k: self.fail("a tool ran"), which=lambda n, path=None: None)
                self.assertEqual(c.exception.reason, "tool_missing")
                self.assertEqual(c.exception.hint, f"Install it and sign in, or make {make} and give c2 the https links.")


class BucketCli(CliTest):
    """The real CLI against the stub API, with fake ``aws`` and ``gcloud`` commands first on the PATH."""

    def setUp(self) -> None:
        super().setUp()
        self.key = self.stub.add_key()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.state = os.path.join(self.tmp, "cloud.json")
        self.log = os.path.join(self.tmp, "cloud-calls")  # one file per call of a fake tool
        os.makedirs(self.log)
        self.empty = os.path.join(self.tmp, "empty")
        os.makedirs(self.empty)
        for tool in ("aws", "gcloud"):
            if os.name == "nt":
                with open(os.path.join(self.bin, tool + ".cmd"), "w") as f:
                    f.write(f'@"{sys.executable}" "{FAKE}" {tool} %*\r\n')
            else:
                path = os.path.join(self.bin, tool)
                with open(path, "w") as f:
                    f.write(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" {tool} "$@"\n')
                os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.cloud(objects={"acme-models": FOLDER})

    def cloud(self, **state: Any) -> None:
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump(state, f)

    def calls(self) -> List[List[str]]:
        out = []
        for name in sorted(os.listdir(self.log)):  # the names start with the time of the call
            with open(os.path.join(self.log, name), encoding="utf-8") as f:
                out.append(json.load(f))
        return out

    def run_c2(self, *args: str, tools: bool = True, **extra: str) -> Run:
        # Only the fakes are on the PATH: a CI machine has its own aws and gcloud in /usr/bin, which must never run
        # here. The wrappers name sh and python by their whole paths, so they need nothing from it.
        path = (self.bin + os.pathsep if tools else "") + self.empty
        return self.c2(*args, C2_API_KEY=self.key, PATH=path, FAKE_CLOUD=self.state, FAKE_CLOUD_LOG=self.log, **extra)

    def assertNoLinks(self, r: Run, hosts: bool = True) -> None:
        """No signature, key id, or query string. ``hosts=False`` for --json: the API's own model object names the host."""
        text = r.out + r.err
        for bad in (MARK, "X-Amz", "x-goog", "AKIAFAKE") + (("amazonaws.com", "storage.googleapis.com") if hosts else ()):
            self.assertNotIn(bad.lower(), text.lower())

    def test_deploy_from_an_s3_folder(self) -> None:
        r = self.run_c2("deploy", "s3://acme-models/models/receipts-9b")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertNoLinks(r)
        body = self.stub.seen("POST", "/v1/models")[0]["body"]
        self.assertEqual(body["name"], "receipts-9b")  # the folder's name, as a repo's name is for a repo
        self.assertEqual(len(body["source"]), 3)
        for link, name in zip(body["source"], ("config.json", "model.safetensors", "tokenizer.json")):
            self.assertTrue(link.startswith(f"https://acme-models.s3.us-west-2.amazonaws.com/models/receipts-9b/{name}?X-Amz-"), link)
            self.assertIn(MARK, link)
        self.assertIn("Signing links for s3://acme-models/models/receipts-9b with the AWS CLI", r.err)
        self.assertIn("note: 1 file in sub-folders of s3://acme-models/models/receipts-9b was left out", r.err)
        presigns = [c for c in self.calls() if c[1:3] == ["s3", "presign"]]
        self.assertEqual(len(presigns), 3)
        for c in presigns:
            self.assertEqual(c[4:6], ["--expires-in", "43200"])  # 12 hours
        self.assertEqual(r.next, "c2 status receipts-9b --wait")

    def test_deploy_from_one_archive_and_with_a_name(self) -> None:
        r = self.run_c2("deploy", "s3://acme-models/packs/receipts-9b.tar.gz", "--name", "tickets")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertNoLinks(r)
        body = self.stub.seen("POST", "/v1/models")[0]["body"]
        self.assertEqual(body["name"], "tickets")
        self.assertEqual(len(body["source"]), 1)
        self.assertIn("/packs/receipts-9b.tar.gz?", body["source"][0])

    def test_deploy_from_cloud_storage(self) -> None:
        r = self.run_c2("deploy", "gs://acme-models/models/receipts-9b/")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertNoLinks(r)
        body = self.stub.seen("POST", "/v1/models")[0]["body"]
        self.assertEqual(body["name"], "receipts-9b")
        self.assertEqual(len(body["source"]), 3)
        self.assertTrue(all(x.startswith("https://storage.googleapis.com/acme-models/models/receipts-9b/") for x in body["source"]))
        signs = [c for c in self.calls() if c[1:3] == ["storage", "sign-url"]]
        self.assertEqual(len(signs), 1)  # one gcloud run signs every file
        self.assertIn("--duration=12h", signs[0])
        self.assertIn("--http-verb=GET", signs[0])
        self.assertIn("with the gcloud CLI", r.err)

    def test_nothing_about_a_link_is_printed_in_json_or_debug_mode(self) -> None:
        r = self.run_c2("deploy", "s3://acme-models/models/receipts-9b", "--json")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r, json_mode=True)
        self.assertNoLinks(r, hosts=False)
        r = self.run_c2("inspect", "gs://acme-models/models/receipts-9b", C2_DEBUG="1")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertNoLinks(r)

    def test_inspect_names_the_deploy_with_the_path(self) -> None:
        r = self.run_c2("inspect", "s3://acme-models/models/receipts-9b")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertContract(r)
        self.assertNoLinks(r)
        self.assertEqual(len(self.stub.seen("POST", "/v1/inspect")[0]["body"]["source"]), 3)
        self.assertEqual(r.next, "c2 deploy s3://acme-models/models/receipts-9b")
        self.cloud(objects={"acme-models": {"My Models/config.json": 5, "My Models/model.safetensors": 9}})
        r = self.run_c2("inspect", "s3://acme-models/My Models/")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertTrue((r.next or "").startswith('c2 deploy "s3://acme-models/My Models/" --name '), r.out)

    def test_a_path_with_no_usable_name_needs_name_before_any_tool_runs(self) -> None:
        r = self.run_c2("deploy", "s3://acme-models/My Models/")
        self.assertEqual(r.code, 2, r.out)
        self.assertContract(r)
        self.assertIn("Add --name", r.field("message") or "")
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.stub.seen("POST", "/v1/models"), [])

    def test_bad_paths_are_usage_errors(self) -> None:
        for args in (["s3://"], ["s3://acme-models/a", "s3://acme-models/b"], ["s3://acme-models/m?X-Amz-Signature=" + MARK],
                     ["gs://acme-models/models/*"]):
            with self.subTest(args=args):
                r = self.run_c2("deploy", *args)
                self.assertEqual(r.code, 2, r.out)
                self.assertContract(r)
                self.assertNotIn(MARK, r.out + r.err)
                self.assertEqual(self.calls(), [])

    def test_no_tool_on_the_path(self) -> None:
        for path, tool in (("s3://acme-models/models/receipts-9b", "aws"), ("gs://acme-models/models/receipts-9b", "gcloud")):
            with self.subTest(tool=tool):
                r = self.run_c2("deploy", path, tools=False)
                self.assertEqual(r.code, 1, r.out + r.err)
                self.assertContract(r)
                self.assertEqual(r.field("error"), "bucket_error")
                self.assertIn(f"`{tool}`", r.field("message") or "")
                self.assertIn(f"{path}/FILE", r.field("hint") or "")
                self.assertIn("give c2 the https links", r.field("hint") or "")
                self.assertEqual(r.next, "c2 guide deploy")
                self.assertEqual(self.stub.seen("POST", "/v1/models"), [])
        r = self.run_c2("deploy", "s3://acme-models/models/receipts-9b", "--json", tools=False)
        self.assertContract(r, json_mode=True)
        self.assertEqual((r.json["error"]["code"], r.json["error"]["reason"]), ("bucket_error", "tool_missing"))

    def test_a_tool_that_is_not_signed_in(self) -> None:
        self.cloud(objects={"acme-models": FOLDER}, fail="signin")
        r = self.run_c2("deploy", "s3://acme-models/models/receipts-9b")
        self.assertEqual(r.code, 1, r.out + r.err)
        self.assertContract(r)
        self.assertEqual(r.field("error"), "bucket_error")
        self.assertIn("Unable to locate credentials", r.field("message") or "")
        self.assertEqual(r.next, "c2 deploy s3://acme-models/models/receipts-9b --name receipts-9b")  # the same deploy, once signed in
        r = self.run_c2("inspect", "gs://acme-models/models/receipts-9b")
        self.assertEqual(r.code, 1, r.out + r.err)
        self.assertIn("You do not currently have an active account selected", r.field("message") or "")
        self.assertEqual(r.next, "c2 inspect gs://acme-models/models/receipts-9b")
        self.assertEqual(self.stub.seen("POST", "/v1/models") + self.stub.seen("POST", "/v1/inspect"), [])

    def test_no_access_no_files_and_too_many_files(self) -> None:
        r = self.run_c2("deploy", "s3://other-bucket/models/receipts-9b")
        self.assertEqual((r.code, r.field("error")), (1, "bucket_error"), r.out)
        self.assertIn("AccessDenied", r.field("message") or "")
        r = self.run_c2("deploy", "gs://other-bucket/models/receipts-9b")
        self.assertEqual((r.code, r.field("error")), (1, "bucket_error"), r.out)
        self.assertIn("not found: 404", r.field("message") or "")
        for path in ("s3://acme-models/nothing-here/", "gs://acme-models/nothing-here/", "s3://acme-models/models"):
            with self.subTest(path=path):
                r = self.run_c2("deploy", path, "--name", "m1")
                self.assertEqual((r.code, r.field("error")), (1, "bucket_error"), r.out)
                self.assertContract(r)
                self.assertIn(f"No files at {path}", r.field("message") or "")
                self.assertEqual(r.next, "c2 guide deploy")
        self.assertIn("sub-folders", self.run_c2("deploy", "s3://acme-models/models").field("message") or "")
        self.cloud(objects={"acme-models": {f"big/part-{i:03d}.safetensors": 10 for i in range(65)}})
        r = self.run_c2("deploy", "s3://acme-models/big")
        self.assertEqual((r.code, r.field("error")), (1, "bucket_error"), r.out)
        self.assertIn("holds 65 files", r.field("message") or "")
        self.assertIn(".tar", r.field("hint") or "")
        self.assertEqual([c for c in self.calls() if "presign" in c], [])
        self.assertEqual(self.stub.seen("POST", "/v1/models"), [])

    def test_a_link_that_can_not_be_signed(self) -> None:
        self.cloud(objects={"acme-models": FOLDER}, fail="no-service-account")
        r = self.run_c2("deploy", "gs://acme-models/models/receipts-9b")
        self.assertEqual((r.code, r.field("error")), (1, "bucket_error"), r.out)
        self.assertContract(r)
        self.assertIn("service account", r.field("hint") or "")
        self.assertEqual(r.next, "c2 deploy gs://acme-models/models/receipts-9b --name receipts-9b")
        for fail, words in (("presign", "SSO session"), ("http", "isn't a signed https link")):
            with self.subTest(fail=fail):
                self.cloud(objects={"acme-models": FOLDER}, fail=fail)
                r = self.run_c2("deploy", "s3://acme-models/models/receipts-9b")
                self.assertEqual((r.code, r.field("error")), (1, "bucket_error"), r.out)
                self.assertIn(words, r.field("message") or "")
                self.assertNoLinks(r)
        self.assertEqual(self.stub.seen("POST", "/v1/models"), [])

    def test_the_bucket_region_is_asked_for_and_optional(self) -> None:
        self.cloud(objects={"acme-models": FOLDER}, region="us-east-1")
        self.run_c2("inspect", "s3://acme-models/packs/receipts-9b.tar.gz")
        self.assertIn("https://acme-models.s3.us-east-1.amazonaws.com/", self.stub.seen("POST", "/v1/inspect")[0]["body"]["source"][0])
        self.cloud(objects={"acme-models": FOLDER}, fail="no-location")  # may not read the location: the tool's own default
        r = self.run_c2("inspect", "s3://acme-models/packs/receipts-9b.tar.gz")
        self.assertEqual(r.code, 0, r.out + r.err)
        self.assertNotIn("--region", [c for c in self.calls() if "presign" in c][-1])

    def test_out_of_credits_names_the_same_deploy_with_the_path(self) -> None:
        self.stub.credits = 0
        r = self.run_c2("deploy", "s3://acme-models/models/receipts-9b")
        self.assertEqual(r.code, 3, r.out + r.err)
        self.assertContract(r)
        self.assertNoLinks(r)
        self.assertIn("s3://acme-models/models/receipts-9b", r.next or "")
        self.assertIsNone(r.field("again"))  # the path is no secret, so the command itself is printed

    @unittest.skipIf(os.name == "nt", "a pseudo-terminal")
    def test_a_person_at_a_terminal(self) -> None:
        env = self.env(C2_API_KEY=self.key, TERM="xterm-256color", FAKE_CLOUD=self.state, FAKE_CLOUD_LOG=self.log,
                       PATH=self.bin + os.pathsep + self.empty)
        env.pop("CLAUDECODE", None)
        code, text = self.in_pty("deploy", "s3://acme-models/models/receipts-9b", "--no-wait", env=env)
        self.assertEqual(code, 0, text)
        self.assertNoLinks(Run(code, text, ""))
        self.assertIn("s3://acme-models/models/receipts-9b", text)
        self.assertEqual(self.stub.seen("POST", "/v1/models")[0]["body"]["name"], "receipts-9b")
