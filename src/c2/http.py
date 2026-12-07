"""The HTTP client: one request at a time to the configured API, inside a time budget, with safe retries.

- The key goes only to the API's own origin, as an unredirected header, and redirects are never followed.
- GETs and requests that carry an Idempotency-Key retry connection errors and 5xx answers (3 tries at most);
  any request retries a 429 or a 503 ``busy`` when its ``retry_after_s`` fits in the time left.
- ``HTTPS_PROXY`` / ``NO_PROXY`` are honored (never for this machine), and ``SSL_CERT_FILE`` adds a CA bundle.
- ``C2_DEBUG=1`` prints method, path, status, request id and timing; never headers or bodies.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, Optional
from urllib.parse import urlencode, urlsplit

from c2.config import is_local, origin
from c2.text import safe_code

TRIES = 3


class Budget:
    """A deadline for a whole command. ``remaining()`` is what's left, in seconds."""

    def __init__(self, seconds: float):
        self.started = time.monotonic()
        self.deadline = self.started + seconds

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.started


@dataclass
class Response:
    status: int
    body: Any
    headers: Dict[str, str] = field(default_factory=dict)
    request_id: Optional[str] = None


class ApiError(Exception):
    """An error answer in the API's envelope (or a stand-in for one c2 couldn't read)."""

    def __init__(self, status: int, error: Dict[str, Any], request_id: Optional[str] = None):
        self.status = status
        self.error = error if isinstance(error, dict) else {}
        self.code = safe_code(self.error.get("code") or _code_for(status))
        self.message = str(self.error.get("message") or f"The API answered HTTP {status}.")
        self.request_id = self.error.get("request_id") or request_id
        ra = self.error.get("retry_after_s")
        self.retry_after: Optional[float] = float(ra) if isinstance(ra, (int, float)) and ra >= 0 else None
        super().__init__(f"{status} {self.code}")


class NetError(Exception):
    """No answer: ``network_error``, ``tls_error``, ``timeout`` or ``bad_response``."""

    def __init__(self, code: str, message: str, retryable: bool = True):
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(code)


def _code_for(status: int) -> str:
    return {400: "invalid_request", 401: "invalid_api_key", 403: "key_scope", 404: "not_found", 429: "rate_limit_exceeded"}.get(
        status, "server_error" if status >= 500 else "invalid_request"
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None  # urllib then raises HTTPError with the 3xx status


def ssl_context(env: Dict[str, str]) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    cafile = env.get("SSL_CERT_FILE")
    if cafile and os.path.isfile(cafile):
        ctx.load_verify_locations(cafile=cafile)
    return ctx


class Client:
    def __init__(self, base_url: str, user_agent: str, env: Dict[str, str], budget: Budget,
                 debug: Optional[Callable[[str], None]] = None, sleep: Callable[[float], None] = time.sleep):
        self.base = base_url
        self.origin = origin(base_url)
        self.ua = user_agent
        self.budget = budget
        self.debug = debug
        self.sleep = sleep
        host = urlsplit(base_url).hostname or ""
        proxies = {} if is_local(host) else urllib.request.getproxies()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(proxies),
            urllib.request.HTTPSHandler(context=ssl_context(env)),
            _NoRedirect(),
        )

    def url(self, path: str, query: Optional[Dict[str, Any]] = None) -> str:
        q = {k: v for k, v in (query or {}).items() if v is not None}
        return self.base + path + (("?" + urlencode(q)) if q else "")

    # ------------------------------------------------------------------------------------------------ requests

    def request(self, method: str, path: str, *, key: Optional[str] = None, body: Any = None,
                query: Optional[Dict[str, Any]] = None, timeout: float = 30.0, idempotent: Optional[bool] = None,
                retry: bool = True) -> Response:
        """One API call. ``idempotent`` (default: on for POSTs) sends an Idempotency-Key, which makes it retryable."""
        if idempotent is None:
            idempotent = method == "POST"
        idem = str(uuid.uuid4()) if idempotent and method == "POST" else None
        safe = method == "GET" or idem is not None
        url = self.url(path, query)
        attempt = 0
        while True:
            attempt += 1
            try:
                return self._once(method, url, path, key, body, idem, timeout)
            except NetError as e:
                wait = 0.5 * attempt
                if not (retry and safe and e.retryable and attempt < TRIES and self._fits(wait + 1)):
                    raise
            except ApiError as e:
                wait = e.retry_after if e.retry_after is not None else 0.5 * attempt
                transient = e.status in (500, 502, 504) or (e.status == 503 and e.code in ("busy", "server_error"))
                limited = e.status == 429 or (e.status == 503 and e.code == "capacity")
                if not retry or attempt >= TRIES:
                    raise
                if transient and safe and self._fits(wait + 1):
                    pass
                elif limited and e.retry_after is not None and self._fits(wait + 1):
                    pass
                else:
                    raise
            if self.debug:
                self.debug(f"retrying {method} {path} in {wait:.1f} s (try {attempt + 1} of {TRIES})")
            self.sleep(max(0.0, wait))

    def _fits(self, seconds: float) -> bool:
        return self.budget.remaining() > seconds

    def _build(self, method: str, url: str, key: Optional[str], body: Any, idem: Optional[str], accept: str) -> urllib.request.Request:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("User-Agent", self.ua)
        req.add_header("Accept", accept)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if idem:
            req.add_header("Idempotency-Key", idem)
        if key is not None:
            # the key goes to the configured API's origin only, and never along a redirect
            if origin(url) != self.origin:
                raise NetError("network_error", "Refused to send the key to a host other than the configured API.", retryable=False)
            req.add_unredirected_header("Authorization", f"Bearer {key}")
        return req

    def _open(self, req: urllib.request.Request, timeout: float):
        left = self.budget.remaining()
        if left <= 0.5:
            raise NetError("timeout", "The time for this command ran out before the API answered.", retryable=False)
        return self.opener.open(req, timeout=max(0.5, min(timeout, left)))

    def _once(self, method: str, url: str, path: str, key: Optional[str], body: Any, idem: Optional[str], timeout: float) -> Response:
        req = self._build(method, url, key, body, idem, "application/json")
        t0 = time.monotonic()
        status, headers, raw = 0, {}, b""
        try:
            try:
                resp = self._open(req, timeout)
                status, headers = resp.status, {k.lower(): v for k, v in resp.headers.items()}
                raw = resp.read()
            except urllib.error.HTTPError as e:
                status, headers = e.code, {k.lower(): v for k, v in (e.headers or {}).items()}
                try:
                    raw = e.read()
                except OSError:
                    raw = b""
        except NetError:
            raise
        except BaseException as e:  # noqa: BLE001 (network failures come in many shapes)
            self._log(method, path, None, None, t0)
            raise _net_error(e) from None
        rid = headers.get("x-request-id")
        self._log(method, path, status, rid, t0)
        if 300 <= status < 400:
            where = urlsplit(headers.get("location", "")).hostname or "another address"
            raise NetError("bad_response", f"The API answered with a redirect to {where}. c2 doesn't follow redirects.", retryable=False)
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw.strip() else None
        except (ValueError, UnicodeDecodeError):
            parsed = None
            if status < 400:
                raise NetError("bad_response", f"The API answered HTTP {status} with something that isn't JSON.") from None
        if status >= 400:
            err = parsed.get("error") if isinstance(parsed, dict) else None
            raise ApiError(status, err if isinstance(err, dict) else {}, rid)
        return Response(status, parsed, headers, rid)

    def stream(self, method: str, path: str, *, key: Optional[str], body: Any, timeout: float) -> Iterator[bytes]:
        """POST and yield the raw lines of a server-sent event stream. Raises ApiError for an error answer."""
        url = self.url(path)
        req = self._build(method, url, key, body, None, "text/event-stream")
        t0 = time.monotonic()
        try:
            resp = self._open(req, timeout)
        except urllib.error.HTTPError as e:
            rid = (e.headers or {}).get("x-request-id")
            self._log(method, path, e.code, rid, t0)
            try:
                parsed = json.loads(e.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError, OSError):
                parsed = None
            err = parsed.get("error") if isinstance(parsed, dict) else None
            raise ApiError(e.code, err if isinstance(err, dict) else {}, rid) from None
        except NetError:
            raise
        except BaseException as e:  # noqa: BLE001
            self._log(method, path, None, None, t0)
            raise _net_error(e) from None
        self._log(method, path, resp.status, resp.headers.get("x-request-id"), t0)
        try:
            while True:
                try:
                    line = resp.readline()
                except BaseException as e:  # noqa: BLE001
                    raise _net_error(e) from None
                if not line:
                    return
                yield line
        finally:
            resp.close()

    def _log(self, method: str, path: str, status: Optional[int], rid: Optional[str], t0: float) -> None:
        if self.debug:
            ms = int((time.monotonic() - t0) * 1000)
            self.debug(f"{method} {path} -> {status if status is not None else 'no answer'} ({rid or 'no request id'}, {ms} ms)")


def _net_error(e: BaseException) -> NetError:
    if isinstance(e, KeyboardInterrupt):
        raise e
    reason: Any = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLCertVerificationError) or isinstance(e, ssl.SSLCertVerificationError):
        detail = getattr(reason, "verify_message", "") or "certificate verify failed"
        why = f"TLS check failed ({detail}). Behind a proxy that re-signs TLS, set SSL_CERT_FILE to its CA bundle."
        return NetError("tls_error", why, retryable=False)
    if isinstance(reason, ssl.SSLError):
        return NetError("tls_error", f"TLS failed ({reason.__class__.__name__}).", retryable=False)
    if isinstance(reason, (socket.timeout, TimeoutError)) or isinstance(e, (socket.timeout, TimeoutError)):
        return NetError("timeout", "The API didn't answer in time.")
    if isinstance(reason, socket.gaierror):
        return NetError("network_error", "Couldn't resolve the API's host name. Check the network or C2_API_URL.")
    if isinstance(reason, ConnectionRefusedError):
        return NetError("network_error", "The connection was refused. Check the network, the proxy or C2_API_URL.")
    if isinstance(reason, PermissionError):
        # what a coding agent's sandbox answers when it has no network (seen with Codex's default sandbox)
        return NetError(
            "network_error",
            "The system blocked the connection (PermissionError). A sandbox is keeping c2 off the network: "
            "allow network access for this command, then run it again.",
            retryable=False,
        )
    text = str(reason) if not isinstance(reason, str) else reason
    if "proxy" in text.lower() or "tunnel" in text.lower():
        return NetError("network_error", f"The proxy refused the connection ({text[:120]}). Check HTTPS_PROXY.")
    name = reason.__class__.__name__ if not isinstance(reason, str) else "error"
    return NetError("network_error", f"The connection failed ({name}). Check the network and try again.")
