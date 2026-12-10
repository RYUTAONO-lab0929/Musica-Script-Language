"""Keep the local API off the Starlette features named in the 1.x advisories, and refuse Host
values that could reshape the request URL (#202)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from musicascript.api import Settings, create_app
from musicascript.api.security import LocalRequestGuard

API_DIR = Path(__file__).resolve().parents[1] / "src" / "musicascript" / "api"

# token -> advisory it keeps us away from
FORBIDDEN = {
    "request.url": "GHSA-86qp-5c8j-p5mr (Host header poisons request.url)",
    ".form(": "GHSA-82w8-qh3p-5jfq (urlencoded form limits ignored)",
    "Form(": "GHSA-82w8-qh3p-5jfq (form parsing)",
    "UploadFile": "GHSA-82w8-qh3p-5jfq (multipart form parsing)",
    "StaticFiles": "GHSA-wqp7-x3pw-xc5r (StaticFiles UNC SSRF)",
    "HTTPEndpoint": "GHSA-x746-7m8f-x49c (HTTPEndpoint getattr dispatch)",
}


def _scan(root: Path) -> list[str]:
    return [
        f"{path.relative_to(root)}:{lineno}: {token!r} -> {why}"
        for path in sorted(root.rglob("*.py"))
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        for token, why in FORBIDDEN.items()
        if token in line
    ]


def test_api_package_avoids_advisory_features() -> None:
    assert any(API_DIR.rglob("*.py")), f"no sources found under {API_DIR}"
    hits = _scan(API_DIR)
    assert not hits, "musicascript.api uses an advisory-affected Starlette feature:\n" + "\n".join(
        hits
    )


def test_scan_catches_each_token(tmp_path: Path) -> None:
    # the guard must not silently match nothing (e.g. after a typo in a token)
    for i, token in enumerate(FORBIDDEN):
        case = tmp_path / f"case{i}"
        case.mkdir()
        (case / "m.py").write_text(f"x = {token}\n", encoding="utf-8")
        assert any(f"{token!r} ->" in h for h in _scan(case)), token


# ------------------------------------------------------------- Host header guard
def _call_guard(host: bytes | None, extra: list[tuple[bytes, bytes]] | None = None) -> int:
    """Run LocalRequestGuard on a bare GET and return the response status."""
    reached: list[bool] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        reached.append(True)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    headers = list(extra or [])
    if host is not None:
        headers.append((b"host", host))
    scope = {"type": "http", "method": "GET", "path": "/health", "headers": headers}
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg: Any) -> None:
        sent.append(msg)

    guard = LocalRequestGuard(app, origins=("http://localhost:3000",))
    asyncio.run(guard(scope, receive, send))
    status = int(sent[0]["status"])
    assert (status == 200) == bool(reached)
    return status


@pytest.mark.parametrize(
    "host",
    [b"localhost", b"localhost:8765", b"127.0.0.1:8765", b"testserver"],
)
def test_guard_accepts_plain_hosts(host: bytes) -> None:
    assert _call_guard(host) == 200


def test_guard_accepts_missing_host() -> None:
    # HTTP/1.0 clients may omit Host; TrustedHostMiddleware decides about those.
    assert _call_guard(None) == 200


@pytest.mark.parametrize(
    "host",
    [
        pytest.param(b"localhost:8765/jobs?", id="slash"),
        pytest.param(b"localhost/admin", id="slash-no-port"),
        pytest.param(b"localhost:8765?x=1", id="question-mark"),
        pytest.param(b"localhost:8765#frag", id="hash"),
        pytest.param(b"user@localhost:8765", id="at"),
        pytest.param(b"localhost :8765", id="space"),
        pytest.param(b"localhost\t:8765", id="tab"),
        pytest.param(b"localhost\r\n:8765", id="crlf"),
        pytest.param(b"localhost\x00", id="nul"),
        pytest.param(b"localhost\x1b", id="escape"),
        pytest.param(b"localhost\x7f", id="del"),
    ],
)
def test_guard_rejects_malformed_host(host: bytes) -> None:
    assert _call_guard(host) == 400


def test_guard_checks_every_host_header() -> None:
    assert _call_guard(b"localhost", extra=[(b"Host", b"localhost/x")]) == 400


@pytest.mark.parametrize(
    "host", ["testserver:80/jobs?", "testserver/x", "testserver:80?x=1", "user@testserver"]
)
def test_app_rejects_host_with_url_delimiters(tmp_path: Path, host: str) -> None:
    """The app refuses a Host that could reshape the request URL. Starlette 0.x
    TrustedHostMiddleware let `testserver:80/jobs?` through (it compared only the part before
    `:`) and LocalRequestGuard caught it; Starlette >= 1.3.1 refuses it first. Either layer
    may answer, but the request must never reach a route. The guard keeps its own checks
    (tests above) in case either layer changes again."""
    settings = Settings(
        jobs_dir=tmp_path / "jobs",
        allowed_hosts=("127.0.0.1", "localhost", "testserver"),
        min_free_bytes=0,
    )
    app = create_app(settings)
    assert LocalRequestGuard in [m.cls for m in app.user_middleware]
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    r = client.get("/health", headers={"host": host})
    assert r.status_code == 400
    assert r.text.lower() in ("invalid host header", '{"detail":"invalid host header"}')
