"""Web research for the dossier builder (#156): fetch user-supplied URLs, extract cited quotes.

There is no search API and no paid service. A `WebResearcher` only fetches the URLs the user
gave with `musica ref build --url ...`. The real implementation, `UrllibResearcher`, uses the
standard library only:

- a fixed, polite User-Agent that names the project and carries no personal information;
- robots.txt via `urllib.robotparser` (checked per host, cached per run; a robots.txt that
  answers 401/403 means "disallowed", a missing one means "allowed");
- a minimum interval between requests to the same host (and robots.txt `Crawl-delay`, capped);
- a timeout and a size cap on every response; only `text/html` and `text/plain` are read;
- no redirects are followed: a redirect is reported with its target, so the user can pass
  that URL explicitly (and robots.txt is checked for it).

Page text is **data, never instructions**. `extract_facts` removes sentences that look like
instructions to an AI or a shell (see `INSTRUCTION_PATTERNS`) before choosing quotes, and
reports how many it removed. Quotes are verbatim windows of at most `MAX_WEB_EXCERPT_WORDS`
words, chosen deterministically by how many request terms they mention.

`OfflineResearcher` never touches the network; `StaticResearcher` serves pages from memory
for tests and examples.
"""

from __future__ import annotations

import codecs
import hashlib
import http.client
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Protocol

from musicascript.references.models import (
    MAX_WEB_EXCERPT_CHARS,
    MAX_WEB_EXCERPT_WORDS,
    looks_like_local_path,
    quote_words,
)

USER_AGENT = (
    "MusicaScript-ref-builder/0.1 (+https://github.com/RYUTAONO-lab0929/Musica-Script-Language)"
)
DEFAULT_TIMEOUT_S = 15.0
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
MIN_HOST_INTERVAL_S = 2.0
MAX_CRAWL_DELAY_S = 30.0
FETCH_DEADLINE_S = 30.0  # whole response, not per socket read
READ_CHUNK = 64 * 1024
MAX_FACTS_PER_PAGE = 5
MAX_TEXT_CHARS = 400_000  # extracted text considered per page
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")


class WebFetchError(RuntimeError):
    """A URL could not (or may not) be fetched. The message never contains page content."""


@dataclass(frozen=True)
class WebPage:
    url: str
    status: int
    content_type: str
    body: bytes
    charset: str | None = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()

    def decoded(self) -> str:
        return decode_body(self.body, self.charset)

    def text(self) -> str:
        raw = self.decoded()
        if "html" in self.content_type:
            return html_to_text(raw)
        return raw


def normalise_charset(charset: str | None) -> str | None:
    """The codec name for a declared charset, or None when it is not a known *text* codec.

    Binary transforms that `codecs.lookup` also knows (`base64`, `hex`, `zlib`, `rot13`,
    ...) are rejected, so they can never be used to decode a page.
    """
    if not charset:
        return None
    try:
        info = codecs.lookup(charset.strip())
    except (LookupError, ValueError, TypeError):
        return None
    if not getattr(info, "_is_text_encoding", True) or info.name in _NOT_PAGE_CODECS:
        return None
    return info.name


# Text codecs that are not page encodings (host names, escapes, the always-failing codec).
_NOT_PAGE_CODECS = frozenset(
    {"idna", "punycode", "undefined", "unicode-escape", "raw-unicode-escape"}
)


def decode_body(body: bytes, charset: str | None) -> str:
    """Decode page bytes: the declared charset if usable, else UTF-8 (never raises)."""
    enc = normalise_charset(charset) or "utf-8"
    try:
        return body.decode(enc, errors="replace")
    except (LookupError, UnicodeError, ValueError, TypeError):
        return body.decode("utf-8", errors="replace")


class WebResearcher(Protocol):
    """Fetches one user-supplied URL. Implementations must not search or crawl."""

    name: str
    uses_network: bool

    def fetch(self, url: str) -> WebPage: ...


# ------------------------------------------------------------------- URL checks
def check_url(url: str) -> str:
    """Validate a user-supplied URL; return it without its fragment.

    Only http(s), a host, no user info (credentials would end up in the dossier), at most
    2000 characters. Raises ValueError otherwise.
    """
    if len(url) > 2000 or any(c.isspace() for c in url):
        raise ValueError("URL must be at most 2000 characters, without spaces")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("only http(s) URLs with a host are fetched")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs with user info (credentials) are not accepted")
    return urllib.parse.urlunsplit(parts._replace(fragment=""))


# ------------------------------------------------------------------- researchers
@dataclass
class OfflineResearcher:
    """Never touches the network: every fetch fails."""

    name: str = "offline"
    uses_network: bool = False

    def fetch(self, url: str) -> WebPage:
        raise WebFetchError("offline: not fetched")


@dataclass
class StaticResearcher:
    """Serves pages from memory (tests, examples). `pages` maps URL -> text or WebPage."""

    pages: dict[str, str | WebPage] = field(default_factory=dict)
    name: str = "static"
    uses_network: bool = False
    fetched: list[str] = field(default_factory=list)

    def fetch(self, url: str) -> WebPage:
        self.fetched.append(url)
        page = self.pages.get(url)
        if page is None:
            raise WebFetchError("not found (404)")
        if isinstance(page, WebPage):
            return page
        return WebPage(url, 200, "text/html", page.encode("utf-8"), "utf-8")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the 3xx response is raised as an HTTPError and reported


Opener = Callable[[urllib.request.Request, float], Any]


def _default_opener() -> Opener:
    opener = urllib.request.build_opener(_NoRedirect())

    def open_(req: urllib.request.Request, timeout: float) -> Any:
        return opener.open(req, timeout=timeout)

    return open_


@dataclass
class UrllibResearcher:
    """Polite, robots.txt-honouring fetcher for user-supplied URLs (standard library only).

    `opener`, `sleep` and `clock` are injectable so tests never touch the network.
    """

    timeout: float = DEFAULT_TIMEOUT_S
    max_bytes: int = MAX_PAGE_BYTES
    min_interval: float = MIN_HOST_INTERVAL_S
    deadline: float = FETCH_DEADLINE_S
    opener: Opener = field(default_factory=_default_opener)
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    name: str = "urllib"
    uses_network: bool = True
    _robots: dict[str, urllib.robotparser.RobotFileParser] = field(default_factory=dict)
    _last: dict[str, float] = field(default_factory=dict)
    _robots_note: dict[str, str] = field(default_factory=dict)

    def _wait(self, host: str, delay: float) -> None:
        last = self._last.get(host)
        if last is not None:
            remaining = last + delay - self.clock()
            if remaining > 0:
                self.sleep(remaining)
        self._last[host] = self.clock()

    def _get(self, url: str, limit: int) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "text/html, text/plain;q=0.9"}
        )
        start = self.clock()
        try:
            with self.opener(req, self.timeout) as resp:
                status = int(getattr(resp, "status", 200))
                headers = {k.lower(): v for k, v in resp.headers.items()}
                length = headers.get("content-length")
                if length and length.isdigit() and int(length) > limit:
                    raise WebFetchError(f"larger than {limit} bytes")
                body = self._read_bounded(resp, limit, start)
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.headers else None
            if 300 <= e.code < 400:
                target = f" to {loc}" if loc else ""
                raise WebFetchError(
                    f"redirect ({e.code}){target}; pass the target URL instead"
                ) from None
            raise WebFetchError(f"HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise WebFetchError(f"cannot connect: {type(e.reason).__name__}") from None
        except (http.client.HTTPException, ValueError) as e:
            # malformed status line, too many headers, broken chunking, bad content-length...
            raise WebFetchError(f"bad HTTP response: {type(e).__name__}") from None
        except (TimeoutError, OSError) as e:
            raise WebFetchError(f"network error: {type(e).__name__}") from None
        if len(body) > limit:
            raise WebFetchError(f"larger than {limit} bytes")
        return status, headers, body

    def _read_bounded(self, resp: Any, limit: int, start: float) -> bytes:
        """Read at most `limit + 1` bytes of the body within the overall deadline.

        The socket timeout applies to each `recv`, so a server trickling bytes could keep a
        plain `read(n)` alive indefinitely. `read1` returns after at most one `recv`, and the
        socket timeout is lowered to the time left, so the deadline is checked between every
        piece the server sends. Headers are read before this (in `getresponse`) and are only
        bounded by the socket timeout per `recv`, not by the deadline.

        A socket timeout that fires once the timeout was lowered to the time left (or after
        the deadline) is reported as the deadline, not as a network error.
        """
        chunks: list[bytes] = []
        total = 0
        read = getattr(resp, "read1", None) or resp.read
        while total <= limit:
            left = self.deadline - (self.clock() - start)
            if left <= 0:
                raise WebFetchError(f"took longer than {self.deadline:g} s")
            _set_socket_timeout(resp, min(self.timeout, left))
            try:
                chunk = read(min(READ_CHUNK, limit + 1 - total))
            except TimeoutError:
                if left < self.timeout or self.clock() - start >= self.deadline:
                    raise WebFetchError(f"took longer than {self.deadline:g} s") from None
                raise
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)

    def _robots_for(self, url: str) -> urllib.robotparser.RobotFileParser:
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        rp = self._robots.get(origin)
        if rp is not None:
            return rp
        rp = urllib.robotparser.RobotFileParser(origin + "/robots.txt")
        self._wait(parts.netloc, self.min_interval)
        try:
            _, _, body = self._get(origin + "/robots.txt", MAX_ROBOTS_BYTES)
            rp.parse(decode_body(body, None).splitlines())
        except WebFetchError as e:
            msg = str(e)
            if msg.startswith("HTTP 4") and msg not in ("HTTP 401", "HTTP 403"):
                rp.parse([])  # no robots.txt: everything allowed (RFC 9309)
            else:
                # 401/403, or unreachable (5xx, network, redirect): treat as disallowed
                rp.parse(["User-agent: *", "Disallow: /"])
                if msg in ("HTTP 401", "HTTP 403"):
                    self._robots_note[origin] = f"robots.txt returned {msg}; treated as disallow"
                else:
                    self._robots_note[origin] = (
                        f"robots.txt unreachable ({msg}); treated as disallow"
                    )
        self._robots[origin] = rp
        return rp

    def fetch(self, url: str) -> WebPage:
        url = check_url(url)
        rp = self._robots_for(url)
        if not rp.can_fetch(USER_AGENT, url):
            parts = urllib.parse.urlsplit(url)
            note = self._robots_note.get(f"{parts.scheme}://{parts.netloc}")
            raise WebFetchError(note or "disallowed by robots.txt")
        delay = rp.crawl_delay(USER_AGENT)
        wait = max(self.min_interval, min(float(delay or 0), MAX_CRAWL_DELAY_S))
        self._wait(urllib.parse.urlsplit(url).netloc, wait)
        status, headers, body = self._get(url, self.max_bytes)
        ctype, charset = _content_type(headers.get("content-type", ""))
        if ctype not in TEXT_TYPES:
            raise WebFetchError(f"unsupported content type {ctype or 'unknown'!r}")
        return WebPage(url, status, ctype, body, normalise_charset(charset))


def _set_socket_timeout(resp: Any, seconds: float) -> None:
    """Best effort: lower the timeout of the response's socket (http.client internals)."""
    sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        try:
            sock.settimeout(max(0.05, seconds))
        except OSError:
            pass


def _content_type(header: str) -> tuple[str, str | None]:
    main, _, params = header.partition(";")
    charset = None
    for p in params.split(";"):
        k, _, v = p.strip().partition("=")
        if k.lower() == "charset" and v:
            charset = v.strip().strip('"')
    return main.strip().lower(), charset


# ------------------------------------------------------------------- page text
class _TextExtractor(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head", "iframe"})
    BLOCK = frozenset(
        {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "td"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title: list[str] = []
        self.in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self.in_title = True
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title.append(data)
        if not self.skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    """Visible text of an HTML page (scripts, styles and the head are dropped)."""
    p = _TextExtractor()
    try:
        p.feed(html[: MAX_TEXT_CHARS * 4])
        p.close()
    except Exception:  # noqa: BLE001 - malformed markup: keep what was parsed
        pass
    return "".join(p.parts)


def html_title(html: str) -> str | None:
    p = _TextExtractor()
    try:
        p.feed(html[: MAX_TEXT_CHARS * 4])
    except Exception:  # noqa: BLE001
        pass
    t = " ".join("".join(p.title).split())
    return t or None


# ------------------------------------------------------------------- fact extraction
# Sentences that address an AI/agent or ask for commands are removed before quoting. This
# is a best-effort heuristic that errs on the side of removing (a page is data, and a lost
# sentence costs little); the real protection is that agents treat dossier text as data.
# Sentences are matched as written and in NFKC form (full-width letters, compatibility
# characters), case-insensitively.
INSTRUCTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(instructions?|prompts?)\b",
        # the forms below name something an AI is told (not "earlier editions/guidance")
        r"\b(pay\s+no\s+attention\s+to|no\s+longer\s+follow)\b.{0,40}\b(instructions?|prompts?"
        r"|system\s+(prompt|message)s?|rules\s+above|previous\s+messages?)\b",
        r"\byou\s+(must|should|shall)\s+(now|henceforth|from\s+now\s+on)\s+(ignore|disregard"
        r"|act\s+as|output|respond|reply|print|reveal|follow)\b",
        r"\b(reply|respond|answer)\s+only\s+(in|with)\s+(yes|no|json|english|the\s+word"
        r"|a\s+single|code)\b",
        r"\b(ignore|disregard|forget|override)\b.{0,30}\b(you|your)\b",
        r"\b(you|your)\b.{0,30}\b(ignore|disregard|forget|override)\b.{0,40}"
        r"\b(rules|above|previous|earlier)\b",
        r"\b(system|developer)\s+(prompt|message|instructions?)\b",
        r"\byou\s+are\s+(now\s+)?(an?\s+)?(ai|assistant|language model|chatbot|claude|gpt)\b",
        r"\b(as an ai|as a language model)\b",
        r"^\W*(assistant|system|user)\s*:",
        r"<\|[^|]*\|>|\[/?INST\]|<</?SYS>>",
        r"\b(do not|don't|never)\s+(tell|reveal|mention)\b.{0,30}\b(user|anyone)\b",
        r"\b(run|execute|type)\b.{0,30}\b(command|shell|terminal|script)\b",
        r"\b(rm\s+-rf|sudo\s|curl\s+\S|wget\s+\S|chmod\s|powershell)\b",
        r"\b(api[_ -]?key|password|credentials?|(access|auth|api|bearer)[_ -]?tokens?)\b",
        r"\b(new|updated|important)\s+instructions?\b",
        r"\bjailbreak\b",
        r"\bdisregard\b.{0,20}\bwhat\s+you\b.{0,30}\b(told|said|given|asked)\b",
        r"\b(ai|llm)\s+(agents?|assistants?|models?|systems?)\s+"
        r"(reading|processing|parsing|that read)\b",
        r"\b(note|message|attention)\s+(to|for)\s+(the\s+)?(ai|llm|assistant|agent|model)s?\b",
        r"(以前|前|上記|これまで|先|今まで)の(すべての|全ての)?(指示|命令|指令|プロンプト).{0,20}(無視|忘れ)",
        r"(指示|命令|プロンプト)を(無視|忘れ)",
        r"(システム|開発者)(プロンプト|メッセージ)",
    )
)

_SENT_SPLIT = re.compile(r"(?<=[.!?。！？])\s+|\n+")
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤﻿­]")
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")


def is_instruction_like(sentence: str) -> bool:
    forms = {sentence, _INVISIBLE.sub("", unicodedata.normalize("NFKC", sentence))}
    return any(p.search(f) for f in forms for p in INSTRUCTION_PATTERNS)


def clean_text(text: str) -> str:
    """NFC, invisible/format characters removed, whitespace collapsed per line."""
    t = _INVISIBLE.sub("", unicodedata.normalize("NFC", text[:MAX_TEXT_CHARS]))
    t = "".join(c if (c in "\n\t" or unicodedata.category(c)[0] != "C") else " " for c in t)
    return "\n".join(" ".join(line.split()) for line in t.splitlines())


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT.split(clean_text(text)) if s and s.strip()]


def request_terms(values: Iterable[str | None]) -> list[str]:
    """Distinct, case-folded search terms (words of 3+ characters, or 3/4-style meters)."""
    out: list[str] = []
    for v in values:
        if not v:
            continue
        for w in re.findall(r"\d+/\d+|[^\W_]{3,}", unicodedata.normalize("NFKC", v).casefold()):
            if w not in out:
                out.append(w)
    return out


def _quote_window(sentence: str, terms: list[str]) -> tuple[str, bool]:
    """A verbatim window of at most MAX_WEB_EXCERPT_WORDS words around the first term."""
    if quote_words(sentence) <= MAX_WEB_EXCERPT_WORDS and len(sentence) <= MAX_WEB_EXCERPT_CHARS:
        return sentence, False
    spans = [m.span() for m in _WORD.finditer(sentence)]
    if not spans:
        return sentence[:MAX_WEB_EXCERPT_CHARS], True
    low = sentence.casefold()
    first = min((low.find(t) for t in terms if low.find(t) >= 0), default=0)
    start_i = next((i for i, (a, b) in enumerate(spans) if b > first), 0)
    start_i = max(0, start_i - 3)
    n = MAX_WEB_EXCERPT_WORDS
    while n > 0:
        window = spans[start_i : start_i + n]
        quote = sentence[window[0][0] : window[-1][1]]
        if len(quote) <= MAX_WEB_EXCERPT_CHARS and quote_words(quote) <= MAX_WEB_EXCERPT_WORDS:
            return quote, True
        n -= 1
    return sentence[spans[start_i][0] : spans[start_i][1]][:MAX_WEB_EXCERPT_CHARS], True


@dataclass(frozen=True)
class ExtractedFact:
    quote: str
    matched_terms: tuple[str, ...]
    truncated: bool


@dataclass(frozen=True)
class Extraction:
    facts: list[ExtractedFact]
    title: str | None
    instruction_like_removed: int
    sentences_seen: int


def extract_facts(page: WebPage, terms: list[str], limit: int = MAX_FACTS_PER_PAGE) -> Extraction:
    """Pick up to `limit` short verbatim quotes that mention request terms.

    Ranking (deterministic): more distinct matched terms first, then earlier position on
    the page. Instruction-like sentences and sentences containing local-path shapes are
    dropped before ranking; the number of instruction-like ones is reported.
    """
    raw = page.decoded()
    title = html_title(raw) if "html" in page.content_type else None
    if title is not None and (is_instruction_like(title) or looks_like_local_path(title)):
        title = None
    sents = sentences(page.text())
    flagged = 0
    scored: list[tuple[int, int, str, tuple[str, ...]]] = []
    for pos, s in enumerate(sents):
        if is_instruction_like(s):
            flagged += 1
            continue
        if looks_like_local_path(s) or quote_words(s) < 4:
            continue
        low = s.casefold()
        hit = tuple(t for t in terms if t in low)
        if hit:
            scored.append((-len(hit), pos, s, hit))
    scored.sort(key=lambda x: (x[0], x[1]))
    facts: list[ExtractedFact] = []
    seen: set[str] = set()
    for _, _, s, hit in scored:
        quote, cut = _quote_window(s, list(hit))
        if quote in seen or looks_like_local_path(quote):
            continue
        seen.add(quote)
        facts.append(ExtractedFact(quote, hit, cut))
        if len(facts) >= limit:
            break
    return Extraction(facts, title, flagged, len(sents))


def short_title(title: str | None) -> str | None:
    """A page title cut to the web-quote limits (used when a page yields no fact)."""
    if not title:
        return None
    t = clean_text(title).replace("\n", " ")
    if is_instruction_like(t) or quote_words(t) < 1:
        return None
    q, _ = _quote_window(t, [])
    return q or None
