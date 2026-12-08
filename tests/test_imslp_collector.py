"""Offline tests for the IMSLP metadata collector (no network)."""

from __future__ import annotations

import json
import random
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from musicascript.datasets.imslp.collector import CollectorConfig, collect, store_file
from musicascript.datasets.imslp.http import (
    FetchError,
    PoliteClient,
    RobotsDisallowed,
    backoff_delay,
    parse_retry_after,
)
from musicascript.datasets.imslp.storage import (
    CollectorStopped,
    StorageGuard,
    open_db,
    volume_mount,
)
from musicascript.datasets.imslp.verify import CorruptFile, check_file, hashes
from musicascript.datasets.imslp.wikitext import parse_composer, parse_work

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
    cfg = CollectorConfig(root=tmp_path, composers=["Machaut, Guillaume de"], max_works=None)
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
