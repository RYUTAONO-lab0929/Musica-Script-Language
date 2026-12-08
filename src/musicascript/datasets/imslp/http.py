"""Polite HTTP client: robots.txt, crawl delay, backoff, Retry-After, on-disk cache."""

from __future__ import annotations

import gzip
import hashlib
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .storage import CollectorStopped

BASE = "https://imslp.org"
API = BASE + "/api.php"
USER_AGENT = (
    "MusicaScript-research-collector/0.1 "
    "(+https://github.com/RYUTAONO-lab0929/Musica-Script-Language; non-commercial research; "
    "metadata only, obeys robots.txt)"
)
ALLOWED_HOST = "imslp.org"
ROBOTS_SANITY = re.compile(r"(?im)^\s*user-agent\s*:\s*\*")
MIN_INTERVAL_S = 2.0
MAX_RETRIES = 5
BACKOFF_BASE_S = 2.0
BACKOFF_CAP_S = 300.0
RETRY_AFTER_CAP_S = 3600.0
MAX_RESPONSE_BYTES = 20_000_000
MAX_DECODED_BYTES = MAX_RESPONSE_BYTES  # cap after gzip/deflate decoding (zip bombs)
SLEEP_SLICE_S = 1.0  # waits are sliced so a stop request interrupts them
MAX_CONSECUTIVE_FAILURES = 3  # failed API calls in a row before a safe stop
STOP_STATUSES = frozenset({401, 403, 429})  # server says "go away": stop, do not split/retry
SPLIT_STATUSES = frozenset({414})  # request too long: smaller batches may succeed
LIST_KEYS = frozenset({"categorymembers"})  # API result keys that are JSON arrays
ROBOTS_PATTERN_RULE = re.compile(r"(?im)^\s*(?:dis)?allow\s*:[^\n#]*[*$]")


class FetchError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RobotsDisallowed(FetchError):
    pass


def is_transient(exc: FetchError) -> bool:
    """Server/network trouble (5xx, connection errors) or 414: worth retrying smaller batches."""
    status = exc.status
    return status is not None and (status == -1 or status >= 500 or status in SPLIT_STATUSES)


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP-date)."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return min(float(value), RETRY_AFTER_CAP_S)
    try:
        when = parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return None
    now = time.time() if now is None else now
    return min(max(0.0, when - now), RETRY_AFTER_CAP_S)


def backoff_delay(attempt: int, rng: random.Random) -> float:
    """Exponential backoff with full jitter, attempt starting at 1."""
    return float(rng.uniform(0, min(BACKOFF_CAP_S, BACKOFF_BASE_S * (2**attempt))))


def _inflate(body: bytes, wbits: int, cap: int) -> bytes:
    """Incrementally decompress (all gzip members), refusing output larger than `cap`."""
    out = bytearray()
    data = body
    while data:
        d = zlib.decompressobj(wbits)
        out += d.decompress(data, cap + 1 - len(out))
        if len(out) > cap or d.unconsumed_tail:
            raise FetchError(f"decoded response larger than {cap} bytes")
        if not d.eof:
            raise FetchError("truncated compressed response")
        data = d.unused_data if wbits == 31 and d.unused_data[:2] == b"\x1f\x8b" else b""
    return bytes(out)


def decode_body(body: bytes, headers: dict[str, str], cap: int = MAX_DECODED_BYTES) -> bytes:
    """Undo gzip/deflate content-encoding (servers may compress despite `identity`).

    Raises FetchError (never zlib.error) for corrupt, truncated or oversized bodies.
    """
    enc = {k.lower(): v for k, v in headers.items()}.get("content-encoding", "").lower()
    try:
        if "gzip" in enc or body[:2] == b"\x1f\x8b":
            return _inflate(body, 31, cap)
        if "deflate" in enc:
            try:
                return _inflate(body, 15, cap)  # zlib-wrapped (RFC 1950)
            except zlib.error:
                return _inflate(body, -15, cap)  # raw deflate, as some servers send
    except zlib.error as exc:
        raise FetchError(f"corrupt compressed response: {exc}") from exc
    return body


Transport = Callable[[urllib.request.Request, float], tuple[int, dict[str, str], bytes]]


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow 3xx: a redirect could lead to a robots-disallowed path or another host.

    Returning None makes urllib raise HTTPError(3xx), which the transport reports as the
    status; PoliteClient.get then raises FetchError without retrying.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def build_opener(*handlers: urllib.request.BaseHandler) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_RefuseRedirects, *handlers)


_OPENER = build_opener()


def urllib_transport(
    req: urllib.request.Request,
    timeout: float,
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[int, dict[str, str], bytes]:
    opener = opener or _OPENER
    try:
        with opener.open(req, timeout=timeout) as resp:  # https only, checked by allowed()
            body = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise FetchError("response too large")
            headers = dict(resp.headers.items())
            return resp.status, headers, decode_body(body, headers)
    except urllib.error.HTTPError as exc:
        headers = dict(exc.headers.items()) if exc.headers else {}
        exc.close()
        return exc.code, headers, b""


@dataclass
class PoliteClient:
    cache_dir: Path | None = None
    user_agent: str = USER_AGENT
    min_interval_s: float = MIN_INTERVAL_S
    max_retries: int = MAX_RETRIES
    timeout_s: float = 60.0
    transport: Transport = urllib_transport
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    rng: random.Random = field(default_factory=lambda: random.Random(0))
    log: Callable[[str, str], None] = lambda level, msg: None
    should_stop: Callable[[], bool] = lambda: False
    sleep_slice_s: float = SLEEP_SLICE_S
    max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES
    robots: urllib.robotparser.RobotFileParser | None = None
    requests_made: int = 0
    failure_streak: int = 0
    _last: float = -1e9

    def _sleep(self, seconds: float) -> None:
        """Sleep in slices, raising CollectorStopped as soon as a stop is requested."""
        remaining = seconds
        while remaining > 0:
            if self.should_stop():
                raise CollectorStopped("stop requested")
            step = min(self.sleep_slice_s, remaining)
            self.sleep(step)
            remaining -= step
        if self.should_stop():
            raise CollectorStopped("stop requested")

    def _wait_turn(self) -> None:
        wait = self._last + self.min_interval_s - self.clock()
        if wait > 0:
            self._sleep(wait)
        self._last = self.clock()

    def load_robots(self) -> None:
        self._wait_turn()
        req = urllib.request.Request(BASE + "/robots.txt", headers={"User-Agent": self.user_agent})
        status, _, body = self.transport(req, self.timeout_s)
        self.requests_made += 1
        if status != 200:
            raise FetchError(f"robots.txt status {status}", status)
        text = decode_body(body, {}).decode("utf-8", "replace")
        if not ROBOTS_SANITY.search(text):
            # Fail closed: an unparseable robots.txt must never mean "everything allowed".
            raise FetchError("robots.txt could not be parsed; refusing to crawl")
        if ROBOTS_PATTERN_RULE.search(text):
            # urllib.robotparser treats `*` and `$` literally, so such a rule might not block
            # what it is meant to block. Fail closed and let a person re-check the policy.
            raise FetchError("robots.txt uses * or $ patterns the stdlib parser cannot honour")
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(text.splitlines())
        if rp.can_fetch(self.user_agent, BASE + "/images/robots-sanity-probe"):
            raise FetchError("robots.txt no longer disallows /images/; re-check policy manually")
        self.robots = rp
        delay = rp.crawl_delay(self.user_agent) or rp.crawl_delay("*")
        if delay is not None:
            self.min_interval_s = max(self.min_interval_s, float(delay))

    def allowed(self, url: str) -> bool:
        if self.robots is None:
            self.load_robots()
        assert self.robots is not None
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname != ALLOWED_HOST:
            return False  # no robots.txt checked for other hosts/mirrors: fail closed
        return self.robots.can_fetch(self.user_agent, url)

    def _cache_path(self, url: str) -> Path | None:
        if self.cache_dir is None:
            return None
        key = hashlib.sha256(url.encode()).hexdigest()
        return self.cache_dir / key[:2] / f"{key}.json.gz"

    def get(self, url: str) -> bytes:
        """GET with robots check, pacing, retries; raises FetchError."""
        if not self.allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        last_error = ""
        last_status: int | None = None
        for attempt in range(1, self.max_retries + 1):
            self._wait_turn()
            req = urllib.request.Request(
                url, headers={"User-Agent": self.user_agent, "Accept-Encoding": "identity"}
            )
            self.requests_made += 1
            try:
                status, headers, body = self.transport(req, self.timeout_s)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                status, headers, body = -1, {}, b""
                last_error = f"{type(exc).__name__}: {exc}"
            if status == 200:
                return body
            if 300 <= status < 400:
                raise FetchError(f"HTTP {status} redirect refused for {url}", status)
            if status == 429 or status >= 500 or status == -1:
                last_status = status
                last_error = last_error if status == -1 else f"HTTP {status}"
                if attempt == self.max_retries:
                    self.log("warning", f"giving up: {url[:160]} ({last_error})")
                    break
                h = {k.lower(): v for k, v in headers.items()}
                wait = parse_retry_after(h.get("retry-after"))
                if wait is None:
                    wait = backoff_delay(attempt, self.rng)
                self.log(
                    "warning",
                    f"retry {attempt}/{self.max_retries - 1} in {wait:.1f}s: {url[:160]}"
                    f" ({last_error})",
                )
                self._sleep(wait)
                continue
            raise FetchError(f"HTTP {status} for {url}", status)
        raise FetchError(f"gave up after {self.max_retries} attempts: {last_error}", last_status)

    def record_failure(self, exc: FetchError) -> None:
        """Count a failed API call; raise CollectorStopped when the server keeps failing."""
        self.failure_streak += 1
        if self.failure_streak >= self.max_consecutive_failures:
            raise CollectorStopped(
                f"{self.failure_streak} consecutive API failures, last: {exc}"
            ) from exc

    def api(
        self,
        params: dict[str, str],
        *,
        require: tuple[str, ...] = ("query",),
        count_failure: bool = True,
        cache_if: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        """Call api.php (format=json) with an on-disk cache so reruns resume cheaply.

        `require` is a key path that must exist in the response (e.g. ``("query", "pages")``);
        a non-JSON body (HTML maintenance page), an API error or a missing key is FetchError
        and is never cached.

        Circuit breaker: 401/403/429 (429 after retries) raise CollectorStopped at once, and
        so do `max_consecutive_failures` failed calls in a row. With `count_failure=False` the
        caller decides (via `record_failure`) whether a failure counts, e.g. while it retries
        with smaller batches. `cache_if(data)` False means the response is incomplete: it is
        neither written to nor served from the cache, so a later run asks again.
        """
        q = dict(params)
        q.setdefault("format", "json")
        # MediaWiki answers a query string that ends in something like ".pdf" with a 302
        # to the same URL plus "&*" (its IE file-extension guard), and IMSLP's redirect
        # points at plain http. We refuse redirects, so make sure the URL never ends in a
        # title: `utf8` sorts after `titles` and is a harmless, documented api.php flag.
        q.setdefault("utf8", "1")
        url = API + "?" + urllib.parse.urlencode(sorted(q.items()))
        path = self._cache_path(url)
        if path is not None and path.exists():
            try:
                cached = _parse_api(gzip.decompress(path.read_bytes()), require)
            except (FetchError, OSError, EOFError, zlib.error):
                self.log("warning", f"ignoring unreadable cache entry {path.name}")
            else:
                if cache_if is None or cache_if(cached):
                    return cached
        try:
            body = self.get(url)
            data = _parse_api(body, require)
        except RobotsDisallowed:
            raise
        except FetchError as exc:
            if exc.status in STOP_STATUSES:
                raise CollectorStopped(f"server refused access ({exc}); stopping") from exc
            if count_failure:
                self.record_failure(exc)
            raise
        self.failure_streak = 0
        if path is not None and (cache_if is None or cache_if(data)):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(body))
            tmp.replace(path)
        return data


def _parse_api(body: bytes, require: tuple[str, ...]) -> dict[str, Any]:
    """Decode an api.php JSON body; anything unexpected (HTML page, API error) is FetchError."""
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        snippet = body[:80].decode("utf-8", "replace")
        raise FetchError(f"API returned non-JSON body: {snippet!r}") from exc
    if not isinstance(data, dict):
        raise FetchError("API returned JSON that is not an object")
    if "error" in data:
        raise FetchError(f"API error: {data['error']}")
    node: Any = data
    for i, key in enumerate(require):
        node = node.get(key) if isinstance(node, dict) else None
        last = i == len(require) - 1
        if not (isinstance(node, dict) or (last and key in LIST_KEYS and isinstance(node, list))):
            raise FetchError(f"API response lacks {'/'.join(require[: i + 1])}")
    return data
