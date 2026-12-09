"""Offline tests for the IMSLP metadata collector (no network)."""

from __future__ import annotations

import errno
import fcntl
import gzip
import http.client
import io
import json
import os
import random
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
import urllib.response
import zlib
from pathlib import Path

import pytest

from musicascript.datasets.imslp import __main__ as imslp_cli
from musicascript.datasets.imslp import collector as collector_mod
from musicascript.datasets.imslp import storage as storage_mod
from musicascript.datasets.imslp.collector import CollectorConfig, collect, store_file
from musicascript.datasets.imslp.http import (
    FetchError,
    PoliteClient,
    RobotsDisallowed,
    backoff_delay,
    build_opener,
    decode_body,
    parse_retry_after,
    urllib_transport,
)
from musicascript.datasets.imslp.storage import (
    CollectorStopped,
    StorageGuard,
    diskutil_internal,
    open_db,
    volume_mount,
)
from musicascript.datasets.imslp.verify import CorruptFile, check_file, hashes
from musicascript.datasets.imslp.wikitext import (
    PARSER_VERSION,
    SectionIndex,
    parse_composer,
    parse_work,
)

ROBOTS = b"""User-agent: *
Disallow: /index.php
Disallow: /images/
Disallow: /imglnks/
Disallow: /wiki/Special:
Crawl-delay: 2
"""

COMPOSER = """{{#imslpcomposer:
|Birth Date=ca.1300
|Died Year=1377|Died Month=04|Died Day=13
|Time Period=Medieval
|Nationality=French
}}"""

WORK = """{{#fte:imslppage
| *****AUDIO***** =
===Synthesized/MIDI===
=====For 3 Viols=====
{{#fte:imslpaudio
|File Name 1=PMLP1-a.mp3
|File Description 1=Synthesized Performance
|Performers=MIDI
|Copyright=Creative Commons Attribution-NonCommercial-ShareAlike 4.0
}}
| *****FILES***** =
===Arrangements and Transcriptions===
=====For 3 Viols (Test)=====
{{#fte:imslpfile
|File Name 1=PMLP1-a.pdf
|File Description 1=Complete Score
|File Name 2=PMLP1-b.pdf
|File Description 2=Parts
|Arranger={{LinkArr|Test|Person}}
|Image Type=Typeset
|Publisher Information=Test Edition, 2018.
|Copyright=Public Domain
}}
| *****WORK INFO*****
|Work Title=Test Ballade
|Opus/Catalogue Number=B 31
|Year/Date of Composition=1360s
|Piece Style=Medieval
|Instrumentation=2 sopranos, tenor
|Tags=ballads ; 3vv
| *****COMMENTS***** =
| *****END OF TEMPLATE***** }}"""

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class FakeIMSLP:
    """Transport answering api.php queries from fixtures."""

    def __init__(self, fail_first: int = 0) -> None:
        self.calls: list[str] = []
        self.fail_first = fail_first

    def __call__(
        self, req: urllib.request.Request, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        url = req.full_url
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return 200, {}, ROBOTS
        if self.fail_first > 0:
            self.fail_first -= 1
            return 429, {"Retry-After": "7"}, b""
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        if q.get("list") == "categorymembers":
            if "cmcontinue" not in q:
                body = {
                    "query": {
                        "categorymembers": [{"pageid": 1, "ns": 0, "title": "Test Ballade (X)"}]
                    },
                    "query-continue": {"categorymembers": {"cmcontinue": "page|2"}},
                }
            else:
                body = {
                    "query": {"categorymembers": [{"pageid": 2, "ns": 0, "title": "Empty (X)"}]}
                }
        elif q.get("prop") == "imageinfo":
            pages = {}
            for i, t in enumerate(q["titles"].split("|")):
                if t.endswith("b.pdf"):
                    pages[str(-1 - i)] = {"title": t, "missing": ""}
                    continue
                pages[str(100 + i)] = {
                    "title": t,
                    "imageinfo": [
                        {
                            "size": len(PDF),
                            "sha1": hashes_bytes(PDF)[0] if t.endswith(".pdf") else "0" * 40,
                            "mime": "application/pdf",
                            "url": "//imslp.org/images/x/" + t[5:],
                            "descriptionurl": "http://imslp.org/wiki/" + t,
                        }
                    ],
                }
            body = {"query": {"pages": pages}}
        elif "pageids" in q:
            pages = {}
            for pid in q["pageids"].split("|"):
                text = (
                    WORK
                    if pid == "1"
                    else "{{#fte:imslppage\n| *****WORK INFO*****\n|Work Title=Empty\n}}"
                )
                pages[pid] = {
                    "pageid": int(pid),
                    "title": f"P{pid}",
                    "revisions": [{"revid": 9, "*": text}],
                }
            body = {"query": {"pages": pages}}
        else:
            body = {
                "query": {
                    "pages": {
                        "5": {"pageid": 5, "title": q["titles"], "revisions": [{"*": COMPOSER}]}
                    }
                }
            }
        return 200, {}, json.dumps(body).encode()


def hashes_bytes(b: bytes) -> tuple[str, str]:
    import hashlib

    return hashlib.sha1(b).hexdigest(), hashlib.sha256(b).hexdigest()  # noqa: S324


def make_client(tmp: Path, transport: FakeIMSLP, slept: list[float]) -> PoliteClient:
    clock = [0.0]

    def sleep(s: float) -> None:
        slept.append(s)
        clock[0] += s

    return PoliteClient(
        cache_dir=tmp / "cache" / "api",
        transport=transport,
        sleep=sleep,
        clock=lambda: clock[0],
        rng=random.Random(1),
        sleep_slice_s=1e9,  # record whole waits; slicing is tested separately
    )


def guard(tmp: Path, **kw: object) -> StorageGuard:
    return StorageGuard(tmp, allow_internal=True, min_reserve_bytes=0, reserve_fraction=0.0, **kw)  # type: ignore[arg-type]


def test_parse_composer_and_work() -> None:
    c = parse_composer(COMPOSER)
    assert (c.birth_year, c.death_year, c.death_date) == (1300, 1377, "1377-04-13")
    assert (c.period, c.nationality) == ("Medieval", "French")
    w = parse_work(WORK)
    assert w.info["Work Title"] == "Test Ballade" and w.info["Opus/Catalogue Number"] == "B 31"
    kinds = sorted((f.kind, f.file_name) for f in w.files)
    assert kinds == [
        ("recording", "PMLP1-a.mp3"),
        ("score", "PMLP1-a.pdf"),
        ("score", "PMLP1-b.pdf"),
    ]
    pdf = next(f for f in w.files if f.file_name == "PMLP1-b.pdf")
    assert pdf.description == "Parts" and "For 3 Viols (Test)" in pdf.section
    assert pdf.fields["Copyright"] == "Public Domain"


def test_retry_after_and_backoff() -> None:
    assert parse_retry_after("120") == 120
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", now=1445412480 - 10) == pytest.approx(
        10
    )
    assert parse_retry_after("999999") == 3600
    assert parse_retry_after("garbage") is None
    rng = random.Random(0)
    assert all(0 <= backoff_delay(a, rng) <= min(300, 2 * 2**a) for a in range(1, 12))


def test_client_honours_retry_after_and_pacing(tmp_path: Path) -> None:
    slept: list[float] = []
    fake = FakeIMSLP(fail_first=2)
    client = make_client(tmp_path, fake, slept)
    data = client.api({"action": "query", "titles": "Category:X", "prop": "revisions"})
    assert "query" in data
    assert slept.count(7.0) == 2  # Retry-After used, not our own backoff
    assert client.min_interval_s == 2.0  # crawl-delay from robots.txt
    n = len(fake.calls)
    client.api({"action": "query", "titles": "Category:X", "prop": "revisions"})
    assert len(fake.calls) == n  # served from on-disk cache (resume without refetch)


def test_client_refuses_robots_disallowed(tmp_path: Path) -> None:
    client = make_client(tmp_path, FakeIMSLP(), [])
    with pytest.raises(RobotsDisallowed):
        client.get("https://imslp.org/images/a/b/x.pdf")
    with pytest.raises(RobotsDisallowed):
        client.get("https://imslp.org/index.php?title=Special:ImagefromIndex/1")


def test_client_gives_up(tmp_path: Path) -> None:
    def down(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
        return (200, {}, ROBOTS) if req.full_url.endswith("robots.txt") else (503, {}, b"")

    client = make_client(tmp_path, FakeIMSLP(), [])
    client.transport = down
    with pytest.raises(FetchError):
        client.get("https://imslp.org/api.php?action=query")


def test_collect_end_to_end_and_resume(tmp_path: Path) -> None:
    fake = FakeIMSLP()
    cfg = CollectorConfig(
        root=tmp_path, composers=["Machaut, Guillaume de"], max_works=None, try_downloads=True
    )
    s = collect(cfg, client=make_client(tmp_path, fake, []), guard=guard(tmp_path))
    assert s["composers"] == 1 and s["works_parsed"] == 2
    assert s["score_files"] == 2 and s["recording_files"] == 1
    assert s["files_by_status"].get("blocked_robots") == 2  # a.pdf and a.mp3, never fetched
    assert not any("/images/" in u for u in fake.calls)
    con = open_db(tmp_path)
    row = con.execute("SELECT * FROM files WHERE file_name='PMLP1-a.pdf'").fetchone()
    assert row["license"] == "Public Domain" and row["edition"] == "Test Edition, 2018."
    assert row["arranger"] == "Test Person" and row["sha1_remote"] == hashes_bytes(PDF)[0]
    missing = con.execute("SELECT error FROM files WHERE file_name='PMLP1-b.pdf'").fetchone()
    assert missing["error"] == "file page missing on IMSLP"
    comp = con.execute("SELECT * FROM composers").fetchone()
    assert comp["name"] == "Guillaume de Machaut" and comp["period"] == "Medieval"
    work = con.execute("SELECT * FROM works WHERE pageid=1").fetchone()
    assert work["opus"] == "B 31" and work["instrumentation"] == "2 sopranos, tenor"
    # rerun: everything cached / already done -> only robots.txt is fetched again
    fake2 = FakeIMSLP()
    collect(cfg, client=make_client(tmp_path, fake2, []), guard=guard(tmp_path))
    assert [u for u in fake2.calls if not u.endswith("robots.txt")] == []


def test_api_urls_never_end_in_a_file_extension(tmp_path: Path) -> None:
    """MediaWiki 302-redirects query strings ending in e.g. ".pdf" (IE extension guard)."""
    fake = FakeIMSLP()
    cfg = CollectorConfig(root=tmp_path, composers=["Machaut, Guillaume de"], max_works=None)
    collect(cfg, client=make_client(tmp_path, fake, []), guard=guard(tmp_path))
    api_calls = [u for u in fake.calls if "/api.php?" in u]
    assert any("titles=" in u for u in api_calls)
    for u in api_calls:
        tail = u.rsplit("&", 1)[-1]
        assert tail == "utf8=1", u


def test_max_works_caps_listing(tmp_path: Path) -> None:
    cfg = CollectorConfig(root=tmp_path, composers=["X"], max_works=1)
    s = collect(cfg, client=make_client(tmp_path, FakeIMSLP(), []), guard=guard(tmp_path))
    assert s["works_parsed"] == 1 and s["works_listed_pending"] == 0


def test_storage_guard_rules(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        volume_mount(Path("/Users/x/data"))
    assert volume_mount(Path("/Volumes/SSD/a/b")) == Path("/Volumes/SSD")
    with pytest.raises(ValueError):
        StorageGuard(Path("/tmp/not-a-volume"))
    g = StorageGuard(tmp_path, allow_internal=True, min_reserve_bytes=10**18)
    with pytest.raises(CollectorStopped):
        g.check()  # reserve larger than any disk
    g2 = guard(tmp_path / "gone")
    with pytest.raises(CollectorStopped):
        g2.check()  # root vanished (e.g. SSD unplugged)


def test_low_space_stops_collection_safely(tmp_path: Path) -> None:
    cfg = CollectorConfig(root=tmp_path, composers=["X"])
    g = guard(tmp_path)
    g.ensure_dirs()
    g.min_reserve_bytes = 10**18
    with pytest.raises(CollectorStopped):
        collect(cfg, client=make_client(tmp_path, FakeIMSLP(), []), guard=g)


def test_verify_formats(tmp_path: Path) -> None:
    good = tmp_path / "a.pdf"
    good.write_bytes(PDF)
    check_file(good, "pdf")
    bad = tmp_path / "b.pdf"
    bad.write_bytes(PDF[:20])
    with pytest.raises(CorruptFile):
        check_file(bad, "pdf")
    mid = tmp_path / "a.mid"
    mid.write_bytes(b"MThd\x00\x00\x00\x06\x00\x00\x00\x01\x00`")
    check_file(mid, "mid")
    xml = tmp_path / "a.musicxml"
    xml.write_text('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    with pytest.raises(CorruptFile):
        check_file(xml, "musicxml")
    with pytest.raises(CorruptFile):
        check_file(good, "exe")


def test_store_file_dedups_and_never_overwrites(tmp_path: Path) -> None:
    g = guard(tmp_path)
    collect(
        CollectorConfig(root=tmp_path, composers=["X"], max_works=None),
        client=make_client(tmp_path, FakeIMSLP(), []),
        guard=g,
    )
    con = open_db(tmp_path)
    fid = con.execute("SELECT id FROM files WHERE file_name='PMLP1-a.pdf'").fetchone()[0]
    src = tmp_path / "manual.pdf"
    src.write_bytes(PDF)
    assert store_file(g, con, fid, src, "imported") == "stored"
    assert store_file(g, con, fid, src, "imported") == "duplicate"
    row = con.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    assert row["status"] == "imported" and row["sha256"] == hashes(src)[1]
    assert not Path(row["local_path"]).is_absolute()
    wrong = tmp_path / "wrong.pdf"
    wrong.write_bytes(PDF + b"x")
    with pytest.raises(CorruptFile):  # SHA-1 / size mismatch with IMSLP metadata
        store_file(g, con, fid, wrong, "imported")


def test_gzipped_robots_still_disallow_files(tmp_path: Path) -> None:
    """Regression: IMSLP serves robots.txt gzip-compressed even for Accept-Encoding: identity."""
    import gzip

    def gz(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
        return 200, {}, gzip.compress(ROBOTS)

    client = make_client(tmp_path, FakeIMSLP(), [])
    client.transport = gz
    assert not client.allowed("https://imslp.org/images/d/dc/x.pdf")
    assert client.allowed("https://imslp.org/api.php?action=query")
    assert client.min_interval_s == 2.0


def test_unparseable_robots_fails_closed(tmp_path: Path) -> None:
    for body in (b"\x00\x01garbage", b"User-agent: *\nDisallow:\n"):

        def bad(
            req: urllib.request.Request, timeout: float, b: bytes = body
        ) -> tuple[int, dict[str, str], bytes]:
            return 200, {}, b

        client = make_client(tmp_path, FakeIMSLP(), [])
        client.transport = bad
        with pytest.raises(FetchError):
            client.load_robots()


def test_other_hosts_are_never_allowed(tmp_path: Path) -> None:
    client = make_client(tmp_path, FakeIMSLP(), [])
    for url in (
        "https://imslp.eu/files/x.pdf",
        "https://petruccimusiclibrary.ca/files/x.pdf",
        "http://imslp.org/api.php",
        "https://imslp.org.evil.example/api.php",
    ):
        assert not client.allowed(url), url


def test_person_template_redirect_and_midi_kind(tmp_path: Path) -> None:
    from musicascript.datasets.imslp.collector import _apply_work, file_kind

    c = parse_composer(
        "intro\n{{#fte:person\n|Born Year=1685|Born Month=3|Born Day=21\n|Died Year=1750\n|Nationality=German\n|Time Period=Baroque\n}}"
    )
    assert (c.birth_date, c.death_year, c.period, c.nationality) == (
        "1685-3-21",
        1750,
        "Baroque",
        "German",
    )
    assert file_kind("mid", "recording") == "midi"
    assert file_kind("mp3", "recording") == "recording"
    assert file_kind("pdf", "score") == "score"
    con = open_db(tmp_path)
    con.execute("INSERT INTO works(pageid, composer_id, status) VALUES (7, 'X', 'listed')")
    _apply_work(con, 7, "T", 1, "#REDIRECT [[Other Work (Someone, Else)]]\n[[Category:X]]")
    row = con.execute("SELECT status, title FROM works WHERE pageid=7").fetchone()
    assert (row["status"], row["title"]) == ("redirect", "Other Work (Someone, Else)")


def test_imageinfo_batch_splits_on_server_errors(tmp_path: Path) -> None:
    fake = FakeIMSLP()

    def picky(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(req.full_url).query))
        if q.get("prop") == "imageinfo" and "|" in q["titles"]:
            return 502, {}, b""  # server rejects multi-title requests
        return fake(req, timeout)

    client = make_client(tmp_path, fake, [])
    client.transport = picky
    s = collect(
        CollectorConfig(root=tmp_path, composers=["X"], max_works=None),
        client=client,
        guard=guard(tmp_path),
    )
    con = open_db(tmp_path)
    row = con.execute("SELECT sha1_remote FROM files WHERE file_name='PMLP1-a.pdf'").fetchone()
    assert row["sha1_remote"] == hashes_bytes(PDF)[0]
    assert s["metadata_fetch_failed"] == 0


# --- review fixes: redirects, circuit breaker, bad bodies, storage, parser versions ---------


def _response(url: str, code: int, body: bytes, headers: dict[str, str]) -> io.IOBase:
    msg = http.client.HTTPMessage()
    for k, v in headers.items():
        msg[k] = v
    resp = urllib.response.addinfourl(io.BytesIO(body), msg, url, code)
    resp.msg = "x"  # type: ignore[attr-defined]
    return resp


class FakeHTTPS(urllib.request.HTTPSHandler):
    """In-process https handler for the real urllib opener (no sockets)."""

    def __init__(self) -> None:
        super().__init__()
        self.opened: list[str] = []

    def https_open(self, req: urllib.request.Request) -> io.IOBase:  # type: ignore[override]
        url = req.full_url
        self.opened.append(url)
        if url.endswith("/robots.txt"):
            return _response(url, 200, ROBOTS, {})
        return _response(url, 302, b"", {"Location": "https://imslp.org/images/a/b/x.pdf"})


def test_real_transport_refuses_redirects(tmp_path: Path) -> None:
    handler = FakeHTTPS()
    opener = build_opener(handler)
    client = make_client(tmp_path, FakeIMSLP(), [])
    client.transport = lambda req, t: urllib_transport(req, t, opener=opener)
    with pytest.raises(FetchError) as ei:
        client.get("https://imslp.org/api.php?action=query&titles=X")
    assert ei.value.status == 302
    assert not any("/images/" in u for u in handler.opened)
    assert len(handler.opened) == 2  # robots.txt + one request; a 3xx is not retried


def _api_only(answer: tuple[int, dict[str, str], bytes]) -> FakeIMSLP:
    class T(FakeIMSLP):
        def __call__(
            self, req: urllib.request.Request, timeout: float
        ) -> tuple[int, dict[str, str], bytes]:
            self.calls.append(req.full_url)
            return (200, {}, ROBOTS) if req.full_url.endswith("/robots.txt") else answer

    return T()


def test_403_stops_run_after_one_request(tmp_path: Path) -> None:
    fake = _api_only((403, {}, b""))
    cfg = CollectorConfig(root=tmp_path, composers=["A", "B", "C", "D"])
    s = collect(cfg, client=make_client(tmp_path, fake, []), guard=guard(tmp_path))
    assert s["stopped"] and "refused" in s["stopped"]
    assert s["http_requests"] == 2  # robots.txt + the refused call, nothing more


def test_429_after_retries_stops(tmp_path: Path) -> None:
    fake = _api_only((429, {"Retry-After": "1"}, b""))
    cfg = CollectorConfig(root=tmp_path, composers=["A", "B", "C"])
    s = collect(cfg, client=make_client(tmp_path, fake, []), guard=guard(tmp_path))
    assert s["stopped"] and s["http_requests"] == 1 + 5


def test_html_maintenance_page_is_fetch_error_and_trips_breaker(tmp_path: Path) -> None:
    fake = _api_only((200, {}, b"<html><body>Down for maintenance</body></html>"))
    cfg = CollectorConfig(root=tmp_path, composers=["A", "B", "C", "D", "E"])
    s = collect(cfg, client=make_client(tmp_path, fake, []), guard=guard(tmp_path))
    assert s["stopped"] and "3 consecutive" in s["stopped"]
    assert s["http_requests"] == 1 + 3
    assert not list((tmp_path / "cache").rglob("*.json.gz"))  # bad bodies are never cached
    con = open_db(tmp_path)  # DB was closed cleanly and is reusable
    assert (
        con.execute("SELECT COUNT(*) FROM events WHERE message='composer failed'").fetchone()[0]
        == 2
    )


@pytest.mark.parametrize(
    "body",
    [b'{"batchcomplete": ""}', b'{"query": {}}', b'{"query": {"pages": []}}', b"[1]"],
)
def test_missing_keys_are_fetch_errors(tmp_path: Path, body: bytes) -> None:
    client = make_client(tmp_path, _api_only((200, {}, body)), [])
    with pytest.raises(FetchError):
        client.api({"action": "query", "titles": "X"}, require=("query", "pages"))


def test_decode_body_errors_and_cap() -> None:
    assert decode_body(gzip.compress(b"abc"), {}) == b"abc"
    raw = zlib.compressobj(wbits=-15)
    assert decode_body(raw.compress(b"xyz") + raw.flush(), {"Content-Encoding": "deflate"}) == (
        b"xyz"
    )
    with pytest.raises(FetchError):
        decode_body(b"\x1f\x8bnot gzip at all", {})
    with pytest.raises(FetchError):
        decode_body(gzip.compress(b"abc")[:-12], {})  # truncated
    with pytest.raises(FetchError):
        decode_body(gzip.compress(b"0" * 10_000), {}, cap=1000)  # decompression bomb


def test_robots_wildcards_fail_closed(tmp_path: Path) -> None:
    for extra in (b"Disallow: /*.pdf\n", b"Allow: /wiki/X$\n"):
        body = ROBOTS + extra
        client = make_client(tmp_path, _api_only((200, {}, b"{}")), [])
        client.transport = lambda req, t, b=body: (200, {}, b)
        with pytest.raises(FetchError, match="patterns"):
            client.load_robots()


def test_retry_sleep_is_interruptible_and_final_attempt_not_announced(tmp_path: Path) -> None:
    logs: list[str] = []
    slept: list[float] = []
    client = make_client(tmp_path, _api_only((503, {"Retry-After": "3600"}, b"")), slept)
    client.sleep_slice_s = 1.0
    client.log = lambda level, msg: logs.append(msg)
    client.should_stop = lambda: sum(slept) >= 5
    with pytest.raises(CollectorStopped):
        client.get("https://imslp.org/api.php?action=query")
    assert sum(slept) <= 6  # not an hour

    logs.clear()
    client = make_client(tmp_path, _api_only((503, {}, b"")), [])
    client.max_retries = 3
    client.log = lambda level, msg: logs.append(msg)
    with pytest.raises(FetchError) as ei:
        client.get("https://imslp.org/api.php?action=query")
    assert ei.value.status == 503
    assert [m.split(" in ")[0] for m in logs if m.startswith("retry")] == ["retry 1/2", "retry 2/2"]
    assert logs[-1].startswith("giving up")


def test_imageinfo_does_not_split_on_404_and_records_errors(tmp_path: Path) -> None:
    fake = FakeIMSLP()

    def nf(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(req.full_url).query))
        if q.get("prop") == "imageinfo":
            fake.calls.append(req.full_url)
            return 404, {}, b""
        return fake(req, timeout)

    client = make_client(tmp_path, fake, [])
    client.transport = nf
    s = collect(
        CollectorConfig(root=tmp_path, composers=["X"], max_works=None),
        client=client,
        guard=guard(tmp_path),
    )
    assert sum("imageinfo" in u for u in fake.calls) == 1  # one batch, no splitting on 4xx
    assert s["metadata_fetch_failed"] == 3 and s["stopped"] is None


def test_duplicate_file_names_across_works_all_get_metadata(tmp_path: Path) -> None:
    g = guard(tmp_path)
    g.ensure_dirs()
    con = open_db(tmp_path)
    for pid in (1, 2):
        con.execute(
            "INSERT INTO files(work_pageid, file_name, format) VALUES (?, 'Shared.pdf', 'pdf')",
            (pid,),
        )
    con.commit()
    client = make_client(tmp_path, FakeIMSLP(), [])
    collector_mod._file_metadata(client, g, con)
    rows = con.execute("SELECT sha1_remote FROM files WHERE file_name='Shared.pdf'").fetchall()
    assert [r[0] for r in rows] == [hashes_bytes(PDF)[0]] * 2


def test_pages_flagged_missing_are_marked_missing(tmp_path: Path) -> None:
    fake = FakeIMSLP()

    def gone(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(req.full_url).query))
        if "pageids" in q:
            fake.calls.append(req.full_url)
            pages = {"1": {"pageid": 1, "title": "P1", "revisions": [{"revid": 9, "*": WORK}]}}
            pages["2"] = {"pageid": 2, "missing": ""}
            return 200, {}, json.dumps({"query": {"pages": pages}}).encode()
        return fake(req, timeout)

    client = make_client(tmp_path, fake, [])
    client.transport = gone
    s = collect(
        CollectorConfig(root=tmp_path, composers=["X"], max_works=None),
        client=client,
        guard=guard(tmp_path),
    )
    assert s["works_parsed"] == 1 and s["works_missing"] == 1 and s["works_listed_pending"] == 0


def test_pages_cut_by_size_limit_stay_listed_and_are_retried(tmp_path: Path) -> None:
    """MediaWiki omits content (and adds `continue`) when the response size limit is hit."""
    fake = FakeIMSLP()
    truncated = [True]

    def limited(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(req.full_url).query))
        if "pageids" in q and truncated[0]:
            fake.calls.append(req.full_url)
            pages: dict[str, object] = {}
            for pid in q["pageids"].split("|"):
                if pid == "1":
                    pages[pid] = {
                        "pageid": 1,
                        "title": "P1",
                        "revisions": [{"revid": 9, "*": WORK}],
                    }
                else:
                    pages[pid] = {"pageid": int(pid), "title": f"P{pid}"}  # no content, no flag
            body = {"continue": {"rvcontinue": "2|9", "continue": "||"}, "query": {"pages": pages}}
            return 200, {}, json.dumps(body).encode()
        return fake(req, timeout)

    cfg = CollectorConfig(root=tmp_path, composers=["X"], max_works=None)
    client = make_client(tmp_path, fake, [])
    client.transport = limited
    s = collect(cfg, client=client, guard=guard(tmp_path))
    assert (s["works_parsed"], s["works_missing"], s["works_listed_pending"]) == (1, 0, 1)
    assert sum("pageids" in u for u in fake.calls) == 2  # batch, then the left-out page again
    truncated[0] = False  # next run: the server answers in full (incomplete answer not cached)
    client = make_client(tmp_path, fake, [])
    client.transport = limited
    s = collect(cfg, client=client, guard=guard(tmp_path))
    assert (s["works_parsed"], s["works_missing"], s["works_listed_pending"]) == (2, 0, 0)


def test_verify_tiny_and_garbage_audio(tmp_path: Path) -> None:
    tiny = tmp_path / "a.mp3"
    tiny.write_bytes(b"\xff")
    with pytest.raises(CorruptFile):
        check_file(tiny, "mp3")
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF\x00\x00garbage-not-a-wave")
    with pytest.raises(CorruptFile):
        check_file(wav, "wav")


def _file_row(tmp_path: Path) -> tuple[StorageGuard, sqlite3.Connection, int, Path]:
    g = guard(tmp_path)
    g.ensure_dirs()
    con = open_db(tmp_path)
    con.execute(
        "INSERT INTO files(work_pageid, file_name, format, size_bytes, sha1_remote)"
        " VALUES (1, 'x.pdf', 'pdf', ?, ?)",
        (len(PDF), hashes_bytes(PDF)[0]),
    )
    con.commit()
    src = tmp_path / "src.pdf"
    src.write_bytes(PDF)
    return g, con, 1, src


def _blob(tmp_path: Path) -> Path:
    sha = hashes_bytes(PDF)[1]
    return tmp_path / "files" / sha[:2] / f"{sha}.pdf"


def _no_rename_excl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collector_mod, "_rename_excl", lambda a, b: False)


def test_store_file_publishes_by_exclusive_rename(tmp_path: Path) -> None:
    g, con, fid, src = _file_row(tmp_path)
    assert store_file(g, con, fid, src, "imported") == "stored"
    assert _blob(tmp_path).read_bytes() == PDF
    assert not list((tmp_path / "files").rglob("*.part-*"))
    if sys.platform == "darwin":  # renamex_np(RENAME_EXCL) never overwrites
        other = tmp_path / "other"
        other.write_bytes(b"x")
        with pytest.raises(FileExistsError):
            collector_mod._rename_excl(other, _blob(tmp_path))
        assert _blob(tmp_path).read_bytes() == PDF


def test_store_file_without_hard_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    g, con, fid, src = _file_row(tmp_path)

    def no_links(a: object, b: object) -> None:
        raise OSError(errno.EPERM, "Operation not permitted")  # exFAT / FAT

    _no_rename_excl(monkeypatch)
    monkeypatch.setattr(os, "link", no_links)
    assert store_file(g, con, fid, src, "imported") == "stored"
    assert _blob(tmp_path).read_bytes() == PDF
    assert not list((tmp_path / "files").rglob("*.part-*"))
    assert store_file(g, con, fid, src, "imported") == "duplicate"


def test_store_file_race_is_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    g, con, fid, src = _file_row(tmp_path)

    def racer(a: object, b: object) -> bool:
        Path(str(b)).write_bytes(PDF)  # another writer won
        raise FileExistsError(errno.EEXIST, "exists")

    monkeypatch.setattr(collector_mod, "_rename_excl", racer)
    assert store_file(g, con, fid, src, "imported") == "duplicate"


def test_store_file_removes_only_its_own_bad_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g, con, fid, src = _file_row(tmp_path)
    _no_rename_excl(monkeypatch)
    monkeypatch.setattr(os, "link", lambda a, b: (_ for _ in ()).throw(OSError(errno.ENOTSUP, "")))
    # the copy fallback is only reached when even a plain rename crosses devices
    monkeypatch.setattr(os, "rename", lambda a, b: (_ for _ in ()).throw(OSError(errno.EXDEV, "")))
    monkeypatch.setattr(collector_mod, "_copy_exclusive", lambda a, b: b.write_bytes(b"bad"))
    with pytest.raises(CorruptFile, match="removed the new blob"):
        store_file(g, con, fid, src, "imported")
    assert not _blob(tmp_path).exists()


def test_bad_referenced_blob_is_left_untouched(tmp_path: Path) -> None:
    g, con, fid, src = _file_row(tmp_path)
    rel = _blob(tmp_path).relative_to(tmp_path)
    _blob(tmp_path).parent.mkdir(parents=True)
    _blob(tmp_path).write_bytes(b"pre-existing, wrong")
    con.execute("UPDATE files SET local_path=? WHERE id=?", (str(rel), fid))
    con.commit()
    with pytest.raises(CorruptFile, match="left untouched"):
        store_file(g, con, fid, src, "imported")
    assert _blob(tmp_path).read_bytes() == b"pre-existing, wrong"


def test_truncated_orphan_blob_is_quarantined_and_replaced(tmp_path: Path) -> None:
    """A crash during an exFAT copy can leave a partial, unreferenced blob."""
    g, con, fid, src = _file_row(tmp_path)
    _blob(tmp_path).parent.mkdir(parents=True)
    _blob(tmp_path).write_bytes(PDF[:10])
    assert store_file(g, con, fid, src, "imported") == "stored"
    assert _blob(tmp_path).read_bytes() == PDF
    quarantined = list((tmp_path / "quarantine").iterdir())
    assert [q.read_bytes() for q in quarantined] == [PDF[:10]]  # moved, never deleted


def test_verify_reports_orphans_and_name_mismatch(tmp_path: Path) -> None:
    g, con, fid, src = _file_row(tmp_path)
    store_file(g, con, fid, src, "imported")
    assert collector_mod.verify_store(con, tmp_path) == []
    d = tmp_path / "files" / "ab"
    d.mkdir()
    (d / ("ab" + "0" * 62 + ".pdf")).write_bytes(PDF)  # name hash != content hash
    (d / "leftover.pdf.part-123").write_bytes(b"x")
    problems = collector_mod.verify_store(con, tmp_path)
    assert sum(p.startswith("ORPHAN") for p in problems) == 2
    assert any("does not match blob name" in p for p in problems)
    _blob(tmp_path).write_bytes(PDF + b"tampered")
    assert any(
        p.startswith("BAD files/") and "sha256" in p
        for p in collector_mod.verify_store(con, tmp_path)
    )


def test_downloads_skip_files_too_big_for_headroom(tmp_path: Path) -> None:
    g, con, fid, _ = _file_row(tmp_path)
    con.execute(
        "UPDATE files SET size_bytes=?, remote_url='https://imslp.org/api.php?f=x' WHERE id=?",
        (10**18, fid),
    )
    con.commit()
    fake = FakeIMSLP()
    client = make_client(tmp_path, fake, [])
    cfg = CollectorConfig(root=tmp_path, composers=[], try_downloads=True)
    collector_mod._downloads(client, g, con, cfg)
    assert con.execute("SELECT status FROM files WHERE id=?", (fid,)).fetchone()[0] == (
        "skipped_space"
    )
    assert [u for u in fake.calls if not u.endswith("robots.txt")] == []
    # a breached reserve still stops the whole run
    con.execute("UPDATE files SET status='metadata', size_bytes=1 WHERE id=?", (fid,))
    con.commit()
    g.min_reserve_bytes = 10**18
    with pytest.raises(CollectorStopped):
        collector_mod._downloads(client, g, con, cfg)


def test_downloads_are_opt_in() -> None:
    assert CollectorConfig(root=Path("/x"), composers=[]).try_downloads is False


def test_storage_guard_realpath_and_internal_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="internal"):
        StorageGuard(Path("/Volumes/Fake/data"), internal_probe=lambda m: True)
    with pytest.raises(ValueError, match="could not confirm"):  # unknown on macOS: refuse
        StorageGuard(Path("/Volumes/Fake/data"), internal_probe=lambda m: None, platform="darwin")
    g = StorageGuard(Path("/Volumes/Fake/data"), internal_probe=lambda m: None, platform="linux")
    assert g.mount == Path("/Volumes/Fake")
    g = StorageGuard(Path("/Volumes/Fake/data"), internal_probe=lambda m: False)
    assert g.mount == Path("/Volumes/Fake")
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    assert StorageGuard(tmp_path / "link", allow_internal=True).root == Path(os.path.realpath(real))

    def absent(*a: object, **k: object) -> None:
        raise FileNotFoundError("diskutil")

    monkeypatch.setattr(storage_mod.subprocess, "run", absent)
    assert diskutil_internal(Path("/Volumes/Fake")) is None
    import plistlib

    def fake_run(*a: object, **k: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess([], 0, plistlib.dumps({"Internal": True}), b"")

    monkeypatch.setattr(storage_mod.subprocess, "run", fake_run)
    assert diskutil_internal(Path("/Volumes/Fake")) is True


OLD_SCHEMA = """
CREATE TABLE composers(
  id TEXT PRIMARY KEY, name TEXT, birth_date TEXT, death_date TEXT, birth_year INTEGER,
  death_year INTEGER, period TEXT, nationality TEXT, source_url TEXT, raw_wikitext TEXT,
  list_continue TEXT, list_done INTEGER DEFAULT 0, fetched_at TEXT);
CREATE TABLE works(
  pageid INTEGER PRIMARY KEY, composer_id TEXT, page_title TEXT, title TEXT, opus TEXT,
  composition_year TEXT, instrumentation TEXT, genre TEXT, piece_style TEXT, key TEXT,
  language TEXT, source_url TEXT, revid INTEGER, raw_wikitext TEXT,
  status TEXT DEFAULT 'listed', fetched_at TEXT);
"""


def test_old_schema_db_upgrades_in_place(tmp_path: Path) -> None:
    old = sqlite3.connect(tmp_path / "imslp_state.sqlite3")
    old.executescript(OLD_SCHEMA)
    old.execute(
        "INSERT INTO composers(id, raw_wikitext, fetched_at) VALUES ('X', ?, 't')", (COMPOSER,)
    )
    old.execute(
        "INSERT INTO works(pageid, composer_id, page_title, raw_wikitext, status)"
        " VALUES (1, 'X', 'P1', ?, 'parsed')",
        (WORK,),
    )
    old.commit()
    old.close()
    con = open_db(tmp_path)
    assert con.execute("SELECT COUNT(*) FROM works").fetchone()[0] == 1
    assert con.execute("SELECT parser_version FROM works").fetchone()[0] is None
    assert collector_mod.reparse_stored(con) == 2  # unversioned rows re-parsed once
    assert con.execute("SELECT parser_version FROM works").fetchone()[0] == PARSER_VERSION
    assert con.execute("SELECT birth_year FROM composers").fetchone()[0] == 1300
    assert con.execute("SELECT COUNT(*) FROM files WHERE work_pageid=1").fetchone()[0] == 3
    assert collector_mod.reparse_stored(con) == 0  # up to date: nothing re-parsed
    con.close()
    assert open_db(tmp_path).execute("SELECT COUNT(*) FROM works").fetchone()[0] == 1


def test_section_index() -> None:
    text = "intro\n==A==\nx\n===B===\ny\n==C==\nz"
    idx = SectionIndex(text)
    assert idx.at(0) == ""
    assert idx.at(text.index("x")) == "A"
    assert idx.at(text.index("y")) == "A / B"
    assert idx.at(text.index("z")) == "C"


def test_download_server_errors_in_a_row_stop_the_run(tmp_path: Path) -> None:
    g = guard(tmp_path)
    g.ensure_dirs()
    con = open_db(tmp_path)
    for i in range(4):
        con.execute(
            "INSERT INTO files(work_pageid, file_name, format, size_bytes, remote_url)"
            " VALUES (1, ?, 'pdf', 10, ?)",
            (f"f{i}.pdf", f"https://imslp.org/api.php?f={i}"),
        )
    con.commit()
    client = make_client(tmp_path, _api_only((503, {}, b"")), [])
    client.max_retries = 1
    cfg = CollectorConfig(root=tmp_path, composers=[], try_downloads=True)
    with pytest.raises(CollectorStopped, match="3 consecutive"):
        collector_mod._downloads(client, g, con, cfg)
    statuses = [r[0] for r in con.execute("SELECT status FROM files ORDER BY id")]
    assert statuses == ["failed", "failed", "failed", "metadata"]


# --- issue #52: CLI storage errors, absent pages, quarantine race -------------------------


def test_cli_rejects_root_outside_volumes_without_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for cmd in (["status"], ["verify"], ["collect", "--composer", "X"]):
        assert imslp_cli.main(["--root", str(tmp_path), *cmd]) == imslp_cli.EXIT_STORAGE
        err = capsys.readouterr().err
        assert err.startswith("error: storage root") and "/Volumes/<volume>" in err
        assert "Traceback" not in err
    assert not (tmp_path / "imslp_state.sqlite3").exists()  # nothing written


def test_cli_reports_unconfirmed_external_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(root: Path) -> StorageGuard:  # what StorageGuard does when diskutil fails
        raise ValueError("could not confirm /Volumes/X is external (diskutil)")

    monkeypatch.setattr(imslp_cli, "StorageGuard", refuse)
    rc = imslp_cli.main(["--root", "/Volumes/X/IMSLP", "import-file", "a.pdf", "--file-name", "a"])
    assert rc == imslp_cli.EXIT_STORAGE
    assert "could not confirm /Volumes/X is external" in capsys.readouterr().err


@pytest.mark.parametrize("cmd", [["status"], ["collect", "--composer", "X"]])
def test_cli_reports_unavailable_storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cmd: list[str],
) -> None:
    monkeypatch.setattr(imslp_cli, "StorageGuard", lambda root: guard(tmp_path / "gone"))
    assert imslp_cli.main(["--root", "/Volumes/X/IMSLP", *cmd]) == imslp_cli.EXIT_STORAGE
    err = capsys.readouterr().err
    assert "storage root missing" in err and "Traceback" not in err


def test_cli_status_with_injected_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(imslp_cli, "StorageGuard", lambda root: guard(tmp_path))
    assert imslp_cli.main(["--root", "/Volumes/X/IMSLP", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["works_parsed"] == 0


def test_pages_absent_from_response_are_not_cached(tmp_path: Path) -> None:
    """A requested page id the response leaves out entirely is incomplete, not cacheable."""
    fake = FakeIMSLP()
    absent = [True]

    def drops_page_2(
        req: urllib.request.Request, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(req.full_url).query))
        if "pageids" in q and absent[0]:
            fake.calls.append(req.full_url)
            pages: dict[str, object] = {}
            if "1" in q["pageids"].split("|"):
                pages["1"] = {"pageid": 1, "title": "P1", "revisions": [{"revid": 9, "*": WORK}]}
            return 200, {}, json.dumps({"query": {"pages": pages}}).encode()
        return fake(req, timeout)

    cfg = CollectorConfig(root=tmp_path, composers=["X"], max_works=None)
    client = make_client(tmp_path, fake, [])
    client.transport = drops_page_2
    s = collect(cfg, client=client, guard=guard(tmp_path))
    assert (s["works_parsed"], s["works_missing"], s["works_listed_pending"]) == (1, 0, 1)
    assert sum("pageids" in u for u in fake.calls) == 2  # batch, then page 2 alone
    assert collector_mod._incomplete_pages({"query": {"pages": {}}}, [2]) == {2}
    absent[0] = False
    before = sum("pageids" in u for u in fake.calls)
    client = make_client(tmp_path, fake, [])
    client.transport = drops_page_2
    s = collect(cfg, client=client, guard=guard(tmp_path))
    assert (s["works_parsed"], s["works_missing"], s["works_listed_pending"]) == (2, 0, 0)
    assert sum("pageids" in u for u in fake.calls) == before + 1  # asked again, not from cache


def test_store_lock_blocks_quarantine_of_in_progress_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writer A is still copying into the blob (O_EXCL-copy fallback) while B stores it."""
    g, con, fid, src = _file_row(tmp_path)
    blob = _blob(tmp_path)
    blob.parent.mkdir(parents=True)
    blob.write_bytes(PDF[:10])  # A's partial copy: wrong hash, no row references it yet
    monkeypatch.setattr(collector_mod, "STORE_LOCK_WAIT_S", 0.0)
    with collector_mod._store_lock(tmp_path):  # A holds the lock while it copies
        with pytest.raises(CollectorStopped, match="another process is writing"):
            store_file(g, con, fid, src, "imported")
        assert blob.read_bytes() == PDF[:10]  # B did not touch A's copy
        assert not (tmp_path / "quarantine").exists()
        blob.write_bytes(PDF)  # A finishes
    assert store_file(g, con, fid, src, "imported") == "duplicate"
    assert not (tmp_path / "quarantine").exists()


def test_store_lock_flock_is_exclusive_and_released(tmp_path: Path) -> None:
    slept: list[float] = []
    fd = os.open(tmp_path / collector_mod.STORE_LOCK, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # another holder (separate open file)
        with pytest.raises(CollectorStopped):
            with collector_mod._store_lock(tmp_path, wait_s=1.0, poll_s=0.25, sleep=slept.append):
                pass
        assert slept  # it waited before giving up
    finally:
        os.close(fd)
    with collector_mod._store_lock(tmp_path, wait_s=0.0):
        pass
    with collector_mod._store_lock(tmp_path, wait_s=0.0):  # released on exit
        pass


def test_store_lock_marker_fallback_without_flock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_flock(fd: int, op: int) -> None:
        raise OSError(errno.ENOTSUP, "Operation not supported")  # e.g. some exFAT/FAT setups

    monkeypatch.setattr(collector_mod.fcntl, "flock", no_flock)
    marker = tmp_path / collector_mod.STORE_LOCK_MARKER
    with collector_mod._store_lock(tmp_path, wait_s=0.0):
        assert marker.exists()
        with pytest.raises(CollectorStopped, match="remove that file"):
            with collector_mod._store_lock(tmp_path, wait_s=0.0):
                pass
        assert marker.exists()  # the failed attempt does not release the holder's marker
    assert not marker.exists()
    g, con, fid, src = _file_row(tmp_path)
    marker.write_text("pid 1\n")  # stale marker after a crash: fail closed, never break it
    monkeypatch.setattr(collector_mod, "STORE_LOCK_WAIT_S", 0.0)
    with pytest.raises(CollectorStopped):
        store_file(g, con, fid, src, "imported")
    assert not _blob(tmp_path).exists()
    marker.unlink()
    assert store_file(g, con, fid, src, "imported") == "stored"


def test_quarantine_without_rename_excl_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_rename_excl(monkeypatch)

    class FixedClock:
        @staticmethod
        def now(tz: object) -> object:
            import datetime as dt

            return dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    monkeypatch.setattr(collector_mod, "datetime", FixedClock)
    qdir = tmp_path / "quarantine"
    qdir.mkdir()
    taken = qdir / "b.pdf.20260101T000000.0"
    taken.write_bytes(b"earlier")  # e.g. quarantined by another process this second
    blob = tmp_path / "b.pdf"
    blob.write_bytes(b"bad")
    moved = collector_mod._quarantine(tmp_path, blob)
    assert moved.name == "b.pdf.20260101T000000.1" and moved.read_bytes() == b"bad"
    assert taken.read_bytes() == b"earlier" and not blob.exists()
    with pytest.raises(FileNotFoundError):  # blob already gone: no empty placeholder left
        collector_mod._quarantine(tmp_path, blob)
    assert sorted(p.name for p in qdir.iterdir()) == [taken.name, moved.name]


def test_marker_removed_if_writing_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / collector_mod.STORE_LOCK_MARKER
    real_fdopen = os.fdopen

    class Boom:
        def __init__(self, exc: BaseException) -> None:
            self.exc = exc

        def __call__(self, fd: int, mode: str) -> object:
            f = real_fdopen(fd, mode)
            exc = self.exc

            def write(_: str) -> int:
                raise exc

            f.write = write  # type: ignore[method-assign]
            return f

    for exc in (OSError(errno.ENOSPC, "No space left"), KeyboardInterrupt()):
        monkeypatch.setattr(collector_mod.os, "fdopen", Boom(exc))
        with pytest.raises(type(exc)):
            collector_mod._acquire_marker(marker, 0.0, 0.0, lambda s: None)
        assert not marker.exists()  # never left behind to block later runs
    monkeypatch.setattr(collector_mod.os, "fdopen", real_fdopen)
    collector_mod._acquire_marker(marker, 0.0, 0.0, lambda s: None)
    assert marker.read_text().startswith(f"pid {os.getpid()} at ")


def test_stale_marker_error_shows_its_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collector_mod.fcntl, "flock", _no_flock)
    (tmp_path / collector_mod.STORE_LOCK_MARKER).write_text(
        "pid 4242 at 2026-01-01T00:00:00+00:00\n"
    )
    with pytest.raises(CollectorStopped, match=r"written by pid 4242 at 2026-01-01T00:00:00"):
        with collector_mod._store_lock(tmp_path, wait_s=0.0):
            pass


def _no_flock(fd: int, op: int) -> None:
    raise OSError(errno.ENOTSUP, "Operation not supported")


@pytest.mark.parametrize("flock", [True, False], ids=["flock", "marker"])
def test_stop_request_ends_the_lock_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flock: bool
) -> None:
    if not flock:
        monkeypatch.setattr(collector_mod.fcntl, "flock", _no_flock)
    slept: list[float] = []
    with collector_mod._store_lock(tmp_path, wait_s=0.0):
        monkeypatch.setattr(collector_mod._Stop, "requested", True)
        with pytest.raises(CollectorStopped):  # long wait allowed, but a stop ends it at once
            with collector_mod._store_lock(tmp_path, wait_s=1e9, sleep=slept.append):
                pass
    assert slept == []


@pytest.mark.parametrize("flock", [True, False], ids=["flock", "marker"])
def test_store_lock_released_when_body_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flock: bool
) -> None:
    if not flock:
        monkeypatch.setattr(collector_mod.fcntl, "flock", _no_flock)
    with pytest.raises(RuntimeError, match="boom"):
        with collector_mod._store_lock(tmp_path, wait_s=0.0):
            raise RuntimeError("boom")
    assert not (tmp_path / collector_mod.STORE_LOCK_MARKER).exists()
    with collector_mod._store_lock(tmp_path, wait_s=0.0):  # free again
        pass


def _cli_import_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[StorageGuard, list[str]]:
    g, con, fid, src = _file_row(tmp_path)
    con.close()
    monkeypatch.setattr(imslp_cli, "StorageGuard", lambda root: g)
    return g, ["--root", "/Volumes/X/IMSLP", "import-file", str(src), "--file-name", "x.pdf"]


def test_cli_import_storage_lost_mid_run_is_exit_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    g, argv = _cli_import_setup(tmp_path, monkeypatch)
    checks = [0]
    real_check = g.check

    def check(incoming_bytes: int = 0) -> int:
        checks[0] += 1
        if checks[0] > 1:  # the start-up check passes; the volume is gone at the checkpoint
            raise CollectorStopped("volume not mounted: /Volumes/X")
        return real_check(incoming_bytes)

    monkeypatch.setattr(g, "check", check)
    assert imslp_cli.main(argv) == imslp_cli.EXIT_STORAGE
    err = capsys.readouterr().err
    assert "is not usable: volume not mounted" in err and "rejected" not in err
    assert not _blob(tmp_path).exists()


def test_cli_import_lock_timeout_is_exit_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, argv = _cli_import_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(collector_mod, "STORE_LOCK_WAIT_S", 0.0)
    with collector_mod._store_lock(tmp_path):
        assert imslp_cli.main(argv) == imslp_cli.EXIT_STORAGE
    assert "another process is writing" in capsys.readouterr().err
    assert imslp_cli.main(argv) == 0  # lock free: stored
    assert capsys.readouterr().out.strip() == "stored"


def test_cli_import_installs_stop_signal_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """SIGTERM during import-file is handled: it stops at the next checkpoint, exit 3."""
    import signal

    monkeypatch.setattr(collector_mod._Stop, "requested", False)  # restored after the test
    _, argv = _cli_import_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(collector_mod.fcntl, "flock", _no_flock)
    real_store = imslp_cli.store_file
    handlers: list[object] = []

    def store_then_signal(*a: object, **k: object) -> str:
        handlers.append(signal.getsignal(signal.SIGTERM))
        os.kill(os.getpid(), signal.SIGTERM)  # handled: sets the stop flag, no exit
        return real_store(*a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(imslp_cli, "store_file", store_then_signal)
    before = signal.getsignal(signal.SIGTERM)
    assert imslp_cli.main(argv) == imslp_cli.EXIT_STORAGE
    assert "stop requested" in capsys.readouterr().err
    assert handlers and handlers[0] is not before  # _signals() was active
    assert signal.getsignal(signal.SIGTERM) is before  # restored afterwards
    assert not (tmp_path / collector_mod.STORE_LOCK_MARKER).exists()
    assert not _blob(tmp_path).exists()


# --- issue #112: remaining traceback paths, verify vs. writers, lock hold, stale markers ----


def _read_only(path: Path) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    path.chmod(0o500)


@pytest.mark.parametrize("cmd", [["status"], ["verify"], ["collect", "--composer", "X"]])
def test_cli_read_only_root_is_one_line_exit_3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cmd: list[str],
) -> None:
    root = tmp_path / "ro"
    root.mkdir()
    monkeypatch.setattr(imslp_cli, "StorageGuard", lambda r: guard(root))
    _read_only(root)
    try:
        assert imslp_cli.main(["--root", "/Volumes/X/IMSLP", *cmd]) == imslp_cli.EXIT_STORAGE
    finally:
        root.chmod(0o700)
    err = capsys.readouterr().err
    assert err.startswith("error: storage root /Volumes/X/IMSLP is not usable:")
    assert err.count("\n") == 1 and "Traceback" not in err


@pytest.mark.parametrize("step", ["ensure_dirs", "setup_logging", "open_db"])
def test_cli_collect_setup_errors_are_exit_3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    step: str,
) -> None:
    g = guard(tmp_path)
    monkeypatch.setattr(imslp_cli, "StorageGuard", lambda r: g)
    monkeypatch.setattr(collector_mod.log, "handlers", [])  # so setup_logging runs

    def fail(*a: object, **k: object) -> None:
        if step == "open_db":
            raise sqlite3.OperationalError("unable to open database file")
        raise PermissionError(errno.EACCES, "Permission denied", str(tmp_path / "logs"))

    if step == "ensure_dirs":
        monkeypatch.setattr(g, "ensure_dirs", fail)
    else:
        monkeypatch.setattr(collector_mod, step, fail)
    rc = imslp_cli.main(["--root", "/Volumes/X/IMSLP", "collect", "--composer", "X"])
    assert rc == imslp_cli.EXIT_STORAGE
    err = capsys.readouterr().err
    assert ("unable to open database" in err) == (step == "open_db")
    assert err.count("\n") == 1 and "Traceback" not in err


@pytest.mark.parametrize("cmd", [["status"], ["verify"]])
def test_cli_status_verify_db_errors_are_exit_3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cmd: list[str],
) -> None:
    monkeypatch.setattr(imslp_cli, "StorageGuard", lambda r: guard(tmp_path))

    def locked(root: Path) -> sqlite3.Connection:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(imslp_cli, "open_db", locked)
    assert imslp_cli.main(["--root", "/Volumes/X/IMSLP", *cmd]) == imslp_cli.EXIT_STORAGE
    assert "is not usable: database is locked" in capsys.readouterr().err


def test_cli_import_storage_write_error_is_exit_3_bad_input_is_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, argv = _cli_import_setup(tmp_path, monkeypatch)
    missing = [*argv[:3], str(tmp_path / "no-such.pdf"), *argv[4:]]
    assert imslp_cli.main(missing) == 1  # the given file: rejected input
    assert capsys.readouterr().err.startswith("rejected: ")

    def no_space(*a: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(collector_mod, "_stage", no_space)
    assert imslp_cli.main(argv) == imslp_cli.EXIT_STORAGE  # the store: not the file's fault
    err = capsys.readouterr().err
    assert "cannot write to the store" in err and "rejected" not in err


def test_verify_waits_for_a_writer_and_never_sees_its_blob_half_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g, con, fid, src = _file_row(tmp_path)
    seen: list[object] = []
    real_store_blob = collector_mod._store_blob

    def store_blob(root: Path, *a: object) -> str:
        out = real_store_blob(root, *a)  # type: ignore[arg-type]
        # the blob exists but its row is not committed yet: verify must not run now
        try:
            seen.append(collector_mod.verify_store(open_db(tmp_path), tmp_path, wait_s=0.0))
        except CollectorStopped as exc:
            seen.append(exc)
        return out

    monkeypatch.setattr(collector_mod, "_store_blob", store_blob)
    assert store_file(g, con, fid, src, "imported") == "stored"
    assert len(seen) == 1 and isinstance(seen[0], CollectorStopped)
    assert "writing to or verifying" in str(seen[0])
    (tmp_path / "incoming" / "in-progress.pdf.part-999").write_bytes(b"x")  # staging: ignored
    assert collector_mod.verify_store(open_db(tmp_path), tmp_path, wait_s=0.0) == []


def test_verify_lock_is_shared_between_readers_and_excludes_writers(tmp_path: Path) -> None:
    with collector_mod._store_lock(tmp_path, shared=True, wait_s=0.0):
        with collector_mod._store_lock(tmp_path, shared=True, wait_s=0.0):
            pass  # two verify runs may overlap
        with pytest.raises(CollectorStopped):
            with collector_mod._store_lock(tmp_path, wait_s=0.0):
                pass  # a writer waits for verify
    with collector_mod._store_lock(tmp_path, wait_s=0.0):
        with pytest.raises(CollectorStopped):
            with collector_mod._store_lock(tmp_path, shared=True, wait_s=0.0):
                pass  # verify waits for a writer


def test_cli_verify_lock_busy_is_exit_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(imslp_cli, "StorageGuard", lambda r: guard(tmp_path))
    argv = ["--root", "/Volumes/X/IMSLP", "--lock-wait", "0", "verify"]
    with collector_mod._store_lock(tmp_path):
        assert imslp_cli.main(argv) == imslp_cli.EXIT_STORAGE
    assert "writing to or verifying the store" in capsys.readouterr().err
    assert imslp_cli.main(argv) == 0


def test_store_lock_is_not_held_while_copying_and_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g, con, fid, src = _file_row(tmp_path)
    real_stage = collector_mod._stage
    free_during_stage: list[bool] = []

    def stage(*a: object) -> None:
        try:
            with collector_mod._store_lock(tmp_path, wait_s=0.0):
                free_during_stage.append(True)
        except CollectorStopped:
            free_during_stage.append(False)
        real_stage(*a)  # type: ignore[arg-type]

    monkeypatch.setattr(collector_mod, "_stage", stage)
    assert store_file(g, con, fid, src, "imported") == "stored"
    assert free_during_stage == [True]
    assert not list((tmp_path / "incoming").iterdir())  # staging copy was moved, none left


def test_staged_copy_that_changed_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g, con, fid, src = _file_row(tmp_path)
    real_fsync = collector_mod._fsync_fd

    def fsync_then_corrupt(fd: int) -> None:
        real_fsync(fd)
        for p in (tmp_path / "incoming").glob("*.part-*"):
            p.write_bytes(PDF[:-1])  # e.g. the source changed while it was being copied

    monkeypatch.setattr(collector_mod, "_fsync_fd", fsync_then_corrupt)
    with pytest.raises(CorruptFile, match="staged copy"):
        store_file(g, con, fid, src, "imported")
    assert not _blob(tmp_path).exists() and not list((tmp_path / "incoming").iterdir())


def test_no_exclusive_rename_or_links_still_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """exFAT-like volume: a plain rename is used, but only after the lock-held absence check."""
    dest, tmp = tmp_path / "blob", tmp_path / "tmp"
    dest.write_bytes(b"existing")
    tmp.write_bytes(b"new")
    _no_rename_excl(monkeypatch)
    monkeypatch.setattr(os, "link", lambda a, b: (_ for _ in ()).throw(OSError(errno.EPERM, "")))
    assert collector_mod._publish(tmp, dest) is None
    assert dest.read_bytes() == b"existing" and tmp.read_bytes() == b"new"
    dest.unlink()
    assert collector_mod._publish(tmp, dest) == "moved"
    assert dest.read_bytes() == b"new" and not tmp.exists()


def test_cli_lock_wait_option_reaches_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, argv = _cli_import_setup(tmp_path, monkeypatch)
    waits: list[object] = []
    real_lock = collector_mod._store_lock

    def lock(root: Path, **kw: object) -> object:
        waits.append(kw.get("wait_s"))
        return real_lock(root, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(collector_mod, "_store_lock", lock)
    assert imslp_cli.main([*argv[:2], "--lock-wait", "1800", *argv[2:]]) == 0
    assert waits == [1800.0]
    for bad in ("-1", "nan", "inf", "soon"):
        with pytest.raises(SystemExit):
            imslp_cli.main([*argv[:2], "--lock-wait", bad, *argv[2:]])
    assert "--lock-wait" in capsys.readouterr().err


def _dead_pid() -> int:
    out = subprocess.run(
        [sys.executable, "-c", "import os; print(os.getpid())"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return int(out)


def test_marker_records_host_and_stale_marker_on_this_host_fails_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    monkeypatch.setattr(collector_mod.fcntl, "flock", _no_flock)
    marker = tmp_path / collector_mod.STORE_LOCK_MARKER
    with collector_mod._store_lock(tmp_path, wait_s=0.0):
        assert marker.read_text().strip().endswith(f" host {socket.gethostname()}")
    pid = _dead_pid()
    marker.write_text(f"pid {pid} at 2026-01-01T00:00:00+00:00 host {socket.gethostname()}\n")
    slept: list[float] = []
    with pytest.raises(CollectorStopped, match=rf"process {pid} is not running on this host"):
        with collector_mod._store_lock(tmp_path, wait_s=1e9, sleep=slept.append):
            pass
    assert slept == []  # no point waiting for a process that is gone
    assert marker.exists()  # reported, never removed automatically


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("this", "is still running on this host"),
        ("other-host.example", "written on another host"),
        (None, "no host recorded"),
    ],
)
def test_marker_owner_liveness_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str | None, expected: str
) -> None:
    import socket

    monkeypatch.setattr(collector_mod.fcntl, "flock", _no_flock)
    host_part = ""
    if host is not None:
        host_part = f" host {socket.gethostname() if host == 'this' else host}"
    (tmp_path / collector_mod.STORE_LOCK_MARKER).write_text(
        f"pid {os.getpid()} at 2026-01-01T00:00:00+00:00{host_part}\n"
    )
    slept: list[float] = []
    with pytest.raises(CollectorStopped, match=expected):
        with collector_mod._store_lock(tmp_path, wait_s=1.0, poll_s=0.5, sleep=slept.append):
            pass
    assert slept  # not known to be stale: it waits for the configured time


def test_download_temp_write_error_stops_and_keeps_row_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g, con, fid, _ = _file_row(tmp_path)
    con.execute("UPDATE files SET remote_url='https://imslp.org/x.pdf' WHERE id=?", (fid,))
    con.commit()
    client = make_client(tmp_path, FakeIMSLP(), [])
    monkeypatch.setattr(client, "allowed", lambda url: True)  # no robots.txt, no network
    monkeypatch.setattr(client, "get", lambda url: PDF)  # stubbed body
    real_write = Path.write_bytes

    def write_bytes(self: Path, data: bytes) -> int:
        if self.name.startswith("dl-"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    cfg = CollectorConfig(root=tmp_path, composers=[], try_downloads=True)
    with pytest.raises(CollectorStopped, match="cannot write to the store"):
        collector_mod._downloads(client, g, con, cfg)
    row = con.execute("SELECT status, error FROM files WHERE id=?", (fid,)).fetchone()
    assert (row["status"], row["error"]) == ("metadata", None)  # tried again next run
    assert not list((tmp_path / "incoming").iterdir())


def _download_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: bytes, **row: object
) -> tuple[StorageGuard, sqlite3.Connection, int, PoliteClient, CollectorConfig]:
    g, con, fid, _ = _file_row(tmp_path)
    con.execute("UPDATE files SET remote_url='https://imslp.org/x.pdf' WHERE id=?", (fid,))
    for col, value in row.items():
        con.execute(f"UPDATE files SET {col}=? WHERE id=?", (value, fid))
    con.commit()
    client = make_client(tmp_path, FakeIMSLP(), [])
    monkeypatch.setattr(client, "allowed", lambda url: True)  # no robots.txt, no network
    monkeypatch.setattr(client, "get", lambda url: body)  # stubbed body
    return g, con, fid, client, CollectorConfig(root=tmp_path, composers=[], try_downloads=True)


@pytest.mark.parametrize("where", ["hash", "stage"])
def test_download_read_back_error_stops_and_keeps_row_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    g, con, fid, client, cfg = _download_setup(tmp_path, monkeypatch, PDF)
    eio = OSError(errno.EIO, "Input/output error", str(tmp_path / "incoming" / "dl-1.pdf"))
    if where == "hash":  # store_file's first read of the downloaded file
        real_hashes = collector_mod.hashes

        def hashes(p: Path) -> tuple[str, str]:
            if p.name.startswith("dl-"):
                raise eio
            return real_hashes(p)

        monkeypatch.setattr(collector_mod, "hashes", hashes)
    else:  # the copy into the staging file

        def stage(src: Path, staged: Path, sha: str) -> None:
            raise collector_mod.SourceUnreadable(src, eio)

        monkeypatch.setattr(collector_mod, "_stage", stage)
    with pytest.raises(CollectorStopped, match="cannot read back from the store"):
        collector_mod._downloads(client, g, con, cfg)
    row = con.execute("SELECT status, error FROM files WHERE id=?", (fid,)).fetchone()
    assert (row["status"], row["error"]) == ("metadata", None)  # tried again next run


def test_failed_download_error_column_has_no_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g, con, fid, client, cfg = _download_setup(
        tmp_path,
        monkeypatch,
        b"RIFF\x00\x00garbage-not-a-wave",
        format="wav",
        size_bytes=None,
        sha1_remote=None,
    )
    collector_mod._downloads(client, g, con, cfg)  # a corrupt body: this row fails, run goes on
    row = con.execute("SELECT status, error FROM files WHERE id=?", (fid,)).fetchone()
    assert row["status"] == "failed" and row["error"].startswith("audio unreadable")
    assert str(tmp_path) not in row["error"] and os.path.realpath(tmp_path) not in row["error"]


def test_row_error_strips_the_storage_root(tmp_path: Path) -> None:
    exc = OSError(errno.EIO, "I/O error", str(tmp_path / "incoming" / "dl-1.pdf"))
    text = collector_mod._row_error(exc, tmp_path)
    assert "incoming/dl-1.pdf" in text and str(tmp_path) not in text


def test_source_read_error_while_staging_is_rejected_not_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, argv = _cli_import_setup(tmp_path, monkeypatch)
    real_check = collector_mod.check_file

    def check_then_vanish(p: Path, fmt: str) -> None:
        real_check(p, fmt)
        p.unlink()  # the source disappears after it was hashed and checked

    monkeypatch.setattr(collector_mod, "check_file", check_then_vanish)
    assert imslp_cli.main(argv) == 1
    err = capsys.readouterr().err
    assert err.startswith("rejected: cannot read") and "not usable" not in err
    assert not list((tmp_path / "incoming").iterdir())


def test_staging_names_are_unique_per_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    g, con, fid, src = _file_row(tmp_path)
    names: list[str] = []
    real_stage = collector_mod._stage

    def stage(s: Path, staged: Path, sha: str) -> None:
        names.append(staged.name)
        real_stage(s, staged, sha)

    monkeypatch.setattr(collector_mod, "_stage", stage)
    store_file(g, con, fid, src, "imported")
    store_file(g, con, fid, src, "imported")
    assert len(set(names)) == 2
    pattern = rf"[0-9a-f]{{64}}\.pdf\.part-{os.getpid()}-[0-9a-f]{{16}}"
    assert all(__import__("re").fullmatch(pattern, n) for n in names)


def test_pid_alive_never_signals_a_process_group() -> None:
    assert collector_mod._pid_alive(0) is None
    assert collector_mod._pid_alive(-1) is None
    assert collector_mod._pid_alive(os.getpid()) is True
