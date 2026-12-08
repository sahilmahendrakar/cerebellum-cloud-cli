"""A stand-in for the ``aws`` and ``gcloud`` CLIs in tests: it answers the few calls c2.bucket makes.

``FAKE_CLOUD`` names a JSON file: ``{"objects": {"bucket": {"key": size}}, "fail": "", "region": "us-west-2"}``.
Every call's arguments are written as JSON to a file of its own in the folder ``FAKE_CLOUD_LOG`` (c2 signs several
files at once, and on Windows processes that append to one file overwrite each other). Each signed link carries the marker
``deadbeefcafe`` so a test can prove that no link is ever printed.
"""

from __future__ import annotations

import json
import os
import sys
import time
from urllib.parse import quote

MARK = "deadbeefcafe"


def main() -> int:
    tool, args = sys.argv[1], sys.argv[2:]
    with open(os.environ["FAKE_CLOUD"], encoding="utf-8") as f:
        state = json.load(f)
    name = f"{time.time_ns():020d}-{os.getpid()}.json"
    with open(os.path.join(os.environ["FAKE_CLOUD_LOG"], name), "w", encoding="utf-8") as f:
        json.dump([tool, *args], f)
    objects = state.get("objects") or {}
    fail = state.get("fail") or ""
    if tool == "aws":
        return aws(args, objects, fail, state.get("region", "us-west-2"))
    return gcloud(args, objects, fail)


def opt(args, name):
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return None


def aws(args, objects, fail, region) -> int:
    if fail == "signin":
        sys.stderr.write('\nUnable to locate credentials. You can configure credentials by running "aws configure".\n')
        return 253
    if args[:2] == ["s3api", "list-objects-v2"]:
        bucket, prefix = opt(args, "--bucket"), opt(args, "--prefix") or ""
        if bucket not in objects or fail == "denied":
            sys.stderr.write("\nAn error occurred (AccessDenied) when calling the ListObjectsV2 operation: Access Denied\n")
            return 254
        rows = [{"Key": k, "Size": v} for k, v in sorted(objects[bucket].items()) if k.startswith(prefix)]
        print(json.dumps({"Contents": rows} if rows else {"RequestCharged": None}))
        return 0
    if args[:2] == ["s3api", "get-bucket-location"]:
        if fail == "no-location":
            sys.stderr.write("\nAn error occurred (AccessDenied) when calling the GetBucketLocation operation: Access Denied\n")
            return 254
        print(json.dumps({"LocationConstraint": None if region == "us-east-1" else region}))
        return 0
    if args[:2] == ["s3", "presign"]:
        if fail == "presign":
            sys.stderr.write("\nThe SSO session associated with this profile has expired.\n")
            return 255
        if fail == "http":
            print("http://not-https.example.com/x?sig=" + MARK)
            return 0
        bucket, _, key = args[2][len("s3://"):].partition("/")
        reg = opt(args, "--region") or "none"
        print(f"https://{bucket}.s3.{reg}.amazonaws.com/{quote(key)}?X-Amz-Algorithm=AWS4-HMAC-SHA256"
              f"&X-Amz-Credential=AKIAFAKEFAKEFAKE0000%2F20261208&X-Amz-Expires={opt(args, '--expires-in')}&X-Amz-Signature={MARK}{len(key):04d}")
        return 0
    sys.stderr.write("fake aws: unknown call\n")
    return 2


def gcloud(args, objects, fail) -> int:
    if fail == "signin":
        sys.stderr.write("ERROR: (gcloud.storage.objects.list) You do not currently have an active account selected.\n"
                         "Please run:\n\n  $ gcloud auth login\n")
        return 1
    if args[:3] == ["storage", "objects", "list"]:
        bucket, _, prefix = args[3][len("gs://"):].partition("/")
        assert prefix.endswith("**"), prefix
        prefix = prefix[:-2]
        if bucket not in objects:
            sys.stderr.write(f"ERROR: (gcloud.storage.objects.list) gs://{bucket} not found: 404.\n")
            return 1
        rows = [{"name": k, "size": str(v)} for k, v in sorted(objects[bucket].items()) if k.startswith(prefix)]
        if not rows:
            sys.stderr.write("ERROR: (gcloud.storage.objects.list) The following URLs matched no objects or files:\n"
                             f"gs://{bucket}/{prefix}**\n")
            return 1
        print(json.dumps(rows))
        return 0
    if args[:2] == ["storage", "sign-url"]:
        if fail == "no-service-account":
            sys.stderr.write("ERROR: (gcloud.storage.sign-url) This command requires a service account to sign a URL. Please "
                             "either pass a service account key file or use impersonation.\n")
            return 1
        urls = [a for a in args[2:] if a.startswith("gs://")]
        out = []
        for u in urls:
            bucket, _, key = u[len("gs://"):].partition("/")
            out.append({"signed_url": f"https://storage.googleapis.com/{bucket}/{quote(key)}?x-goog-algorithm=GOOG4-RSA-SHA256"
                                      f"&x-goog-expires=43200&x-goog-signature={MARK}{len(key):04d}"})
        print(json.dumps(out))
        return 0
    sys.stderr.write("fake gcloud: unknown call\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
