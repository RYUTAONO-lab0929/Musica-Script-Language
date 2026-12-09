"""Corpus index (#155): incremental, resumable indexing of synthetic corpora.

Every fixture is written here into tmp_path; nothing depends on the external SSD. The one
real-SSD smoke test is marked local_only and only runs when MUSICASCRIPT_CORPORA_ROOT is set.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from musicascript.cli import main
from musicascript.corpus import (
    compute_features,
    connect,
    default_db_path,
    get_piece,
    index_corpora,
    load_manifest,
    query,
    stats,
)
from musicascript.corpus.formats import FormatError, key_from_fifths, parse_score
from musicascript.corpus.manifest import ManifestError, safe_relpath
from musicascript.corpus.normalize import fold, normalize_key, normalize_meter

# --------------------------------------------------------------------------- fixtures

MUSICXML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 3.1 Partwise//EN" "x.dtd">
<score-partwise version="3.1">
  <work><work-title>Test Sonata</work-title></work>
  <movement-title>Allegro</movement-title>
  <identification><creator type="composer">Test Composer</creator></identification>
  <part-list>
    <score-part id="P1"><part-name>Violin</part-name></score-part>
    <score-part id="P2"><part-name>Cello</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>1</divisions><key><fifths>-1</fifths><mode>major</mode></key>
        <time><beats>3</beats><beat-type>4</beat-type></time></attributes>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>1</duration><voice>1</voice></note>
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>1</duration><voice>1</voice></note>
      <note><pitch><step>F</step><octave>5</octave></pitch><duration>1</duration><voice>1</voice></note>
    </measure>
    <measure number="2">
      <note><pitch><step>E</step><octave>5</octave></pitch><duration>3</duration><voice>1</voice></note>
    </measure>
  </part>
  <part id="P2">
    <measure number="1">
      <attributes><divisions>1</divisions></attributes>
      <note><rest/><duration>3</duration></note>
    </measure>
    <measure number="2">
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>3</duration></note>
    </measure>
  </part>
</score-partwise>
"""

MSCX = """<?xml version="1.0" encoding="UTF-8"?>
<museScore version="3.02">
  <Score>
    <metaTag name="composer">Ümlaut Composer</metaTag>
    <metaTag name="workTitle">Lied</metaTag>
    <Part><Staff id="1"/><trackName>Voice</trackName></Part>
    <Staff id="1">
      <Measure>
        <voice>
          <KeySig><accidental>2</accidental></KeySig>
          <TimeSig><sigN>6</sigN><sigD>8</sigD></TimeSig>
          <Chord><durationType>quarter</durationType><Note><pitch>62</pitch><tpc>16</tpc></Note></Chord>
          <Chord><durationType>quarter</durationType><Note><pitch>66</pitch><tpc>20</tpc></Note></Chord>
        </voice>
      </Measure>
      <Measure>
        <voice>
          <Chord><durationType>quarter</durationType><Note><pitch>64</pitch><tpc>18</tpc></Note></Chord>
        </voice>
      </Measure>
    </Staff>
  </Score>
</museScore>
"""

KERN = """!!!COM: Kern, Test
!!!OTL: Chorale &amp; Test
!!!AGN: chorale
**kern\t**kern\t**harm
*Ibass\t*Isoprn\t*
*I"Bass\t*I"Soprano\t*
*k[f#]\t*k[f#]\t*
*G:\t*G:\t*G:
*M3/4\t*M3/4\t*M3/4
=1\t=1\t=1
4G\t4g\t4I
4D\t4a\t4V
*\t*^\t*
4G\t4b\t4d\t4I
=2\t=2\t=2\t=2
*\t*v\t*v\t*
2.GG\t2.g\t2.I
==\t==\t==
*-\t*-\t*-
"""

ABC = """% a tune book
X:1
T:First Reel
C:Trad.
R:reel
M:C|
L:1/8
K:D
ABcd efga|
X:2
T:Second Jig
R:jig
M:6/8
K:Ador
ABc def|
"""

RNTXT = """Composer: Analysis Composer
Title: Lied Analysis
Analyst: test

Time Signature: 6/8

m1 D: I b2 V
m2 I
"""

DCML_META = (
    "piece\tTimeSig\tKeySig\tlast_mn\tlength_qb\tn_onsets\tlabel_count\tannotated_key\t"
    "composer\tworkTitle\tmovementTitle\trel_path\tstaff_1_instrument\tstaff_2_instrument\n"
    "p01\t1: 2/4\t1: -3\t2\t4.0\t5\t3\tc\tDCML Composer\tSuite\tGigue\tMS3/p01.mscx\tPiano\tPiano\n"
)
DCML_HARM = (
    "mc\tmn\tquarterbeats\tchord\tcadence\tlocalkey\n"
    "1\t1\t0\ti\t\ti\n1\t1\t1\tV7\t\ti\n2\t2\t2\ti\tPAC\ti\n"
)
DCML_NOTES = (
    "mc\tquarterbeats\tstaff\tvoice\ttied\tmidi\n"
    "1\t0\t1\t1\t\t60\n1\t0\t1\t1\t\t67\n1\t1\t1\t1\t1\t62\n2\t2\t1\t1\t-1\t62\n2\t3\t1\t1\t\t59\n"
)


def _mxl(xml: str) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="score.xml"/></rootfiles></container>',
        )
        zf.writestr("score.xml", xml)
    return buf.getvalue()


def _entry(name: str, **kw: object) -> dict[str, object]:
    e: dict[str, object] = {
        "name": name,
        "local_path": name + "/",
        "licence_name": "CC BY-NC-SA 4.0",
        "licence_url": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
        "non_commercial": True,
        "share_alike": True,
        "composers": [],
        "status": "done",
    }
    e.update(kw)
    return e


def write_manifest(root: Path, entries: list[dict[str, object]]) -> None:
    (root / "MANIFEST.json").write_text(json.dumps({"sources": entries}), encoding="utf-8")


@pytest.fixture
def corpora(tmp_path: Path) -> Path:
    root = tmp_path / "corpora"
    scores = root / "fake/scores"
    (scores / "sonata").mkdir(parents=True)
    (scores / "sonata/s1.musicxml").write_text(MUSICXML, encoding="utf-8")
    (scores / "sonata/s1.mxl").write_bytes(_mxl(MUSICXML))
    (scores / "lied").mkdir()
    (scores / "lied/l1.mscx").write_text(MSCX, encoding="utf-8")
    with zipfile.ZipFile(scores / "lied/l1.mscz", "w") as zf:
        zf.writestr("l1.mscx", MSCX)
    (scores / "lied/analysis_automatic.rntxt").write_text(RNTXT, encoding="utf-8")
    (scores / "chorale.krn").write_text(KERN, encoding="utf-8")
    (scores / "tunes.abc").write_text(ABC, encoding="utf-8")
    (scores / "broken.musicxml").write_text("<score-partwise><part>", encoding="utf-8")
    (scores / "notes.xml").write_text("<html><body/></html>", encoding="utf-8")
    (scores / "README.md").write_text("ignored", encoding="utf-8")
    (scores / ".git").mkdir()
    (scores / ".git/hidden.krn").write_text(KERN, encoding="utf-8")
    dcml = root / "dcml/suite"
    for sub in ("MS3", "harmonies", "notes"):
        (dcml / sub).mkdir(parents=True)
    (dcml / "metadata.tsv").write_text(DCML_META, encoding="utf-8")
    (dcml / "MS3/p01.mscx").write_text(MSCX, encoding="utf-8")
    (dcml / "harmonies/p01.harmonies.tsv").write_text(DCML_HARM, encoding="utf-8")
    (dcml / "notes/p01.notes.tsv").write_text(DCML_NOTES, encoding="utf-8")
    write_manifest(
        root,
        [
            _entry("fake/scores", composers=["Trad."]),
            _entry(
                "dcml/suite",
                licence_name="CC0 1.0",
                non_commercial=False,
                share_alike=False,
                composers=["DCML Composer"],
            ),
        ],
    )
    return root


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if "_index" in p.relative_to(root).parts or not p.is_file():
            continue
        h.update(p.relative_to(root).as_posix().encode())
        h.update(p.read_bytes())
        h.update(str(p.stat().st_mtime_ns).encode())
    return h.hexdigest()


def _db(root: Path) -> sqlite3.Connection:
    return connect(default_db_path(root), create=False)


# --------------------------------------------------------------------------- normalisation


def test_normalize_key_conventions() -> None:
    assert normalize_key("F") == "F major"
    assert normalize_key("f") == "F minor"
    assert normalize_key("b-:") == "Bb minor"
    assert normalize_key("Eb:") == "Eb major"
    assert normalize_key("F# minor") == "F# minor"
    assert normalize_key("Gm") == "G minor"
    assert normalize_key("Ador") == "A dorian"
    assert normalize_key("a:dor") == "A dorian"
    assert normalize_key("none") is None
    assert normalize_key("") is None
    assert key_from_fifths(-1, "major") == "F major"
    assert key_from_fifths(3, "minor") == "F# minor"
    assert key_from_fifths(0, None) is None


def test_normalize_meter_and_fold() -> None:
    assert normalize_meter("*M3/4") == "3/4"
    assert normalize_meter("C") == "4/4"
    assert normalize_meter("C|") == "2/2"
    assert normalize_meter("3+2/8") == "3+2/8"
    assert normalize_meter("free") is None
    assert fold("Dvořák, Antonín") == "dvorak antonin"


def test_manifest_paths_are_validated(tmp_path: Path) -> None:
    assert safe_relpath("dcml/ABC/") == "dcml/ABC"
    for bad in ("/abs/path", "../up", "a/../b", "_index", "a\\b"):
        with pytest.raises(ManifestError):
            safe_relpath(bad)
    write_manifest(tmp_path, [_entry("x", non_commercial="some items (see licence)")])
    (spec,) = load_manifest(tmp_path)
    assert spec.non_commercial is None and "some items" in spec.licence_note
    with pytest.raises(ManifestError):
        load_manifest(tmp_path / "missing")


# --------------------------------------------------------------------------- parsers


def test_format_parsers(corpora: Path) -> None:
    d = corpora / "fake/scores"
    (xml,) = parse_score(d / "sonata/s1.musicxml", "musicxml")
    assert xml.title == "Test Sonata: Allegro" and xml.composer == "Test Composer"
    assert (xml.key, xml.key_signature, xml.meters) == ("F major", -1, ["3/4"])
    assert (xml.n_parts, xml.n_measures, xml.length_qb, xml.n_notes) == (2, 2, 6.0, 5)
    (mxl,) = parse_score(d / "sonata/s1.mxl", "mxl")
    assert mxl.title == xml.title
    (ms,) = parse_score(d / "lied/l1.mscx", "mscx")
    assert (ms.composer, ms.key, ms.key_signature, ms.meters) == (
        "Ümlaut Composer",
        None,
        2,
        ["6/8"],
    )
    assert (ms.n_measures, ms.length_qb, ms.n_notes) == (2, 6.0, 3)
    (mz,) = parse_score(d / "lied/l1.mscz", "mscz")
    assert mz.title == "Lied"
    (kern,) = parse_score(d / "chorale.krn", "kern")
    assert kern.title == "Chorale & Test" and kern.form == "chorale"
    assert (kern.key, kern.key_signature, kern.meters, kern.n_parts) == ("G major", 1, ["3/4"], 2)
    assert kern.instruments == ["Bass", "Soprano"] and kern.has_harmony and kern.n_notes == 9
    tunes = parse_score(d / "tunes.abc", "abc")
    assert [(t.fragment, t.title, t.form, t.key, t.meters) for t in tunes] == [
        ("1", "First Reel", "reel", "D major", ["2/2"]),
        ("2", "Second Jig", "jig", "A dorian", ["6/8"]),
    ]


# --------------------------------------------------------------------------- indexing


def test_index_and_query(corpora: Path) -> None:
    before = _tree_digest(corpora)
    rep = index_corpora(corpora)
    assert _tree_digest(corpora) == before  # corpus files untouched
    assert default_db_path(corpora).is_file()
    by_name = {d.name: d for d in rep.datasets}
    assert by_name["fake/scores"].complete and by_name["dcml/suite"].complete
    assert by_name["fake/scores"].pieces_error == 1  # broken.musicxml
    assert by_name["fake/scores"].pieces_skipped == 1  # notes.xml is not a score
    con = _db(corpora)
    try:
        keys = [r["piece_key"] for r in query(con, limit=100)]
        assert keys == [
            "dcml/suite:MS3/p01.mscx",
            "fake/scores:chorale.krn",
            "fake/scores:lied/l1.mscx",
            "fake/scores:sonata/s1.musicxml",
            "fake/scores:tunes.abc#1",
            "fake/scores:tunes.abc#2",
        ]
        lied = get_piece(con, "fake/scores:lied/l1.mscx")
        assert lied is not None
        assert lied["formats"] == ["mscx", "mscz"]
        assert lied["key"] == "D major" and lied["key_source"] == "rntxt-companion"
        assert lied["has_harmony"]
        sonata = query(con, composer="test composer")[0]
        assert sonata["formats"] == ["musicxml", "mxl"]
        assert sonata["licence"] == {
            "name": "CC BY-NC-SA 4.0",
            "url": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
            "non_commercial": True,
            "share_alike": True,
            "note": "",
        }
        assert [r["piece_key"] for r in query(con, composer="umlaut")] == [
            "fake/scores:lied/l1.mscx"
        ]
        assert [r["path"] for r in query(con, form="jig")] == ["tunes.abc#2"]
        assert [r["path"] for r in query(con, meter="3/4")] == ["chorale.krn", "sonata/s1.musicxml"]
        assert [r["path"] for r in query(con, key="c")] == ["MS3/p01.mscx"]
        assert [r["path"] for r in query(con, fmt="kern")] == ["chorale.krn"]
        assert [r["path"] for r in query(con, dataset="dcml")] == ["MS3/p01.mscx"]
        tune1 = get_piece(con, "fake/scores:tunes.abc#1")
        assert tune1 is not None and tune1["composer"] == "Trad."
        dc = get_piece(con, "dcml/suite:MS3/p01.mscx")
        assert dc is not None
        assert (dc["title"], dc["key"], dc["meters"], dc["n_parts"]) == (
            "Suite: Gigue",
            "C minor",
            ["2/4"],
            2,
        )
        assert dc["licence"]["non_commercial"] is False
        broken = con.execute(
            "SELECT status, error FROM pieces WHERE relpath='broken.musicxml'"
        ).fetchone()
        assert broken["status"] == "error" and "Traceback" not in broken["error"]
        assert str(corpora) not in broken["error"]
        st = stats(con)
        assert st["totals"] == {"ok": 6, "error": 1, "skipped": 1}
        assert st["datasets"]["dcml/suite"]["pieces"] == {"ok": 1}
    finally:
        con.close()


def test_no_absolute_paths_in_db(corpora: Path) -> None:
    index_corpora(corpora)
    compute_features(corpora)
    dump = "\n".join(sqlite3.connect(default_db_path(corpora)).iterdump())
    assert str(corpora) not in dump
    assert str(corpora.resolve()) not in dump


def test_incremental_rerun_and_changes(corpora: Path) -> None:
    index_corpora(corpora)
    again = index_corpora(corpora)
    assert again.parsed == 0
    assert sum(d.unchanged for d in again.datasets) == 7  # 7 candidates, 8 pieces
    # touch without content change: re-hashed, same fingerprint, not re-parsed
    krn = corpora / "fake/scores/chorale.krn"
    os.utime(krn, ns=(krn.stat().st_atime_ns, krn.stat().st_mtime_ns + 10_000_000_000))
    assert index_corpora(corpora).parsed == 0
    # content change -> exactly that piece is re-parsed
    krn.write_text(KERN.replace("!!!AGN: chorale", "!!!AGN: hymn"), encoding="utf-8")
    rep = index_corpora(corpora)
    assert rep.parsed == 1
    con = _db(corpora)
    assert [r["path"] for r in query(con, form="hymn")] == ["chorale.krn"]
    con.close()
    # deleted file -> its piece is removed
    (corpora / "fake/scores/tunes.abc").unlink()
    rep = index_corpora(corpora)
    assert {d.name: d.removed for d in rep.datasets}["fake/scores"] == 1
    con = _db(corpora)
    assert query(con, form="reel") == []
    assert con.execute("SELECT COUNT(*) FROM files WHERE relpath='tunes.abc'").fetchone()[0] == 0
    con.close()


def test_new_dataset_in_manifest_is_picked_up(corpora: Path) -> None:
    index_corpora(corpora)
    extra = corpora / "humdrum/new"
    extra.mkdir(parents=True)
    (extra / "x.krn").write_text(KERN, encoding="utf-8")
    entries = json.loads((corpora / "MANIFEST.json").read_text())["sources"]
    write_manifest(corpora, [*entries, _entry("humdrum/new", composers=["Kern, Test"])])
    rep = index_corpora(corpora)
    assert rep.parsed == 1
    assert [d.name for d in rep.datasets if d.parsed] == ["humdrum/new"]
    con = _db(corpora)
    assert [r["piece_key"] for r in query(con, dataset="humdrum")] == ["humdrum/new:x.krn"]
    con.close()


def test_limit_makes_runs_resumable(corpora: Path) -> None:
    first = index_corpora(corpora, limit=3)
    assert first.parsed == 3 and first.limit_reached
    second = index_corpora(corpora, limit=3)
    assert second.parsed == 3 and second.limit_reached
    third = index_corpora(corpora, limit=3)
    assert third.parsed == 1 and not third.limit_reached  # 7 candidates in total
    assert index_corpora(corpora).parsed == 0
    con = _db(corpora)
    assert stats(con)["totals"] == {"ok": 6, "error": 1, "skipped": 1}
    runs = [r["status"] for r in con.execute("SELECT status FROM runs ORDER BY id")]
    assert runs == ["limit", "limit", "done", "done"]
    con.close()


def test_source_filter(corpora: Path) -> None:
    rep = index_corpora(corpora, sources=["dcml"])
    assert [d.name for d in rep.datasets] == ["dcml/suite"]
    con = _db(corpora)
    assert [r["dataset"] for r in query(con)] == ["dcml/suite"]
    con.close()


def test_missing_dataset_dir_is_reported(corpora: Path) -> None:
    entries = json.loads((corpora / "MANIFEST.json").read_text())["sources"]
    write_manifest(corpora, [*entries, _entry("gone/away")])
    rep = index_corpora(corpora)
    assert {d.name: d.missing for d in rep.datasets}["gone/away"] is True


def test_interrupt_keeps_work(corpora: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import musicascript.corpus.indexer as ix

    calls = {"n": 0}
    real = ix._parse_candidate

    def flaky(*args: object, **kw: object) -> object:
        calls["n"] += 1
        if calls["n"] == 3:
            raise KeyboardInterrupt
        return real(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(ix, "_parse_candidate", flaky)
    rep = index_corpora(corpora)
    assert rep.interrupted
    con = _db(corpora)
    # dcml/suite was committed when its dataset finished; the uncommitted tail was rolled back
    assert con.execute("SELECT COUNT(DISTINCT relpath) FROM pieces").fetchone()[0] == 1
    assert con.execute("SELECT status FROM runs").fetchone()[0] == "interrupted"
    con.close()
    monkeypatch.setattr(ix, "_parse_candidate", real)
    assert index_corpora(corpora).parsed == 6  # resumes with the 6 candidates left


# --------------------------------------------------------------------------- features


def test_features_pass(corpora: Path) -> None:
    index_corpora(corpora)
    rep = compute_features(corpora, limit=2)
    assert rep.computed == 2 and rep.remaining == 4
    rep = compute_features(corpora)
    assert rep.computed == 4 and rep.remaining == 0
    assert compute_features(corpora).computed == 0
    con = _db(corpora)
    dc = get_piece(con, "dcml/suite:MS3/p01.mscx")
    assert dc is not None and dc["features"] is not None
    # notes TSV: top note per onset, tie end skipped -> 67, 62, 59
    assert dc["features"]["intervals"]["semitones"] == {"-5": 1, "-3": 1}
    assert dc["features"]["intervals"]["from"] == "dcml-notes"
    harm = dc["features"]["harmony"]
    assert harm["bigrams"] == {"i->V7": 1, "V7->i": 1} and harm["cadences"] == {"PAC": 1}
    sonata = get_piece(con, "fake/scores:sonata/s1.musicxml")
    assert sonata is not None
    assert sonata["features"]["intervals"]["semitones"] == {"-1": 1, "2": 1, "3": 1}
    kern = get_piece(con, "fake/scores:chorale.krn")
    assert kern is not None
    assert kern["features"]["harmony"]["labels"] == {"I": 3, "V": 1}
    assert kern["features"]["intervals"]["n"] == 6  # split spine continues as its own voice
    lied = get_piece(con, "fake/scores:lied/l1.mscx")
    assert lied is not None and lied["features"]["harmony"]["source"] == "rntxt"
    assert lied["features"]["intervals"]["semitones"] == {"-2": 1, "4": 1}
    con.close()
    # features follow the indexed fingerprint: a changed file is picked up after re-indexing
    (corpora / "fake/scores/sonata/s1.musicxml").write_text(
        MUSICXML.replace("Allegro", "Presto"), encoding="utf-8"
    )
    assert compute_features(corpora).computed == 0
    index_corpora(corpora)
    assert compute_features(corpora).computed == 1
    # a file changed between the two passes is not read: its features are marked stale
    (corpora / "fake/scores/chorale.krn").write_text(KERN + "!! changed\n", encoding="utf-8")
    index_corpora(corpora)
    (corpora / "fake/scores/chorale.krn").write_text(KERN + "!! again\n", encoding="utf-8")
    assert compute_features(corpora).stale == 1


# --------------------------------------------------------------------------- CLI


def test_cli_roundtrip(corpora: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(corpora)
    assert main(["corpus", "index", "--root", root, "--quiet", "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "limit reached" in out
    assert main(["corpus", "index", "--root", root, "--quiet", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["index"]["parsed"] == 5
    assert main(["corpus", "index", "--root", root, "--quiet", "--features"]) == 0
    assert "computed 6" in capsys.readouterr().out
    assert main(["corpus", "query", "--root", root, "--key", "F", "--json", "--features"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["piece_key"] for r in rows] == ["fake/scores:sonata/s1.musicxml"]
    assert rows[0]["features"]["intervals"]["n"] == 3
    assert main(["corpus", "query", "--root", root, "--composer", "nobody"]) == 1
    capsys.readouterr()
    assert main(["corpus", "query", "--root", root, "--key", "H#"]) == 2
    assert "not a key" in capsys.readouterr().err
    assert main(["corpus", "show", "--root", root, "fake/scores:chorale.krn"]) == 0
    assert json.loads(capsys.readouterr().out)["form"] == "chorale"
    assert main(["corpus", "show", "--root", root, "fake/scores:nope"]) == 1
    capsys.readouterr()
    assert main(["corpus", "stats", "--root", root]) == 0
    assert "total\terror 1\tok 6\tskipped 1" in capsys.readouterr().out


def test_cli_setup_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = os.environ.pop("MUSICASCRIPT_CORPORA_ROOT", None)
    try:
        assert main(["corpus", "stats"]) == 2
        assert main(["corpus", "index", "--root", str(tmp_path)]) == 2
        assert "MANIFEST" in capsys.readouterr().err
        assert main(["corpus", "stats", "--root", str(tmp_path)]) == 2
        assert "run `musica corpus index`" in capsys.readouterr().err
        assert not (tmp_path / "_index").exists()
    finally:
        if env is not None:
            os.environ["MUSICASCRIPT_CORPORA_ROOT"] = env


# --------------------------------------------------------------------------- real SSD


@pytest.mark.local_only
def test_real_corpora_smoke(tmp_path: Path) -> None:
    root_s = os.environ.get("MUSICASCRIPT_CORPORA_ROOT")
    if not root_s or not (Path(root_s) / "MANIFEST.json").is_file():
        pytest.skip("MUSICASCRIPT_CORPORA_ROOT not set or not mounted")
    db = tmp_path / "smoke.sqlite3"
    rep = index_corpora(Path(root_s), db_path=db, sources=["humdrum/bach-370-chorales"], limit=50)
    assert rep.parsed == 50
    con = connect(db, create=False)
    assert len(query(con, composer="bach", limit=100)) == 50
    con.close()


# --------------------------------------------------------------------------- review fixes (#164)


def _outside(tmp_path: Path) -> Path:
    out = tmp_path / "outside"
    out.mkdir(exist_ok=True)
    (out / "secret.mscx").write_text(MSCX.replace("Lied", "SECRET"), encoding="utf-8")
    (out / "x.harmonies.tsv").write_text(DCML_HARM, encoding="utf-8")
    (out / "x.notes.tsv").write_text(DCML_NOTES, encoding="utf-8")
    return out


def test_dcml_symlinks_and_dotdot_are_not_followed(corpora: Path, tmp_path: Path) -> None:
    out = _outside(tmp_path)
    dcml = corpora / "dcml/suite"
    (dcml / "MS3/link.mscx").symlink_to(out / "secret.mscx")
    (dcml / "harmonies/p02.harmonies.tsv").symlink_to(out / "x.harmonies.tsv")
    meta = DCML_META
    meta += "p02\t1: 2/4\t\t2\t4.0\t5\t3\tc\tX\tLinked\t\tMS3/link.mscx\tPiano\t\n"
    meta += "../../../outside/x\t1: 2/4\t\t2\t4.0\t5\t3\tc\tX\tDotdot\t\tMS3/p01.mscx\tPiano\t\n"
    meta += "p04\t1: 2/4\t\t2\t4.0\t5\t3\tc\tX\tEscape\t\t../../outside/secret.mscx\tPiano\t\n"
    (dcml / "metadata.tsv").write_text(meta, encoding="utf-8")
    index_corpora(corpora)
    compute_features(corpora)
    con = _db(corpora)
    rows = con.execute(
        "SELECT relpath, title, files FROM pieces WHERE dataset='dcml/suite'"
    ).fetchall()
    assert [(r["relpath"], r["title"]) for r in rows] == [("MS3/p01.mscx", "Suite: Gigue")]
    assert ".." not in rows[0]["files"]
    con.close()
    dump = "\n".join(sqlite3.connect(default_db_path(corpora)).iterdump())
    assert "SECRET" not in dump and "outside" not in dump


def test_dcml_row_with_missing_score_is_recorded_as_skipped(corpora: Path) -> None:
    dcml = corpora / "dcml/suite"
    meta = DCML_META
    meta += "gone\t1: 2/4\t\t2\t4.0\t5\t3\tc\tX\tGone\t\tMS3/gone.mscx\tPiano\t\n"
    meta += "deep\t1: 2/4\t\t2\t4.0\t5\t3\tc\tX\tDeep\t\tnope/dir/deep.mscx\tPiano\t\n"
    (dcml / "metadata.tsv").write_text(meta, encoding="utf-8")
    rep = index_corpora(corpora).datasets
    suite = next(d for d in rep if d.name == "dcml/suite")
    assert suite.pieces_skipped == 2 and suite.error is None
    con = _db(corpora)
    rows = con.execute(
        "SELECT relpath, status, error, files FROM pieces WHERE dataset='dcml/suite' ORDER BY 1"
    ).fetchall()
    got = {r["relpath"]: (r["status"], r["error"], r["files"]) for r in rows}
    assert got["MS3/gone.mscx"] == ("skipped", "score file not found", "[]")
    assert got["nope/dir/deep.mscx"][:2] == ("skipped", "score file not found")
    assert got["MS3/p01.mscx"][0] == "ok"
    assert all(str(corpora) not in "".join(map(str, r)) for r in rows)
    assert "Gone" not in {r["title"] for r in query(con, dataset="dcml")}  # only `ok` is listed
    con.close()
    # stable on a re-run; picked up once the file appears
    assert next(d for d in index_corpora(corpora).datasets if d.name == "dcml/suite").parsed == 0
    (dcml / "MS3/gone.mscx").write_text(MSCX, encoding="utf-8")
    index_corpora(corpora)
    con = _db(corpora)
    row = con.execute("SELECT status FROM pieces WHERE relpath='MS3/gone.mscx'").fetchone()
    assert row["status"] == "ok"
    con.close()
    compute_features(corpora)


def test_dcml_unsafe_rows_are_still_dropped_not_recorded(corpora: Path, tmp_path: Path) -> None:
    dcml = corpora / "dcml/suite"
    row = "p9\t1: 2/4\t\t2\t4.0\t5\t3\tc\tX\tEsc\t\t../../nowhere/missing.mscx\tPiano\t\n"
    (dcml / "metadata.tsv").write_text(DCML_META + row, encoding="utf-8")
    index_corpora(corpora)
    con = _db(corpora)
    paths = [
        r["relpath"] for r in con.execute("SELECT relpath FROM pieces WHERE dataset='dcml/suite'")
    ]
    assert paths == ["MS3/p01.mscx"]
    con.close()


def test_dcml_piece_names_with_ellipsis_are_kept(corpora: Path) -> None:
    dcml = corpora / "dcml/suite"
    name = "090 Hast du denn, Jesu, dein..."
    (dcml / f"MS3/{name}.mscx").write_text(MSCX, encoding="utf-8")
    (dcml / f"harmonies/{name}.harmonies.tsv").write_text(DCML_HARM, encoding="utf-8")
    row = f"{name}\t1: 4/4\t\t2\t4.0\t5\t3\tG\tX\tChoral\t\tMS3/{name}.mscx\tPiano\t\n"
    (dcml / "metadata.tsv").write_text(DCML_META + row, encoding="utf-8")
    index_corpora(corpora)
    con = _db(corpora)
    piece = get_piece(con, f"dcml/suite:MS3/{name}.mscx")
    assert piece is not None and piece["has_harmony"]
    assert [f["role"] for f in piece["files"]] == ["score", "harmony"]
    con.close()


def test_symlinked_dcml_metadata_is_ignored(corpora: Path, tmp_path: Path) -> None:
    out = _outside(tmp_path)
    dcml = corpora / "dcml/suite"
    (out / "metadata.tsv").write_text(DCML_META, encoding="utf-8")
    (dcml / "metadata.tsv").unlink()
    (dcml / "metadata.tsv").symlink_to(out / "metadata.tsv")
    index_corpora(corpora)
    con = _db(corpora)
    # without a usable metadata.tsv the directory is scanned generically (no symlinks)
    rows = query(con, dataset="dcml")
    assert [r["path"] for r in rows] == ["MS3/p01.mscx"]
    assert rows[0]["title"] == "Lied"  # read from the score, not from the outside TSV
    con.close()


def test_features_refuse_unsafe_paths(corpora: Path, tmp_path: Path) -> None:
    from musicascript.corpus import features as feat
    from musicascript.corpus.formats import FormatError

    _outside(tmp_path)
    with pytest.raises(FormatError, match="unsafe"):
        feat.compute(
            corpora / "dcml/suite",
            [{"path": "../../../outside/x.notes.tsv", "role": "notes", "format": "dcml-notes"}],
            "",
        )


def test_mxl_container_bomb_is_rejected(corpora: Path) -> None:
    bomb = corpora / "fake/scores/bomb.mxl"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("META-INF/container.xml", "<c>" + " " * (8 * 1024 * 1024) + "</c>")
        zf.writestr("score.xml", MUSICXML)
    assert bomb.stat().st_size < 100_000
    index_corpora(corpora)
    con = _db(corpora)
    row = con.execute("SELECT status, error FROM pieces WHERE relpath='bomb.mxl'").fetchone()
    assert row["status"] == "error" and "container.xml too large" in row["error"]
    con.close()


def test_broken_metadata_tsv_fails_only_that_dataset(
    corpora: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    meta = corpora / "dcml/suite/metadata.tsv"
    meta.write_text(DCML_META + "p09\t" + "x" * 200_000 + "\n", encoding="utf-8")
    rep = index_corpora(corpora)
    by = {d.name: d for d in rep.datasets}
    assert by["dcml/suite"].error and "Traceback" not in by["dcml/suite"].error
    assert not by["dcml/suite"].complete
    assert by["fake/scores"].complete and by["fake/scores"].pieces_ok == 5
    assert main(["corpus", "index", "--root", str(corpora), "--quiet"]) == 1
    captured = capsys.readouterr()
    assert "failed (" in captured.out and "could not scan dcml/suite" in captured.err
    assert "Traceback" not in captured.err


def test_interrupt_mid_candidate_leaves_no_partial_pieces(
    corpora: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import musicascript.corpus.indexer as ix

    abc = corpora / "fake/scores/tunes.abc"
    tunes = "".join(f"X:{i}\nT:Tune {i}\nC:Comp {i}\nK:D\nabc|\n" for i in range(1, 6))
    abc.write_text(tunes, encoding="utf-8")
    real_fold = ix.fold
    calls = {"n": 0}

    def flaky_fold(text: str | None) -> str:
        if text and text.startswith("Comp"):
            calls["n"] += 1
            if calls["n"] == 3:
                raise KeyboardInterrupt
        return real_fold(text)

    monkeypatch.setattr(ix, "fold", flaky_fold)
    assert index_corpora(corpora).interrupted
    con = _db(corpora)
    assert con.execute("SELECT COUNT(*) FROM pieces WHERE relpath='tunes.abc'").fetchone()[0] == 0
    assert con.execute("SELECT status FROM runs").fetchone()[0] == "interrupted"
    con.close()
    monkeypatch.setattr(ix, "fold", real_fold)
    index_corpora(corpora)
    con = _db(corpora)
    assert con.execute("SELECT COUNT(*) FROM pieces WHERE relpath='tunes.abc'").fetchone()[0] == 5
    con.close()


def test_cli_database_errors_are_clean(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"this is not a sqlite database" * 100)
    assert main(["corpus", "stats", "--db", str(bad)]) == 2
    err = capsys.readouterr().err
    assert "corpus error: index database" in err and "Traceback" not in err


def test_unknown_source_is_an_error(corpora: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from musicascript.corpus import ManifestError

    with pytest.raises(ManifestError, match="no manifest source matches"):
        index_corpora(corpora, sources=["nope"])
    assert main(["corpus", "index", "--root", str(corpora), "--source", "nope"]) == 2
    assert "no manifest source matches nope" in capsys.readouterr().err
    index_corpora(corpora)
    assert main(["corpus", "index", "--root", str(corpora), "--features", "--source", "x*"]) == 2


def test_like_wildcards_are_literal(corpora: Path) -> None:
    index_corpora(corpora)
    con = _db(corpora)
    assert query(con, dataset="dcm_") == []
    assert query(con, dataset="%") == []
    assert query(con, fmt="%") == []
    assert query(con, fmt="ker_") == []
    assert len(query(con, fmt="kern")) == 1
    con.close()


def test_features_version_change_triggers_rebuild(
    corpora: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from musicascript.corpus import features as feat

    index_corpora(corpora)
    assert compute_features(corpora).computed == 6
    assert compute_features(corpora).computed == 0
    monkeypatch.setattr(feat, "FEATURES_VERSION", feat.FEATURES_VERSION + 1)
    assert compute_features(corpora).computed == 6
    assert compute_features(corpora).computed == 0


def test_utf16_kern_is_decoded(corpora: Path) -> None:
    (corpora / "fake/scores/chorale.krn").write_bytes(KERN.encode("utf-16"))
    (info,) = parse_score(corpora / "fake/scores/chorale.krn", "kern")
    assert info.composer == "Kern, Test" and info.key == "G major"


# --------------------------------------------------------------------------- #192 L4, L5


def test_zip_member_cap_matches_plain_file_cap(corpora: Path) -> None:
    from musicascript.corpus import formats

    assert formats.MAX_UNZIPPED_BYTES <= formats.MAX_FILE_BYTES
    big = corpora / "fake/scores/big.mscz"
    with zipfile.ZipFile(big, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.mscx", b" " * (formats.MAX_UNZIPPED_BYTES + 1))
    assert big.stat().st_size < 1_000_000
    with pytest.raises(FormatError, match="archive member too large"):
        parse_score(big, "mscz")


def test_query_opens_the_index_read_only(
    corpora: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    q = importlib.import_module("musicascript.corpus.query")
    index_corpora(corpora)
    db = default_db_path(corpora)
    side = [db.with_name(db.name + s) for s in ("-wal", "-shm", "-journal")]
    assert not any(p.exists() for p in side)  # the indexer checkpointed and closed
    before = sorted(p.name for p in db.parent.iterdir())
    mtime = db.stat().st_mtime_ns
    # A read-write WAL connection creates -wal/-shm while it is open and removes them on
    # close, so look while the query runs, not only afterwards.
    seen: list[str] = []
    real = (q.query, q.get_piece, q.stats)

    def spy(fn: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            seen.extend(p.name for p in side if p.exists())
            return fn(*args, **kwargs)

        return wrapped

    for fn in real:
        monkeypatch.setattr(q, fn.__name__, spy(fn))
    root = str(corpora)
    assert main(["corpus", "query", "--root", root, "--composer", "bach", "--json"]) in (0, 1)
    assert main(["corpus", "show", "--root", root, "fake/scores:chorale.krn"]) == 0
    assert main(["corpus", "stats", "--root", root]) == 0
    capsys.readouterr()
    assert seen == []
    assert sorted(p.name for p in db.parent.iterdir()) == before
    assert not any(p.exists() for p in side)
    assert db.stat().st_mtime_ns == mtime
    con = connect(db, create=False, read_only=True)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        con.execute("DELETE FROM pieces")
    con.close()
    with pytest.raises(ValueError, match="read-only"):
        connect(db, read_only=True)


def test_read_only_open_refuses_a_leftover_wal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#192 N1: an immutable reader would miss rows that are only in a `-wal`, so a read-only
    open refuses while a `-wal`/`-shm` exists, and a read-write open (the indexer) recovers."""
    import shutil

    from musicascript.corpus.schema import IndexBusyError, SchemaError

    live = default_db_path(tmp_path / "live")
    writer = connect(live)
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("INSERT INTO meta(key, value) VALUES ('n1', 'committed')")
    writer.commit()
    # 1. a writer is running: committed data is still only in the WAL
    assert live.with_name(live.name + "-wal").stat().st_size > 0
    with pytest.raises(IndexBusyError, match="-wal and -shm.*musica corpus index"):
        connect(live, create=False, read_only=True)
    # 2. a crashed writer: the same files, frozen, with nobody holding the database
    crashed = default_db_path(tmp_path / "crashed")
    crashed.parent.mkdir(parents=True)
    for suffix in ("", "-wal", "-shm"):
        shutil.copyfile(
            live.with_name(live.name + suffix), crashed.with_name(crashed.name + suffix)
        )
    writer.close()
    assert not live.with_name(live.name + "-wal").exists()  # a clean close checkpoints
    ro = connect(live, create=False, read_only=True)
    assert ro.execute("SELECT value FROM meta WHERE key = 'n1'").fetchone()[0] == "committed"
    ro.close()
    crashed.with_name(crashed.name + "-shm").unlink()  # a -wal alone is refused as well
    with pytest.raises(IndexBusyError, match="-wal file"):
        connect(crashed, create=False, read_only=True)
    assert issubclass(IndexBusyError, SchemaError)  # one-line `corpus error:` in the CLI
    assert main(["corpus", "stats", "--root", str(tmp_path / "crashed")]) == 2
    err = capsys.readouterr().err
    assert err.startswith("corpus error:") and "-wal file" in err and "not found" not in err
    connect(crashed).close()  # what the indexer does: open read-write, checkpoint on close
    assert not crashed.with_name(crashed.name + "-wal").exists()
    ro = connect(crashed, create=False, read_only=True)
    assert ro.execute("SELECT value FROM meta WHERE key = 'n1'").fetchone()[0] == "committed"
    ro.close()
