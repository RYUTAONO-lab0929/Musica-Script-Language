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


class FetchError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RobotsDisallowed(FetchError):
    pass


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


def decode_body(body: bytes, headers: dict[str, str]) -> bytes:
    """Undo gzip/deflate content-encoding (servers may compress despite `identity`)."""
    enc = {k.lower(): v for k, v in headers.items()}.get("content-encoding", "").lower()
    if "gzip" in enc or body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    elif "deflate" in enc:
        body = zlib.decompress(body)
    return body


Transport = Callable[[urllib.request.Request, float], tuple[int, dict[str, str], bytes]]


def urllib_transport(
    req: urllib.request.Request, timeout: float
) -> tuple[int, dict[str, str], bytes]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (https only)
            body = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise FetchError("response too large")
            headers = dict(resp.headers.items())
            return resp.status, headers, decode_body(body, headers)
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, b""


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
    robots: urllib.robotparser.RobotFileParser | None = None
    requests_made: int = 0
    _last: float = -1e9

    def _wait_turn(self) -> None:
        wait = self._last + self.min_interval_s - self.clock()
        if wait > 0:
            self.sleep(wait)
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
            if status in (429, 503) or status >= 500 or status == -1:
                h = {k.lower(): v for k, v in headers.items()}
                wait = parse_retry_after(h.get("retry-after"))
                if wait is None:
                    wait = backoff_delay(attempt, self.rng)
                last_error = last_error if status == -1 else f"HTTP {status}"
                self.log(
                    "warning",
                    f"retry {attempt}/{self.max_retries} in {wait:.1f}s: {url[:160]}"
                    f" ({last_error})",
                )
                if attempt < self.max_retries:
                    self.sleep(wait)
                continue
            raise FetchError(f"HTTP {status} for {url}", status)
        raise FetchError(f"gave up after {self.max_retries} attempts: {last_error}")

    def api(self, params: dict[str, str]) -> dict[str, Any]:
        """Call api.php (format=json) with an on-disk cache so reruns resume cheaply."""
        q = dict(params)
        q.setdefault("format", "json")
        url = API + "?" + urllib.parse.urlencode(sorted(q.items()))
        path = self._cache_path(url)
        if path is not None and path.exists():
            data: dict[str, Any] = json.loads(gzip.decompress(path.read_bytes()))
            return data
        body = self.get(url)
        data = json.loads(body)
        if "error" in data:
            raise FetchError(f"API error: {data['error']}")
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(body))
            tmp.replace(path)
        return data
