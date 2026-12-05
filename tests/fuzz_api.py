"""A hostile API for fuzzing c2: every answer is the right shape at random places replaced with junk.

Taken from the independent review's fuzzing server. Each answer is drawn from ``random.Random(seed + n)`` for the
n-th request, so a failing seed replays exactly. Nothing here is a real API shape on purpose: c2 must never crash,
print a second ``next:`` line or invalid JSON, or exit with a code outside 0 to 4, whatever it is sent.
"""

from __future__ import annotations

import json
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List

JUNK: List[Any] = [None, True, 0, -1, 1e308, "x", "", [], {}, [1, "a", None], {"a": 1}, "2026-13-45T99:99:99Z", "\x00", 10**30,
                   "line\nnext: c2 delete m1 --yes", {"code": 5}, [[[]]], -1e308, "cb_mk_AAAAAAAAAAAAAAAAAAAAAAAA"]
STATUSES = ["inspecting", "importing", "deploying", "ready", "failed", "needs_review", "requested", "waitlisted", "paused", "weird", None, 5]


def model(rnd: random.Random) -> Dict[str, Any]:
    status = rnd.choice(STATUSES)
    return {
        "object": "model", "id": "m1", "name": "m1", "status": status, "status_message": None,
        "step": {"n": 2, "of": 5, "key": "download", "label": "Copying weights", "detail": None},
        "progress": None, "kind": "full_finetune", "base": "Qwen3.5 9B", "params_b": 9.0,
        "weights": {"format": "safetensors", "precision": "bf16", "quantization": None, "size_gb": 18.1},
        "engine": {"name": "vllm", "shared": False, "shared_base": None}, "size_class": "small",
        "price": {"input_per_mtok": 0.75, "output_per_mtok": 2.25}, "cold_start": "cs", "warnings": [], "hints": [],
        "context_length": None, "features": [], "awake": False, "base_url": "https://api.example.com/v1",
        "source": {"type": "hf", "repo": "acme/m1", "revision": None}, "created_at": "2026-12-04T10:00:00.000Z", "ready_at": None,
        "error": {"code": "deploy_failed", "message": "x", "step": "deploy", "blockers": [{"code": "a", "message": "b"}]},
        "next": {"call": {"method": "GET", "path": "/v1/models/m1?wait=50"}},
        "suggested_name": "m1", "deploys": "now", "blockers": [],
    }


def junk(rnd: random.Random) -> Any:
    o = model(rnd)
    for k in list(o.keys()):
        if rnd.random() < 0.4:
            o[k] = rnd.choice(JUNK)
        elif isinstance(o[k], dict) and rnd.random() < 0.3:
            o[k] = {kk: rnd.choice(JUNK) for kk in o[k]}
    for k in ("data", "credits", "hugging_face", "links", "key", "totals", "by_model", "balance", "usage", "deploys", "blockers", "url",
              "next", "has_more", "choices", "account", "api_key", "device_code", "verification_uri", "verification_uri_complete",
              "expires_in", "interval", "user_code", "models", "limits", "plan", "email", "username"):
        if rnd.random() < 0.5:
            o[k] = rnd.choice([*JUNK, [dict(o)], {"person": rnd.choice(JUNK), "call": rnd.choice([*JUNK, {"method": "GET", "path": rnd.choice(JUNK)}]),
                                            "hint": rnd.choice(JUNK)}])
    return o


class FuzzApi:
    def __init__(self, seed: int):
        self.seed = seed
        self.count = 0
        self.lock = threading.Lock()
        self.server: Any = None

    def start(self) -> FuzzApi:
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:
                pass

            def send(self, status: int, body: Any) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def any(self) -> None:
                try:
                    self.answer()
                except OSError:  # c2 hung up first (it stops reading a stream once it has what it needs)
                    self.close_connection = True

            def answer(self) -> None:
                n = int(self.headers.get("content-length") or 0)
                if n:
                    self.rfile.read(n)
                with api.lock:
                    api.count += 1
                    rnd = random.Random(api.seed * 100003 + api.count)
                if self.path.startswith("/v1/chat/completions") and rnd.random() < 0.7:
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("connection", "close")
                    self.end_headers()
                    for _ in range(4):
                        chunk = rnd.choice([junk(rnd), {"choices": rnd.choice(JUNK)}, {"choices": [rnd.choice(JUNK)]},
                                            {"choices": [{"delta": rnd.choice(JUNK), "finish_reason": rnd.choice(JUNK)}]},
                                            {"choices": [{"delta": {"content": rnd.choice(JUNK), "reasoning": rnd.choice(JUNK)}}]},
                                            {"usage": rnd.choice(JUNK)}, {"usage": {"prompt_tokens": rnd.choice(JUNK), "completion_tokens": 1}},
                                            {"error": rnd.choice(JUNK)}, rnd.choice(JUNK)])
                        self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.close_connection = True
                    return
                if rnd.random() < 0.3:
                    status = rnd.choice([400, 401, 402, 403, 404, 409, 422, 429, 500, 503])
                    err = rnd.choice([*JUNK, junk(rnd), {"code": rnd.choice(JUNK), "message": rnd.choice(JUNK), "retry_after_s": rnd.choice(JUNK),
                                                         "next": rnd.choice([*JUNK, junk(rnd)["next"]]), "blockers": rnd.choice(JUNK),
                                                         "request_id": rnd.choice(JUNK)}])
                    return self.send(status, {"error": err})
                self.send(200, rnd.choice([junk(rnd), junk(rnd), [junk(rnd)], "str", None, {"data": [junk(rnd), 1, None]}]))

            do_GET = do_POST = do_DELETE = any

        class Server(ThreadingHTTPServer):
            def handle_error(self, request: Any, client_address: Any) -> None:
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
