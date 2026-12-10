"""HTTP-level protections for the local API: body size limit, cross-site request guard and
redaction of local paths in outgoing data."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from musicascript import assets

from .settings import Settings

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class _TooLarge(Exception):
    pass


class BodyLimitMiddleware:
    """Reject request bodies above `max_bytes` (declared or streamed) with 413."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app, self.max_bytes = app, max_bytes

    async def _reject(self, send: Send) -> None:
        body = json.dumps({"detail": f"request body exceeds {self.max_bytes} bytes"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self.max_bytes):
            await self._reject(send)
            return
        seen = 0
        started = overflow = False

        async def limited_receive() -> Message:
            nonlocal seen, overflow
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > self.max_bytes:
                    overflow = True
                    raise _TooLarge
            return msg

        async def tracking_send(msg: Message) -> None:
            nonlocal started
            if overflow:
                # the app may have turned _TooLarge into its own error response: replace it
                if not started and msg["type"] == "http.response.start":
                    started = True
                    await self._reject(send)
                return
            started = started or msg["type"] == "http.response.start"
            await send(msg)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _TooLarge:
            if not started:
                started = True
                await self._reject(send)


async def _send_json(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})


# Bytes that may never appear in a Host header value: URL delimiters that would let the value
# rewrite the path, query, fragment or userinfo of the request URL Starlette builds
# (#202, GHSA-86qp-5c8j-p5mr), plus whitespace and control characters.
_BAD_HOST_BYTES = frozenset(b"/?#@\x7f" + bytes(range(0x21)))


def _host_is_malformed(headers: list[tuple[bytes, bytes]]) -> bool:
    """True if any `Host` header holds a byte from `_BAD_HOST_BYTES`. Starlette >= 1.0 already
    rejects such hosts in TrustedHostMiddleware; this guard keeps the check independent of it and
    checks every `Host` header, not just the first."""
    return any(k.lower() == b"host" and not _BAD_HOST_BYTES.isdisjoint(v) for k, v in headers)


class LocalRequestGuard:
    """CSRF / cross-site protection, independent of CORS (which only hides responses).

    - a `Host` header containing `/`, `?`, `#`, `@`, whitespace or a control character is
      refused (400; #202), so it can never reshape the request URL;
    - a request carrying an `Origin` that is not one of the exact allowed origins (the Studio
      UI, plus operator opt-ins; #192 L1) is refused (403);
    - a browser-declared `Sec-Fetch-Site: cross-site` request is refused (403);
    - non-empty POST bodies must be `application/json` (415). Browsers cannot send that content type
      cross-origin without a CORS preflight, which only allowed origins pass.
    """

    def __init__(self, app: ASGIApp, origins: tuple[str, ...]) -> None:
        self.app = app
        self.origins = frozenset(o.encode("latin-1") for o in origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw_headers = list(scope.get("headers") or [])
        if _host_is_malformed(raw_headers):
            await _send_json(send, 400, "invalid host header")
            return
        headers = {k.lower(): v for k, v in raw_headers}
        origin = headers.get(b"origin")
        if origin is not None and origin not in self.origins:
            await _send_json(send, 403, "cross-origin request refused")
            return
        if headers.get(b"sec-fetch-site", b"").lower() == b"cross-site":
            await _send_json(send, 403, "cross-site request refused")
            return
        has_body = headers.get(b"content-length", b"0") != b"0" or (b"transfer-encoding" in headers)
        if scope["method"] == "POST" and has_body:
            ctype = headers.get(b"content-type", b"").split(b";")[0].strip().lower()
            if ctype != b"application/json":
                await _send_json(send, 415, "POST bodies must be application/json")
                return
        await self.app(scope, receive, send)


# file:// URLs, absolute POSIX paths with at least two components, and home-relative paths
# (`~/x`, `~user/x`; a username starts with a letter or `_`, so `~5/8` stays).
_ABS_PATH_RE = re.compile(
    r"file://[^\s\"'<>]*"
    r"|(?<![\w.~:/<>])/(?:[^\s\"'<>/]+/)+[^\s\"'<>]*"
    r"|(?<![\w~/])~(?:[A-Za-z_][\w.-]*)?/[^\s\"'<>]*"
)


class Redactor:
    """Replace local paths in outgoing data: known prefixes (asset roots, jobs dir, MusicaScript
    home) become labelled placeholders, any other absolute path becomes `<path>`."""

    def __init__(self, settings: Settings) -> None:
        pairs: dict[str, str] = {}
        try:
            for root in assets.load_roots():
                pairs[str(root.path)] = f"<root:{root.label}>"
        except assets.AssetConfigError:
            pass
        for p, label in (
            (settings.jobs_dir.expanduser(), "<jobs>"),
            (assets.home_dir().expanduser(), "<musicascript-home>"),
        ):
            pairs[str(p)] = label
            pairs[str(p.resolve())] = label
        self.pairs = sorted(pairs.items(), key=lambda kv: -len(kv[0]))

    def text(self, v: str, generic: bool = True) -> str:
        for prefix, repl in self.pairs:
            v = v.replace(prefix, repl)
        return _ABS_PATH_RE.sub("<path>", v) if generic else v

    def __call__(self, v: Any, generic: bool = True) -> Any:
        """`generic=False` only replaces the known local prefixes; use it for user content
        (e.g. Music IR titles or metadata) where a "/a/b" string is not a path."""
        if isinstance(v, str):
            return self.text(v, generic)
        if isinstance(v, dict):  # keys too: e.g. a mapping keyed by file path
            return {
                (self.text(k, generic) if isinstance(k, str) else k): self(x, generic)
                for k, x in v.items()
            }
        if isinstance(v, list | tuple):
            return [self(x, generic) for x in v]
        return v
