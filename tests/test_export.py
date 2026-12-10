"""Exports (#31): MIDI, MusicXML, MEI, PDF via an installed engraver, provenance report."""

from __future__ import annotations

import ast
import json
import math
import os
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import musicascript
from musicascript.cli import main
from musicascript.export import FORMATS, ExportError, export_ir, parse_formats
from musicascript.export import pdf as pdf_mod
from musicascript.export import result as result_mod
from musicascript.export.mei import MEI_NS, VALIDATION, check_mei, export_mei
from musicascript.export.midi import (
    PPQ,
    _tempo_events,
    decode_notes,
    export_midi,
    read_smf,
    tick_seconds,
)
from musicascript.export.musicxml import export_musicxml
from musicascript.export.pitch import midi_float, spell
from musicascript.export.result import safe_write
from musicascript.export.score import beat_units, build_score, spell_span
from musicascript.export.timing import TempoReader
from musicascript.ir import load_ir
from musicascript.ir.models import SCHEMA_VERSION, AudioEvent, MusicIR, NoteEvent, TempoSegment
from musicascript.lang.compiler import TempoMap, compile_source

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "ir"
HELLO_SRC = ROOT / "examples" / "hello.msc"


def _fixture(name: str) -> MusicIR:
    return load_ir((FIX / f"{name}.json").read_text(encoding="utf-8"))


def _compile(src: str) -> MusicIR:
    ir, _ = compile_source(src)
    return ir


def _notes(ir: MusicIR) -> list[NoteEvent]:
    return sorted(
        (e for t in ir.tracks for e in t.events if isinstance(e, NoteEvent)),
        key=lambda e: (e.start, e.freq),
    )


def _cents(a: float, b: float) -> float:
    return 1200 * math.log2(a / b)


RAMP_SRC = """
piece "Ramp" {
  tempo 60 -> 132 over 8b
  meter 4/4
  tuning edo(12, a4: 440hz)
  length 20s
  instrument p = synth.pluck(decay: 1s)
  part a on p {
    at 0b: seq [C4:1b, D4:1b, E4:1b, F4:1b, G4:1b, A4:1b, B4:1b, C5:1b, D5:2b, E5:1.5b]
  }
}
"""


# ---------------------------------------------------------------- tempo map
def test_tempo_reader_matches_compiler_tempo_map_with_ramp() -> None:
    tm = TempoMap(60, 132, 8)
    reader = TempoReader(tm.segments())
    for beat in (0, 0.5, 3, 7.99, 8, 8.25, 15, 40):
        assert reader.seconds(beat) == pytest.approx(tm.seconds(beat), abs=1e-9)
        assert reader.beats(tm.seconds(beat)) == pytest.approx(beat, abs=1e-9)


def test_tempo_reader_without_segments_assumes_and_warns() -> None:
    r = TempoReader([])
    assert r.seconds(2) == pytest.approx(1.0)
    assert r.warnings and "assumed" in r.warnings[0]


# ---------------------------------------------------------------- pitch
def test_spelling_keeps_microtonal_deviation() -> None:
    sp = spell(440 * 2 ** (50 / 1200), "A4+50c")
    assert (sp.step, sp.alter, sp.octave) == ("A", 0.5, 4)
    assert sp.microtonal
    eb = spell(311.1269837220809, "Eb4")
    assert (eb.step, eb.alter, eb.octave) == ("E", -1.0, 4)
    assert not eb.microtonal
    assert spell(261.6255653005986).step == "C"
    assert midi_float(440.0) == 69


# ---------------------------------------------------------------- MIDI
def test_midi_round_trip_hello_times_and_pitches() -> None:
    ir = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    data, res = export_midi(ir)
    assert data is not None and res.status == "written"
    smf = read_smf(data)
    assert smf.format == 1 and smf.ppq == 480
    got = decode_notes(smf)
    want = _notes(ir)
    assert len(got) == len(want) == 11
    for g, w in zip(got, want, strict=True):
        assert g.start == pytest.approx(w.start, abs=1e-3)
        assert g.end == pytest.approx(w.start + w.dur, abs=1e-3)
        assert abs(_cents(g.freq, w.freq)) < 0.05
    # the two +50 cent notes are bent, never rounded
    assert res.details["notes_with_pitch_bend"] == 2
    assert res.details["max_pitch_error_cents"] < 0.05
    # the synth `tone` and curves of hello are not MIDI notes: reported, not invented
    assert len([n for n in got if n.channel == 9]) == 0


def test_midi_microtonal_chord_gets_one_channel_per_bend() -> None:
    ir = _fixture("ratio_tuning")
    data, res = export_midi(ir)
    assert data is not None
    got = decode_notes(read_smf(data))
    want = _notes(ir)
    assert len(got) == len(want)
    for g, w in zip(got, want, strict=True):
        assert abs(_cents(g.freq, w.freq)) < 0.05
    chord = [g for g in got if g.start == pytest.approx(got[-1].start)]
    assert len(chord) == 3 and len({c.channel for c in chord}) == 3
    assert 9 not in {g.channel for g in got}
    assert not [w for w in res.warnings if "cent" in w]


def test_midi_tempo_ramp_onsets_follow_the_ir() -> None:
    ir = _compile(RAMP_SRC)
    data, res = export_midi(ir)
    assert data is not None
    got = decode_notes(read_smf(data))
    want = _notes(ir)
    for g, w in zip(got, want, strict=True):
        assert g.start == pytest.approx(w.start, abs=2e-3)
    assert res.details["max_onset_error_ms"] < 2.0
    assert res.details["tempo_events"] > 60  # stepped every 1/8 beat over the 8-beat ramp


def _cluster_ir(n: int) -> MusicIR:
    """`n` simultaneous notes, each a different number of cents off the grid."""
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    notes = [
        NoteEvent(start=0.0, dur=1.0, freq=220 * 2 ** ((100 * k + 3 * k + 1) / 1200))
        for k in range(n)
    ]
    t = base.tracks[0].model_copy(update={"events": notes, "controls": []})
    return base.model_copy(update={"tracks": [t]})


def test_midi_channel_exhaustion_is_reported_not_silent() -> None:
    data, res = export_midi(_cluster_ir(20))
    assert data is not None
    joined = " ".join(res.warnings)
    assert "not enough MIDI channels" in joined
    assert "cent" in joined and "pitch-bend conflicts" in joined
    got = decode_notes(read_smf(data))
    assert len(got) == 20


def test_midi_fifteen_bends_fit_exactly() -> None:
    data, res = export_midi(_cluster_ir(15))
    assert data is not None
    assert not res.warnings
    assert res.details["max_pitch_error_cents"] < 0.05


# ---------------------------------------------------------------- MusicXML
def _voice_totals(root: ET.Element) -> list[int]:
    totals = []
    for m in root.iter("measure"):
        cur, best = 0, 0
        for el in m:
            if el.tag == "note" and el.find("chord") is None:
                cur += int(el.findtext("duration") or 0)
            elif el.tag == "backup":
                best = max(best, cur)
                cur -= int(el.findtext("duration") or 0)
        totals.append(max(best, cur))
    return totals


def _sounding_xml_notes(root: ET.Element) -> int:
    count = 0
    for n in root.iter("note"):
        if n.find("rest") is not None:
            continue
        if any(t.get("type") == "stop" for t in n.findall("tie")):
            continue
        count += 1
    return count


@pytest.mark.parametrize("name", ["hello", "ratio_tuning", "azimuth_8ch", "param_control"])
def test_musicxml_parses_and_measures_add_up(name: str) -> None:
    ir = _fixture(name)
    data, res = export_musicxml(ir)
    assert data is not None and res.status == "written"
    root = ET.fromstring(data)
    assert root.tag == "score-partwise" and root.get("version") == "4.0"
    score = build_score(ir)
    assert set(_voice_totals(root)) == {score.measure_units}
    assert _sounding_xml_notes(root) == len({(e.start, e.dur, e.freq) for e in _notes(ir)})


def test_musicxml_microtones_and_quantisation_are_reported() -> None:
    ir = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    data, res = export_musicxml(ir)
    assert data is not None
    alters = [float(a.text or 0) for a in ET.fromstring(data).iter("alter")]
    assert 0.5 in alters
    assert any("fractional <alter>" in w for w in res.warnings)

    trip = _compile(
        'piece "T" {\n tempo 60\n meter 2/4\n tuning edo(12, a4: 440hz)\n length 4s\n'
        " instrument p = synth.pluck(decay: 1s)\n"
        " part a on p { at 0b: seq [C4:0.3333333b, D4:0.3333333b, E4:0.3333334b] }\n}\n"
    )
    _, res = export_musicxml(trip)
    assert any("not on the 32nd-note grid" in w for w in res.warnings)
    assert res.details["onsets_moved_to_grid"] == 2


def test_musicxml_overlapping_notes_use_separate_voices() -> None:
    ir = _compile(
        'piece "V" {\n tempo 60\n meter 4/4\n tuning edo(12, a4: 440hz)\n length 6s\n'
        " instrument p = synth.pluck(decay: 1s)\n"
        " part a on p {\n  at 0b: seq [C5:3b]\n  at 1b: seq [E4:1b, F4:1b, G4:2b]\n }\n}\n"
    )
    data, res = export_musicxml(ir)
    assert data is not None
    root = ET.fromstring(data)
    assert res.details["parts"]["a"]["voices"] == 2
    assert {v.text for v in root.iter("voice")} == {"1", "2"}
    assert set(_voice_totals(root)) == {32}
    ties = [t.get("type") for t in root.iter("tie")]
    assert ties.count("start") == ties.count("stop") >= 1  # G4 crosses the barline


def test_music21_parses_musicxml_if_available(tmp_path: Path) -> None:
    # CI installs the `corpus` extra and sets MUSICASCRIPT_REQUIRE_MUSIC21=1, so a missing
    # music21 there fails instead of silently skipping (#248).
    if os.environ.get("MUSICASCRIPT_REQUIRE_MUSIC21") == "1":
        import music21
    else:
        music21 = pytest.importorskip("music21")
    data, _ = export_musicxml(_compile(HELLO_SRC.read_text(encoding="utf-8")))
    assert data is not None
    p = tmp_path / "hello.musicxml"
    p.write_bytes(data)
    s = music21.converter.parse(str(p))
    pitches = [p for n in s.flatten().notes for p in n.pitches]
    assert len(pitches) == 11
    # A4+50c is written as <alter>0.5</alter> and its 7st transposition (E5+50c) as F5 with
    # <alter>-0.5</alter>. music21 10.5.2 reads these as quarter-tone accidentals (A~4, F`5)
    # with microtone 0, so check the pitch-space value, which counts the accidental and any
    # microtone together and holds for either representation (#248).
    fractional = sorted(p.ps for p in pitches if p.ps % 1)
    assert fractional == pytest.approx([69.5, 76.5])


# ---------------------------------------------------------------- MEI
def test_mei_well_formed_for_twelve_tone_piece() -> None:
    ir = _fixture("azimuth_8ch")
    data, res = export_mei(ir)
    assert data is not None and res.status == "written"
    root = ET.fromstring(data)
    assert root.tag == f"{{{MEI_NS}}}mei" and root.get("meiversion") == "5.0"
    notes = list(root.iter(f"{{{MEI_NS}}}note"))
    starts = [n for n in notes if n.get("tie") in (None, "i")]
    assert len(starts) == len(_notes(ir))
    assert all(n.get("pname") in list("abcdefg") for n in notes)


def test_mei_skips_microtonal_piece_with_reason() -> None:
    data, res = export_mei(_fixture("ratio_tuning"))
    assert data is None and res.status == "skipped"
    assert res.reason and "12-semitone grid" in res.reason


# ---------------------------------------------------------------- electronic pieces
def test_electronic_piece_skips_score_and_midi(tmp_path: Path) -> None:
    ir = _fixture("tone_only")
    out = export_ir(ir, tmp_path, FORMATS, source_name="tone_only.json")
    by = {r.format: r for r in out.results}
    for fmt in ("midi", "musicxml", "mei", "pdf"):
        assert by[fmt].status == "skipped"
        assert by[fmt].reason and "electronic piece" in by[fmt].reason
        assert not by[fmt].files
    assert by["report"].status == "written"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "tone_only.export-report.json",
        "tone_only.export-report.md",
    ]
    rep = json.loads((tmp_path / "tone_only.export-report.json").read_text())
    assert rep["electronic_piece"] is True
    assert rep["not_in_symbolic_exports"] == {"synth_events": 2, "track_control_curves": 1}
    assert out.ok


# ---------------------------------------------------------------- PDF
def test_pdf_skipped_without_engraver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_mod.confine, "which_absolute", lambda name: None)
    out = export_ir(_fixture("hello"), tmp_path, ["pdf"])
    (r,) = out.results
    assert r.status == "skipped" and r.reason and "no engraver found" in r.reason
    assert not list(tmp_path.glob("*.pdf"))


def test_pdf_uses_engraver_found_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stand-in `mscore` on PATH: checks the command line and that the PDF is collected."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "mscore"
    fake.write_text(
        "#!/bin/sh\n"
        '[ "$1" = "-o" ] || exit 3\n'
        'grep -q "<score-partwise" "$3" || exit 4\n'
        "printf '%%PDF-1.4 fake\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2\"\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    out = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"], source_name="hello.json")
    (r,) = out.results
    assert r.status == "written" and r.files == ["hello.pdf"]
    assert (tmp_path / "out" / "hello.pdf").read_bytes().startswith(b"%PDF-")


def test_pdf_engraver_failure_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "mscore"
    fake.write_text("#!/bin/sh\necho boom in /Users/someone/secret/dir >&2\nexit 1\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    out = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"])
    (r,) = out.results
    assert r.status == "failed" and r.reason and "boom" in r.reason
    assert "someone" not in r.reason and "<path>" in r.reason
    assert not out.ok


def test_pdf_kept_when_engraver_aborts_after_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MuseScore 4 on macOS was observed to abort at shutdown after writing the PDF."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "mscore"
    fake.write_text(
        "#!/bin/sh\nprintf '%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2\"\nexit 134\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    out = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"], source_name="hello.json")
    (r,) = out.results
    assert r.status == "written" and r.files == ["hello.pdf"]
    assert any("code 134" in w and "kept" in w for w in r.warnings)


# ---------------------------------------------------------------- report + CLI
def _strings(x: object) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for k, v in x.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(x, list):
        return [s for v in x for s in _strings(v)]
    return []


def test_cli_export_writes_files_and_report(tmp_path: Path) -> None:
    out = tmp_path / "out"
    code = main(["export", str(HELLO_SRC), "--format", "midi,musicxml,mei,report", "-o", str(out)])
    assert code == 0
    names = sorted(p.name for p in out.iterdir())
    assert names == [
        "hello.export-report.json",
        "hello.export-report.md",
        "hello.mid",
        "hello.musicxml",
    ]
    rep = json.loads((out / "hello.export-report.json").read_text())
    assert rep["source"] == {"name": "hello.msc", "kind": "msc", "sha256": rep["source"]["sha256"]}
    assert len(rep["source"]["sha256"]) == 64
    assert rep["ir"]["seed"] == 7 and rep["ir"]["schema_version"] == SCHEMA_VERSION
    assert rep["sources_used"]["knowledge_profile"] == "none"
    assert rep["sources_used"]["devices"] == [
        "fx.gain",
        "fx.reverb",
        "synth.additive",
        "synth.noise",
    ]
    status = {e["format"]: e["status"] for e in rep["exports"]}
    assert status == {
        "midi": "written",
        "musicxml": "written",
        "mei": "skipped",
        "report": "written",
    }
    assert rep["not_in_symbolic_exports"]["synth_events"] == 1
    for s in _strings(rep):
        assert str(tmp_path) not in s and not s.startswith("/")
    md = (out / "hello.export-report.md").read_text()
    assert "| mei | skipped |" in md and str(tmp_path) not in md


def test_cli_export_from_ir_json_and_bad_format(tmp_path: Path) -> None:
    assert (
        main(["export", str(FIX / "ratio_tuning.json"), "--format", "midi", "-o", str(tmp_path)])
        == 0
    )
    assert (tmp_path / "ratio_tuning.mid").is_file()
    assert main(["export", str(FIX / "hello.json"), "--format", "wav", "-o", str(tmp_path)]) == 2
    with pytest.raises(ExportError):
        parse_formats("midi,mp3")
    assert parse_formats("MIDI, midi,report") == ["midi", "report"]


def test_export_package_consumes_ir_only() -> None:
    """Layering: export imports musicascript.ir (and itself), never lang/runtime/agent.
    `musicascript.echo` (shortening of echoed user text, #123) is a leaf module shared by the
    IR validators and depends on nothing in the package. `musicascript.confine` (engraver and
    plugin-worker confinement, #189) and `musicascript.safexml` (entity-refusing XML parsing,
    #192) are leaf modules too."""
    leaves = ("musicascript.echo", "musicascript.confine", "musicascript.safexml")
    for leaf in leaves:
        src = (ROOT / "src" / Path(*leaf.split("."))).with_suffix(".py").read_text("utf-8")
        assert "from musicascript" not in src and "import musicascript" not in src, leaf
    pkg = ROOT / "src" / "musicascript" / "export"
    for f in pkg.glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                if node.module == "musicascript":
                    assert {a.name for a in node.names} <= {"echo", "confine", "safexml"}, f.name
                elif node.module.startswith("musicascript"):
                    assert node.module.startswith("musicascript.ir") or (node.module in leaves), (
                        f.name,
                        node.module,
                    )
            elif isinstance(node, ast.Import):
                assert not any(a.name.startswith("musicascript") for a in node.names), f.name


# ---------------------------------------------------------------- review fixes
def _fake_engraver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    """Put a stand-in `mscore` (shell script) first on PATH. Never runs a real engraver."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    fake = bindir / "mscore"
    fake.write_text("#!/bin/sh\n" + body)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))


_WRITE_PDF = "printf '%%PDF-1.4\\nstartxref\\n0\\n%%%%EOF\\n' > \"$2\"\n"


def test_pdf_ordinary_error_exit_is_failure_even_with_a_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_engraver(tmp_path, monkeypatch, _WRITE_PDF + "exit 1\n")
    out = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"])
    (r,) = out.results
    assert r.status == "failed" and "code 1" in (r.reason or "")
    assert not list((tmp_path / "out").glob("*.pdf"))


def test_pdf_without_startxref_is_not_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_engraver(tmp_path, monkeypatch, "printf '%%PDF-1.4\\n%%%%EOF\\n' > \"$2\"\nexit 134\n")
    (r,) = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"]).results
    assert r.status == "failed"


def test_pdf_timeout_kills_engraver_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "child.pid"
    _fake_engraver(tmp_path, monkeypatch, f"sleep 30 &\necho $! > '{pidfile}'\nwait\n")
    # #129: the timeout must outlast the fake engraver's start-up (fork sh, fork sleep, write
    # the pid file) also on a loaded machine; with 1 s the pid file was sometimes not written
    # yet when the group was killed. The engraver itself sleeps 30 s, so it still times out.
    monkeypatch.setattr(pdf_mod, "TIMEOUT_S", 5.0)
    # the pid file lies outside the engraver's work dir, which the macOS sandbox (#189)
    # rightly refuses; this test is about the process group, so it runs unconfined
    monkeypatch.setattr(pdf_mod, "CONFINE", False)
    (r,) = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"]).results
    assert r.status == "failed" and "TimeoutExpired" in (r.reason or "")
    pid = int(pidfile.read_text())
    # the killed child is re-parented and reaped by init/launchd, which may take a while
    # under load: wait up to 10 s (it would otherwise live for 30 s)
    deadline = time.monotonic() + 10.0
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        if time.monotonic() > deadline:
            pytest.fail("the engraver's child process survived the timeout")
        time.sleep(0.05)


def test_pdf_stderr_redacts_paths_with_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_engraver(
        tmp_path,
        monkeypatch,
        "echo 'opendir /Users/john doe/Library/Application Support/x: No such file' >&2\nexit 2\n",
    )
    (r,) = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"]).results
    assert r.reason is not None
    assert "john" not in r.reason and "doe" not in r.reason and "Support" not in r.reason
    assert "<path>: No such file" in r.reason


def test_pdf_of_mixed_piece_names_what_is_not_represented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_engraver(tmp_path, monkeypatch, _WRITE_PDF)
    (r,) = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"]).results
    assert r.status == "written"
    assert any(w.startswith("not represented (sound, not notes)") for w in r.warnings)


def test_export_never_writes_through_a_symlink(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (out / "hello.mid").symlink_to(victim)
    res = export_ir(_fixture("hello"), out, ["midi", "musicxml"], source_name="hello.json")
    by = {r.format: r for r in res.results}
    assert by["midi"].status == "failed" and "symbolic link" in (by["midi"].reason or "")
    assert by["musicxml"].status == "written"
    assert victim.read_text() == "keep me"
    assert (out / "hello.mid").is_symlink()
    assert not [p for p in out.iterdir() if p.name.endswith(".tmp")]


def test_output_path_that_is_a_file_is_an_export_error(tmp_path: Path) -> None:
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(ExportError):
        export_ir(_fixture("hello"), f, ["midi"])
    assert main(["export", str(FIX / "hello.json"), "--format", "midi", "-o", str(f)]) == 2


def test_midi_reported_pitch_error_matches_the_decoded_file() -> None:
    ir = _cluster_ir(20)
    data, res = export_midi(ir)
    assert data is not None
    got = decode_notes(read_smf(data))
    want = _notes(ir)
    worst = max(abs(_cents(g.freq, w.freq)) for g, w in zip(got, want, strict=True))
    assert res.details["max_pitch_error_cents"] == pytest.approx(worst, abs=0.01)


def _ramp_overlap_ir(shift_s: float = 0.0) -> MusicIR:
    """Segment 1 ramps 60 -> 120 bpm over 16 beats, but segment 2 starts at beat 8."""
    seg1 = TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=120, end_beat=16)
    t8 = TempoReader([seg1]).seconds(8)  # the ramp as written, up to beat 8 (90 bpm there)
    seg2 = TempoSegment(start_beat=8, start_time=t8 + shift_s, bpm=90, bpm_end=90)
    tr = TempoReader([seg1, seg2])
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    notes = [NoteEvent(start=tr.seconds(b), dur=0.2, freq=440.0) for b in range(13)]
    t = base.tracks[0].model_copy(update={"events": notes, "controls": []})
    return base.model_copy(update={"tracks": [t], "tempo": [seg1, seg2]})


def test_midi_ramp_running_past_next_segment_is_cut() -> None:
    ir = _ramp_overlap_ir()
    data, res = export_midi(ir)
    assert data is not None
    assert any("the ramp is cut there" in w for w in res.warnings)
    assert res.details["max_onset_error_ms"] < 1.0
    got = decode_notes(read_smf(data))
    for g, w in zip(got, _notes(ir), strict=True):
        assert g.start == pytest.approx(w.start, abs=1e-3)


def test_midi_warns_when_onsets_cannot_follow_the_ir() -> None:
    """A segment whose start_time disagrees with the bpm curve cannot be expressed in MIDI."""
    data, res = export_midi(_ramp_overlap_ir(shift_s=0.2))
    assert data is not None
    assert res.details["max_onset_error_ms"] > 100
    assert any("MIDI onsets differ from the IR" in w for w in res.warnings)


def test_mei_tied_continuation_has_gestural_accidental_only() -> None:
    ir = _compile(
        'piece "T" {\n tempo 60\n meter 2/4\n tuning edo(12, a4: 440hz)\n length 6s\n'
        " instrument p = synth.pluck(decay: 1s)\n"
        " part a on p { at 1b: seq [F#4:2b] }\n}\n"
    )
    data, _ = export_mei(ir)
    assert data is not None
    notes = list(ET.fromstring(data).iter(f"{{{MEI_NS}}}note"))
    assert [(n.get("tie"), n.get("accid"), n.get("accid.ges")) for n in notes] == [
        ("i", "s", None),
        ("t", None, "s"),
    ]


def test_report_names_dropped_audio_treatments(tmp_path: Path) -> None:
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    audio = AudioEvent(start=0.0, dur=2.0, asset="loop01", loop=True, stretch=2.0, pitch=-300)
    t = base.tracks[1].model_copy(update={"events": [audio], "controls": []})
    ir = base.model_copy(update={"tracks": [base.tracks[0], t]})
    out = export_ir(ir, tmp_path, ["midi", "report"], source_name="mixed.msc")
    assert out.report["not_in_symbolic_exports"]["audio_treatments"] == {
        "loop": 1,
        "stretch": 1,
        "pitch": 1,
    }
    midi = out.results[0]
    assert any("audio treatments: loop x1, stretch x1, pitch x1" in w for w in midi.warnings)
    assert "audio treatments" in (tmp_path / "mixed.export-report.md").read_text()


# ---------------------------------------------------------------- #75 follow-ups
_POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")


# #107 item 6: the umask is process-wide state. Changing it in the test process would race with
# any other test writing files at the same time (threaded runners, or a plugin that runs tests
# concurrently in one process). These tests therefore never touch the test process's umask: the
# export runs in a child process started with its own umask (`subprocess.run(umask=...)`), so
# they are isolated under any parallel runner. `test_umask_tests_do_not_change_this_process`
# guards against a regression to the in-process `os.umask` pattern.
_UMASK_CHILD = """
import json, sys
from pathlib import Path
from musicascript.export import export_ir
from musicascript.ir import load_ir
ir = load_ir(Path(sys.argv[1]).read_text(encoding="utf-8"))
out = export_ir(ir, Path(sys.argv[2]), sys.argv[3].split(","), source_name=sys.argv[4] or None)
print(json.dumps([[r.status, r.files] for r in out.results]))
"""


def _export_in_child(
    umask: int, fixture: str, outdir: Path, formats: str, source_name: str = ""
) -> list[tuple[str, list[str]]]:
    """Run `export_ir` in a fresh interpreter whose umask is `umask`; return (status, files)."""
    env = dict(os.environ)
    src = str(Path(musicascript.__file__).resolve().parents[1])
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [src, env.get("PYTHONPATH")]))
    argv = [str(FIX / f"{fixture}.json"), str(outdir), formats, source_name]
    proc = subprocess.run(
        [sys.executable, "-c", _UMASK_CHILD, *argv],
        umask=umask,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return [(st, files) for st, files in json.loads(proc.stdout)]


@_POSIX_ONLY
@pytest.mark.parametrize("umask", [0o022, 0o027, 0o077])
def test_new_export_files_get_0666_minus_umask(tmp_path: Path, umask: int) -> None:
    results = _export_in_child(umask, "hello", tmp_path / "out", "midi,musicxml,report")
    files = [f for _, fs in results for f in fs]
    assert len(files) == 4
    for name in files:
        assert stat.S_IMODE((tmp_path / "out" / name).stat().st_mode) == 0o666 & ~umask, name


@_POSIX_ONLY
def test_overwritten_export_file_keeps_its_mode(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    target = out / "hello.mid"
    target.write_bytes(b"old")
    target.chmod(0o640)
    # umask 077 would give 0600 to a new file; the existing mode must win
    ((status, _),) = _export_in_child(0o077, "hello", out, "midi", "hello.json")
    assert status == "written"
    assert target.read_bytes().startswith(b"MThd")
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert not [p for p in out.iterdir() if p.name.endswith(".tmp")]


def test_umask_tests_do_not_change_this_process() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "umask"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "os"
    ]
    assert not calls, "set the umask in a child process (_export_in_child), not with os.umask"


# ---------------------------------------------------------------- #107 safe_write
@_POSIX_ONLY
def test_overwrite_keeps_only_permission_bits_not_setuid(tmp_path: Path) -> None:
    target = tmp_path / "x.mid"
    target.write_bytes(b"old")
    os.chmod(target, 0o4750)
    if not stat.S_IMODE(target.stat().st_mode) & stat.S_ISUID:
        pytest.skip("this filesystem does not keep the setuid bit")
    safe_write(target, b"new")
    assert target.read_bytes() == b"new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o750


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_safe_write_removes_temp_file_on_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: type[BaseException]
) -> None:
    target = tmp_path / "x.mid"
    target.write_bytes(b"old")

    def interrupted(src: object, dst: object) -> None:
        raise exc()

    monkeypatch.setattr(result_mod.os, "replace", interrupted)
    with pytest.raises(exc):  # re-raised as is, not turned into ExportError
        safe_write(target, b"new")
    monkeypatch.undo()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.mid"]
    assert target.read_bytes() == b"old"


def test_safe_write_os_error_becomes_export_error_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(src: object, dst: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(result_mod.os, "replace", full)
    with pytest.raises(ExportError, match="No space left"):
        safe_write(tmp_path / "x.mid", b"new")
    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


def test_output_directory_that_is_a_symlink_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ExportError, match="symbolic link"):
        export_ir(_fixture("hello"), link, ["midi"])
    assert main(["export", str(FIX / "hello.json"), "--format", "midi", "-o", str(link)]) == 2
    assert list(real.iterdir()) == []


def _values(a: int, b: int, meter: tuple[int, int]) -> list[tuple[str, int]]:
    vals = spell_span(a, b, meter)
    assert sum(u for u, _, _ in vals) == b - a
    return [(t, d) for _, t, d in vals]


def test_beat_units_follow_simple_and_compound_metres() -> None:
    assert beat_units((4, 4)) == 8 and beat_units((3, 4)) == 8 and beat_units((2, 2)) == 16
    assert beat_units((6, 8)) == 12 and beat_units((9, 8)) == 12 and beat_units((12, 8)) == 12
    assert beat_units((6, 4)) == 24 and beat_units((3, 8)) == 4 and beat_units((5, 8)) == 4


def test_rhythm_spelling_shows_the_beats_of_the_metre() -> None:
    # 6/8: 2nd to 5th eighth (offsets 4..16) -> quarter tied to eighth at the 2nd dotted beat
    assert _values(4, 16, (6, 8)) == [("quarter", 0), ("eighth", 0)]
    assert _values(0, 24, (6, 8)) == [("half", 1)]  # whole bar: one dotted half
    assert _values(0, 12, (6, 8)) == [("quarter", 1)]
    # 9/8 whole bar: dotted half + dotted quarter (not whole + eighth)
    assert _values(0, 36, (9, 8)) == [("half", 1), ("quarter", 1)]
    # 4/4: beats 2-4 -> quarter + half (the middle of the bar stays visible)
    assert _values(8, 32, (4, 4)) == [("quarter", 0), ("half", 0)]
    assert _values(0, 24, (4, 4)) == [("half", 1)]  # from the downbeat it may cross
    # 2/4 syncopation: an off-beat quarter is tied at the beat
    assert _values(4, 12, (2, 4)) == [("eighth", 0), ("eighth", 0)]
    # within one beat nothing changes
    assert _values(1, 4, (4, 4)) == [("16th", 1)]


def test_musicxml_six_eight_spells_against_dotted_beats() -> None:
    ir = _compile(
        'piece "S" {\n tempo 60\n meter 6/8\n tuning edo(12, a4: 440hz)\n length 4s\n'
        " instrument p = synth.pluck(decay: 1s)\n"
        " part a on p { at 0.5b: seq [C4:1.5b] }\n}\n"
    )
    data, res = export_musicxml(ir)
    assert data is not None and res.status == "written"
    root = ET.fromstring(data)
    first = root.find("part/measure")
    assert first is not None
    notes = [
        (n.findtext("type"), len(n.findall("dot")), n.find("rest") is not None)
        for n in first.iter("note")
    ]
    assert notes == [
        ("eighth", 0, True),
        ("quarter", 0, False),
        ("eighth", 0, False),
        ("quarter", 0, True),  # rest for the last two eighths of the 2nd dotted beat
    ]
    assert set(_voice_totals(root)) == {24}


def test_overlapping_ramp_rule_is_shared_by_midi_and_score() -> None:
    """MUSIC_IR_SPEC "Tempo map": an overlapping ramp keeps its slope and is cut, everywhere."""
    ir = _ramp_overlap_ir()
    tr = TempoReader(ir.tempo)
    # the slope comes from end_beat (60 -> 120 over 16 beats), not from the cut at beat 8
    k = (120 - 60) / 16
    assert tr.seconds(4) == pytest.approx(60 / k * math.log((60 + k * 4) / 60))
    assert tr.seconds(9) == pytest.approx(tr.seconds(8) + 60 / 90)  # segment 2 governs
    _, mid = export_midi(ir)
    xml, mx = export_musicxml(ir)
    assert xml is not None
    for res in (mid, mx):
        assert any("the ramp is cut there" in w for w in res.warnings)
    # the cut ramp gets no end mark at 120 bpm: the next segment's 90 bpm takes over at beat 8
    marks = [float(v.text or 0) for v in ET.fromstring(xml).iter("per-minute")]
    assert marks == [60.0, 90.0]


def test_ir_spec_defines_the_tempo_map_rules() -> None:
    spec = (ROOT / "docs" / "MUSIC_IR_SPEC.md").read_text(encoding="utf-8")
    section = spec.split("## Tempo map", 1)[1].split("\n## ", 1)[0]
    assert "Overlapping ramp" in section and "export/timing.py" in section


# ---------------------------------------------------------------- #107 tempo-map edge cases
def _ir_with_tempo(segs: list[TempoSegment], beats: list[float]) -> MusicIR:
    """hello.msc with one note at each of `beats` (placed by the map itself) and map `segs`."""
    tr = TempoReader(segs)
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    notes = [NoteEvent(start=tr.seconds(b), dur=0.2, freq=440.0) for b in beats]
    t = base.tracks[0].model_copy(update={"events": notes, "controls": []})
    return base.model_copy(update={"tracks": [t], "tempo": segs})


# 10 beats at 30 bpm before beat 10 (20 s, consistent with holding 30 bpm), then 30 -> 300 bpm
_LATE_RAMP = TempoSegment(start_beat=10, start_time=20, bpm=30, bpm_end=300, end_beat=12)


def test_first_bpm_holds_before_the_first_segment() -> None:
    """Like the compiler (which holds bpm0 before beat 0), never extrapolate a ramp backwards."""
    tr = TempoReader([_LATE_RAMP])
    tm = TempoMap(30, 300, 2)  # the same ramp from the compiler, shifted by 10 beats / 20 s
    for beat in (-3, 0, 4, 9.5, 10, 10.5, 12, 15):
        want = 20 + tm.seconds(beat - 10)
        assert tr.seconds(beat) == pytest.approx(want, abs=1e-9), beat
        assert tr.beats(want) == pytest.approx(beat, abs=1e-9), beat
    assert tr.seconds(4) == pytest.approx(8.0)  # 30 bpm before beat 10, not a reversed ramp
    assert tr.warnings == []


def test_midi_onsets_before_a_late_first_ramp_are_exact() -> None:
    ir = _ir_with_tempo([_LATE_RAMP], [0, 2, 5, 9, 10, 11, 12, 14])
    data, res = export_midi(ir)
    assert data is not None
    assert res.details["max_onset_error_ms"] < 1.0
    tempos = _tempo_events(TempoReader(ir.tempo))
    assert tempos[0] == (0, 2_000_000)  # 30 bpm from tick 0, not the ramp's first step
    for g, w in zip(decode_notes(read_smf(data)), _notes(ir), strict=True):
        assert g.start == pytest.approx(w.start, abs=1e-3)


def test_tempo_map_whose_beat_zero_is_not_at_zero_seconds_warns() -> None:
    """The issue's example: beat 10 at 1 s at 30 bpm puts beat 0 at -19 s."""
    seg = TempoSegment(start_beat=10, start_time=1, bpm=30, bpm_end=300, end_beat=12)
    tr = TempoReader([seg])
    assert tr.seconds(0) == pytest.approx(-19.0)
    assert tr.beats(0.5) == pytest.approx(9.75)  # 30 bpm held, not the ramp run backwards
    assert any("puts beat 0 at -19 s" in w for w in tr.warnings)
    # a MIDI file starts at beat 0, so its tick time is the IR time + 19 s; it is reported
    _, res = export_midi(_ir_with_tempo([seg], [10, 11, 12]))
    assert any("puts beat 0 at -19 s" in w for w in res.warnings)
    assert res.details["max_onset_error_ms"] == pytest.approx(19_000, abs=1)
    ticks = [round(tr.beats(t) * PPQ) for t in (1.0, 2.0)]
    assert [tick_seconds(t, _tempo_events(tr)) for t in ticks] == pytest.approx(
        [20.0, 21.0], abs=1e-3
    )


def test_start_time_out_of_order_warns() -> None:
    segs = [
        TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=60),
        TempoSegment(start_beat=8, start_time=5, bpm=60, bpm_end=60),
        TempoSegment(start_beat=16, start_time=4, bpm=60, bpm_end=60),
    ]
    (w,) = TempoReader(segs).warnings
    assert "beat 16" in w and "start_time must increase with start_beat" in w
    assert TempoReader(segs[:2]).warnings == []  # increasing start_time: silent
    _, res = export_midi(_ir_with_tempo(segs, [0, 9, 17]))
    assert any("start_time must increase" in w for w in res.warnings)


def _validated(ir: MusicIR) -> MusicIR:
    """Run `ir` through real IR validation (model_copy skips it), as a hand-written file is."""
    return MusicIR.model_validate_json(ir.to_json())


def test_ir_validation_rejects_start_time_out_of_order_without_echoing_values() -> None:
    """#107 item 3: the spec rule is enforced at load; the message has location + rule only."""
    from musicascript.ir.models import validation_text

    segs = [
        TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=60),
        TempoSegment(start_beat=16, start_time=4.125, bpm=77.5, bpm_end=77.5),
        TempoSegment(start_beat=8, start_time=5.375, bpm=60, bpm_end=60),
    ]
    with pytest.raises(ValueError) as exc:
        _validated(_ir_with_tempo(segs, [0]))
    text = validation_text(exc.value)
    assert "tempo[1].start_time must be after tempo[2].start_time" in text
    assert "start_time must increase with start_beat" in text
    for value in ("4.125", "5.375", "77.5", "16"):
        assert value not in text
    # equal start_time for different start_beat is also out of order (strictly increasing)
    flat = [segs[0], TempoSegment(start_beat=8, start_time=0, bpm=60, bpm_end=60)]
    with pytest.raises(ValueError, match="start_time must increase"):
        _validated(_ir_with_tempo(flat, [0]))


def test_ir_validation_accepts_shared_start_beat_and_unsorted_but_consistent_maps() -> None:
    ramp = TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=120, end_beat=8)
    const = TempoSegment(start_beat=0, start_time=3, bpm=90, bpm_end=90)  # shadows `ramp`
    later = TempoSegment(start_beat=8, start_time=9, bpm=90, bpm_end=90)
    _validated(_ir_with_tempo([later, ramp, const], [0]))  # list order is free; beats decide
    shadowed_late = TempoSegment(start_beat=8, start_time=1, bpm=90, bpm_end=90)
    _validated(_ir_with_tempo([shadowed_late, later], [0]))  # a shadowed segment is not counted


def test_issue_107_hand_written_late_ramp_ir_midi_onsets() -> None:
    """#107 item 2 with the issue's own IR: beat 10 at 1 s, 30 -> 300 bpm up to beat 12.
    Holding 30 bpm before beat 10 puts beat 0 at -19 s, so every onset moves by exactly 19 s;
    the issue reports ~15.5 s of extra error when the ramp was extrapolated backwards."""
    seg = {"start_beat": 10, "start_time": 1, "bpm": 30, "bpm_end": 300, "end_beat": 12}
    raw = json.loads(_ir_with_tempo([TempoSegment(**seg)], [10, 10.5, 11, 12, 13]).to_json())
    raw["tempo"] = [seg]
    ir = MusicIR.model_validate(raw)
    data, res = export_midi(ir)
    assert data is not None
    got = [n.start for n in decode_notes(read_smf(data))]
    want = [n.start for n in _notes(ir)]
    # every onset is shifted by the same 19 s (the file starts at beat 0), nothing else
    assert [g - w for g, w in zip(got, want, strict=True)] == pytest.approx([19.0] * 5, abs=1e-3)
    assert res.details["max_onset_error_ms"] == pytest.approx(19_000, abs=1)


def test_segments_sharing_a_start_beat_last_wins_without_spurious_warning() -> None:
    ramp = TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=120, end_beat=8)
    const = TempoSegment(start_beat=0, start_time=0, bpm=90, bpm_end=90)
    tr = TempoReader([ramp, const])
    assert tr.warnings == []  # the shadowed ramp governs zero beats: nothing is cut
    assert len(tr.pieces) == 1
    assert tr.seconds(3) == pytest.approx(2.0)
    assert tr.beats(2.0) == pytest.approx(3.0)
    # the order in the list decides, not the kind of segment
    assert TempoReader([const, ramp]).seconds(8) == pytest.approx(TempoReader([ramp]).seconds(8))


def test_ir_spec_defines_the_107_tempo_rules() -> None:
    spec = (ROOT / "docs" / "MUSIC_IR_SPEC.md").read_text(encoding="utf-8")
    section = spec.split("## Tempo map", 1)[1].split("\n## ", 1)[0]
    assert "Before the first segment" in section
    assert "`start_time` must increase" in section


# ---------------------------------------------------------------- #107 MEI self-check
def test_mei_self_check_passes_on_written_output() -> None:
    data, res = export_mei(_fixture("azimuth_8ch"))
    assert data is not None and res.status == "written"
    assert check_mei(data) == []
    assert res.details["validation"] == VALIDATION
    assert "not validated against the MEI RelaxNG schema at export time" in VALIDATION
    assert "validated against the MEI 5.0 RelaxNG schema in" in VALIDATION


def _mutated_mei(edit: str) -> bytes:
    data, _ = export_mei(_fixture("azimuth_8ch"))
    assert data is not None
    root = ET.fromstring(data)
    q = f"{{{MEI_NS}}}"
    if edit == "drop_staff":
        me = next(root.iter(f"{q}measure"))
        me.remove(me.findall(f"{q}staff")[-1])
    elif edit == "bad_pname":
        next(root.iter(f"{q}note")).set("pname", "h")
    elif edit == "no_dur":
        n = next(e for e in root.iter(f"{q}note") if e.get("dur"))
        del n.attrib["dur"]
    elif edit == "foreign":
        next(root.iter(f"{q}layer")).append(ET.Element("note"))
    elif edit == "measure_n":
        next(root.iter(f"{q}measure")).set("n", "7")
    return ET.tostring(root)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        ("drop_staff", "one <staff> per staffDef"),
        ("bad_pname", "pitch 'h'"),
        ("no_dur", "dur None"),
        ("foreign", "outside the MEI namespace"),
        ("measure_n", "numbered '7'"),
    ],
)
def test_mei_self_check_finds_structural_errors(edit: str, message: str) -> None:
    problems = check_mei(_mutated_mei(edit))
    assert any(message in p for p in problems), problems


def test_mei_self_check_rejects_malformed_xml() -> None:
    (p,) = check_mei(b"<mei xmlns='http://www.music-encoding.org/ns/mei'><meiHead></mei>")
    assert p.startswith("not well-formed XML")


def test_mei_export_fails_instead_of_writing_a_document_that_fails_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from musicascript.export import mei as mei_mod

    monkeypatch.setattr(mei_mod, "to_mei", lambda score, ir, warnings=None: b"<mei/>")
    data, res = export_mei(_fixture("azimuth_8ch"))
    assert data is None and res.status == "failed"
    assert res.reason and res.reason.startswith("MEI self-check failed")


# ---------------------------------------------------------------- #107 review: extreme octaves
def _extreme_octave_ir(freq: float) -> MusicIR:
    """hello.msc with a single note at `freq` (one 1 s note at the start)."""
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    t = base.tracks[0].model_copy(
        update={"events": [NoteEvent(start=0.0, dur=1.0, freq=freq)], "controls": []}
    )
    return base.model_copy(update={"tracks": [t]})


# #137 replaced #107's behaviour (MEI wrote oct="-1" / oct="10"): a written octave outside 0..9
# is not valid MusicXML (XSD `octave` type, checked in the music21-bundled 2.0 XSD; 4.0
# [verify]), so such notes are left out of the score and counted, like MIDI's keys 0..127.
_C0 = 440.0 * 2 ** (-57 / 12)  # 16.35 Hz, lowest writable note
_B9 = 440.0 * 2 ** (62 / 12)  # 15804 Hz, highest writable note
_EXTREME_OCTAVES = [
    ("A-1", 440.0 / 32, -1),
    ("C10", _C0 * 1024, 10),
    ("denormal", 5e-321, -1069),
]


@pytest.mark.parametrize(("label", "freq", "octave"), _EXTREME_OCTAVES)
def test_score_formats_skip_a_piece_whose_only_note_is_outside_octaves_0_to_9(
    tmp_path: Path, label: str, freq: float, octave: int
) -> None:
    ir = _extreme_octave_ir(freq)
    assert spell(freq).octave == octave
    score = build_score(ir)
    assert score.parts == [] and score.out_of_range_notes == 1
    for export in (export_musicxml, export_mei):
        data, res = export(ir, score)
        assert data is None and res.status == "skipped"
        assert res.reason and "outside the written octave range 0..9" in res.reason
        assert any(f"(octave {octave})" in w for w in res.warnings)
    out = tmp_path / "out"
    outcome = export_ir(ir, out, ["musicxml", "mei", "pdf", "midi"], source_name=f"{label}.json")
    by = {r.format: r for r in outcome.results}
    assert {by[f].status for f in ("musicxml", "mei", "pdf")} == {"skipped"}
    assert not list(out.glob("*.musicxml")) and not list(out.glob("*.mei"))
    assert outcome.ok


def test_notes_outside_octaves_0_to_9_are_left_out_and_counted() -> None:
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    notes = [
        NoteEvent(start=0.0, dur=1.0, freq=_C0),
        NoteEvent(start=1.0, dur=1.0, freq=_C0 / 2),  # C-1
        NoteEvent(start=2.0, dur=1.0, freq=_B9),
        NoteEvent(start=2.0, dur=1.0, freq=_C0 * 1024),  # C10, in a chord with B9
    ] + [NoteEvent(start=3.0 + k, dur=0.5, freq=20000.0) for k in range(3)]  # D#10
    t = base.tracks[0].model_copy(update={"events": notes, "controls": []})
    ir = base.model_copy(update={"tracks": [t]})
    xml, res = export_musicxml(ir)
    assert xml is not None and res.status == "written"
    octaves = [int(o.text or "") for o in ET.fromstring(xml).iter("octave")]
    assert sorted(set(octaves)) == [0, 9]
    assert res.details["notes"] == 2 and res.details["notes_out_of_octave_range"] == 5
    (w,) = [w for w in res.warnings if "octave range" in w]
    assert w.startswith("5 note(s) lie outside the written octave range 0..9")
    assert "track 'melody' at 1 s, 8.1758 Hz (octave -1)" in w and w.endswith("; and 2 more)")
    # MEI writes the same two notes and its self-check now holds the range too
    mei, mres = export_mei(ir)
    assert mei is not None and mres.status == "written", mres.reason
    assert {n.get("oct") for n in ET.fromstring(mei).iter(f"{{{MEI_NS}}}note")} == {"0", "9"}
    assert mres.details["notes_out_of_octave_range"] == 5


def test_in_range_pieces_report_no_octave_detail() -> None:
    """The detail appears only when a note was left out (reports of other pieces unchanged)."""
    _, res = export_musicxml(_extreme_octave_ir(_C0))
    assert res.status == "written" and "notes_out_of_octave_range" not in res.details
    assert not [w for w in res.warnings if "octave range" in w]


def test_mei_self_check_rejects_octaves_outside_the_writer_range() -> None:
    data, _ = export_mei(_extreme_octave_ir(_C0))
    assert data is not None and check_mei(data) == []
    for bad in ("-1", "10", "x"):
        problems = check_mei(data.replace(b'oct="0"', f'oct="{bad}"'.encode()))
        assert problems and set(problems) == {f"<note> has pitch 'c'/{bad!r}"}


def test_source_note_below_c0_is_left_out_of_the_mei_score() -> None:
    """#107's reproduction `seq [A-1:1b]`: no longer written as oct="-1" (#137)."""
    ir = _compile(
        'piece "Low" {\n tempo 60\n meter 4/4\n tuning edo(12, a4: 440hz)\n length 2s\n'
        " instrument p = synth.pluck(decay: 1s)\n"
        " part a on p { at 0b: seq [A-1:1b, A0:1b] }\n}\n"
    )
    data, res = export_mei(ir)
    assert data is not None and res.status == "written", res.reason
    (note,) = ET.fromstring(data).iter(f"{{{MEI_NS}}}note")
    assert (note.get("pname"), note.get("oct")) == ("a", "0")
    assert any("1 note(s) lie outside" in w and "(octave -1)" in w for w in res.warnings)


def test_mei_self_check_failure_reason_counts_all_problems(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from musicascript.export import mei as mei_mod

    monkeypatch.setattr(mei_mod, "check_mei", lambda data: [f"p{i}" for i in range(7)])
    _, res = export_mei(_fixture("azimuth_8ch"))
    assert res.status == "failed"
    assert res.reason == "MEI self-check failed, 7 problem(s): p0; p1; p2; p3; p4 (and 2 more)"


# ---------------------------------------------------------------- #123: XML-invalid characters
_GRID_SRC = (
    'piece "Grid" {\n tempo 60\n meter 4/4\n tuning edo(12, a4: 440hz)\n length 2s\n'
    " instrument p = synth.pluck(decay: 1s)\n"
    " part a on p { at 0b: seq [C4:1b, E4:1b] }\n}\n"
)
# a C0 control, the noncharacter U+FFFE, a lone surrogate (only possible in IR JSON) and a
# newline (allowed in XML, but it must not reach a Markdown heading)
_BAD_TEXT = [
    ("c0", "A\u0001B"),
    ("fffe", "A￾B"),
    ("surrogate", "A\udc80B"),
    ("newline", "A\nB"),
    ("all", "T\u0001￾\udc80\n# injected\r\n- line"),
]


def _with_text(title: str, part: str) -> MusicIR:
    """The 12-TET grid piece as external IR JSON with `title` and part (track) name `part`.

    Since #187 a valid IR cannot hold such a track id (ids are NAMEs), so `part` is set with
    `model_copy`, which skips validation: the exporters stay robust to any text they get."""
    d = json.loads(_compile(_GRID_SRC).to_json())
    d["title"] = title
    ir = load_ir(json.dumps(d))
    track = ir.tracks[0].model_copy(update={"id": part})
    return ir.model_copy(update={"tracks": [track, *ir.tracks[1:]]})


def _invalid_xml_chars(text: str) -> list[str]:
    return [
        c
        for c in text
        if (ord(c) < 0x20 and c not in "\t\n\r") or 0xD800 <= ord(c) <= 0xDFFF or c in "￾￿"
    ]


@pytest.mark.parametrize(("label", "text"), _BAD_TEXT)
def test_musicxml_and_mei_replace_xml_invalid_characters(label: str, text: str) -> None:
    from xml.dom import minidom

    ir = _with_text(text, text)
    n_bad = len(_invalid_xml_chars(text))

    mx, mres = export_musicxml(ir)
    assert mx is not None and mres.status == "written"
    root = ET.fromstring(mx)  # strict parser: raises on any XML-invalid character
    minidom.parseString(mx)
    title = root.findtext("work/work-title")
    part_name = root.findtext("part-list/score-part/part-name")
    assert title is not None and part_name is not None
    for got in (title, part_name):
        assert not _invalid_xml_chars(got)
        assert got.count("�") == n_bad
        assert ("\n" in got) == ("\n" in text)  # allowed characters are kept

    mei, eres = export_mei(ir)
    assert mei is not None and eres.status == "written", eres.reason
    assert check_mei(mei) == []
    mroot = ET.fromstring(mei)
    mtitle = mroot.findtext(f".//{{{MEI_NS}}}title")
    (sd,) = mroot.iter(f"{{{MEI_NS}}}staffDef")
    assert mtitle is not None and not _invalid_xml_chars(mtitle)
    assert sd.get("label", "").count("�") == n_bad

    for res in (mres, eres):
        warned = [w for w in res.warnings if "not allowed in XML 1.0" in w]
        if n_bad:
            (w,) = warned
            assert w.startswith(f"{2 * n_bad} character(s) not allowed in XML 1.0")
            assert "\n" not in w and "\udc80" not in w and "\u0001" not in w
        else:
            assert warned == []


def test_xml_warning_shortens_long_user_text() -> None:
    _, res = export_musicxml(_with_text("\u0001" + "x" * 10_000, "a"))
    (w,) = [w for w in res.warnings if "XML 1.0" in w]
    assert w.startswith("1 character(s)") and "(10001 chars)" in w and len(w) < 200


def test_xml_exports_of_valid_text_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """Text without XML-invalid characters (non-ASCII, TAB, newline included) is written
    byte for byte as without the cleaning step, and no warning is added."""
    from musicascript.export import mei as mei_mod
    from musicascript.export import musicxml as mx_mod

    ir = _with_text("Für\tdich\n日本 <&> \"q\" 'a'", "Stimme ü")
    mx, mres = export_musicxml(ir)
    mei, eres = export_mei(ir)
    assert mx is not None and mei is not None
    assert not any("XML 1.0" in w for w in mres.warnings + eres.warnings)
    monkeypatch.setattr(mx_mod, "clean_tree", lambda root: None)
    monkeypatch.setattr(mei_mod, "clean_tree", lambda root: None)
    assert export_musicxml(ir)[0] == mx
    assert export_mei(ir)[0] == mei


def test_export_ir_with_xml_invalid_title_writes_parseable_files(tmp_path: Path) -> None:
    title = "T\u0001￾\udc80\n# injected\r\n- line"
    ir = _with_text(title, "p\u0002")
    out = export_ir(ir, tmp_path, ["musicxml", "mei", "report"], source_name="bad.json")
    assert [r.status for r in out.results] == ["written"] * 3
    ET.fromstring((tmp_path / "bad.musicxml").read_bytes())
    assert check_mei((tmp_path / "bad.mei").read_bytes()) == []
    # the JSON report keeps the exact title (a lone surrogate as its \u escape)
    rep = json.loads((tmp_path / "bad.export-report.json").read_text(encoding="utf-8"))
    assert rep["ir"]["title"] == title
    md = (tmp_path / "bad.export-report.md").read_text(encoding="utf-8")
    assert md.splitlines()[0] == "# Export report: T\u0001￾� # injected - line"
    assert not any(line.startswith("# injected") for line in md.splitlines())


def test_report_markdown_single_line_fields_cannot_add_lines() -> None:
    from musicascript.export.report import build_report, report_markdown
    from musicascript.export.result import FormatResult

    ir = _with_text("ok", "a")
    prov = ir.provenance.model_copy(update={"compiler": "c\n# x", "notes": ["n1\r\n## y"]})
    ir = ir.model_copy(update={"provenance": prov})
    res = FormatResult(
        "midi", "skipped", reason="r\n| a | b |", warnings=["w\n# z"], details={"k\nk": "v"}
    )
    md = report_markdown(build_report(ir, [res], "src\n# s.msc", "msc"))
    heads = [line for line in md.splitlines() if line.startswith("#")]
    assert heads == [
        "# Export report: ok",
        "## Provenance",
        "## Content",
        "## Assumptions",
        "## Exports",
        "### midi",
    ]
    assert "| midi | skipped |  | r / a / b / |" in md
    assert "- warning: w # z" in md and "- k k: " in md


# ---------------------------------------------------------------- #129: MIDI text, crashes
def _midi_meta_texts(data: bytes) -> list[bytes]:
    """Track-name (0x03) meta event payloads, conductor track first."""
    return [ev[2:] for tr in read_smf(data).tracks for _, ev in tr if ev[:2] == b"\xff\x03"]


def test_midi_lone_surrogate_in_title_and_track_id_is_replaced_and_warned(
    tmp_path: Path,
) -> None:
    ir = _with_text("A\udc80B", "p\ud800")
    out = export_ir(ir, tmp_path, ["midi", "report"], source_name="bad.json")
    midi, rep = out.results
    assert midi.status == "written" and rep.status == "written"
    data = (tmp_path / "bad.mid").read_bytes()
    assert _midi_meta_texts(data) == ["A\ufffdB".encode(), "p\ufffd".encode()]
    (w,) = [w for w in midi.warnings if "lone surrogate" in w]
    assert w.startswith("2 lone surrogate(s) in MIDI text meta events")
    assert '(first in "A\\udc80B")' in w  # the echoed text is escaped, not raw
    assert "\udc80" not in w
    # the notes are unaffected
    assert len(decode_notes(read_smf(data))) == len(_notes(ir))


def test_midi_meta_text_without_surrogates_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """Text without lone surrogates (non-ASCII, controls, U+FFFE included) is written byte for
    byte as a plain UTF-8 encode, and no warning is added."""
    from musicascript.export import midi as midi_mod

    title, part = "Für\tdich\n日本 \u0001\ufffe", "Stimme ü"
    ir = _with_text(title, part)
    data, res = export_midi(ir)
    assert data is not None
    assert _midi_meta_texts(data) == [title.encode(), part.encode()]
    assert not any("surrogate" in w for w in res.warnings)
    monkeypatch.setattr(midi_mod._MetaText, "encode", lambda self, text: text.encode())
    assert export_midi(ir)[0] == data


def test_export_ir_turns_an_unexpected_exporter_error_into_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import musicascript.export as export_pkg

    def boom(ir: MusicIR) -> None:
        raise RuntimeError("bug with user text \n" + "x" * 500)

    monkeypatch.setattr(export_pkg, "export_midi", boom)
    out = export_ir(  # a 12-TET piece, so MEI is written too
        _with_text("ok", "a"), tmp_path, ["midi", "musicxml", "mei", "report"], source_name="h.json"
    )
    by = {r.format: r for r in out.results}
    assert by["midi"].status == "failed" and by["midi"].files == []
    reason = by["midi"].reason or ""
    assert reason.startswith("unexpected error in the MIDI exporter: RuntimeError: bug with")
    assert "\n" not in reason and "(" in reason and len(reason) < 200
    assert not out.ok
    for fmt in ("musicxml", "mei", "report"):
        assert by[fmt].status == "written", (fmt, by[fmt].reason)
    assert (tmp_path / "h.musicxml").is_file() and (tmp_path / "h.mei").is_file()
    assert not (tmp_path / "h.mid").exists()
    rep = json.loads((tmp_path / "h.export-report.json").read_text(encoding="utf-8"))
    assert rep["exports"][0]["status"] == "failed"


def test_export_ir_musicxml_crash_fails_musicxml_and_pdf_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import musicascript.export as export_pkg

    def boom(ir: MusicIR, score: object = None) -> None:
        raise ValueError()

    _fake_engraver(tmp_path, monkeypatch, _WRITE_PDF)
    monkeypatch.setattr(export_pkg, "export_musicxml", boom)
    out = export_ir(_fixture("hello"), tmp_path / "out", ["musicxml", "pdf", "midi"])
    by = {r.format: r for r in out.results}
    assert by["musicxml"].status == "failed" and by["pdf"].status == "failed"
    assert by["musicxml"].reason == "unexpected error in the MusicXML exporter: ValueError"
    assert by["pdf"].reason == "no MusicXML to engrave (the MusicXML exporter failed)"
    assert by["midi"].status == "written"


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_export_ir_does_not_swallow_interrupts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: type[BaseException]
) -> None:
    import musicascript.export as export_pkg

    def stop(ir: MusicIR) -> None:
        raise exc()

    monkeypatch.setattr(export_pkg, "export_midi", stop)
    with pytest.raises(exc):
        export_ir(_fixture("hello"), tmp_path, ["midi", "musicxml"])


# ---------------------------------------------------------------- #133: pipeline stages
@pytest.mark.parametrize("order", [["musicxml", "pdf"], ["pdf", "musicxml"]])
def test_musicxml_crash_is_cached_and_attributed_to_musicxml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: list[str]
) -> None:
    import musicascript.export as export_pkg

    calls: list[int] = []

    def boom(ir: MusicIR, score: object = None) -> None:
        calls.append(1)
        raise RuntimeError("musicxml bug")

    def no_pdf(xml: bytes) -> None:
        raise AssertionError("the PDF exporter must not run without MusicXML")

    monkeypatch.setattr(export_pkg, "export_musicxml", boom)
    monkeypatch.setattr(export_pkg, "export_pdf", no_pdf)
    out = export_ir(_fixture("hello"), tmp_path, [*order, "report"], source_name="h.json")
    by = {r.format: r for r in out.results}
    assert calls == [1]  # built once, for both formats
    assert by["musicxml"].reason == (
        "unexpected error in the MusicXML exporter: RuntimeError: musicxml bug"
    )
    assert by["pdf"].status == "failed" and by["pdf"].files == []
    assert by["pdf"].reason == "no MusicXML to engrave (the MusicXML exporter failed)"
    assert by["report"].status == "written"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "h.export-report.json",
        "h.export-report.md",
    ]


def test_build_score_crash_fails_score_formats_but_not_midi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import musicascript.export as export_pkg

    def boom(ir: MusicIR) -> None:
        raise RuntimeError("score bug \n" + "y" * 500)

    _fake_engraver(tmp_path, monkeypatch, _WRITE_PDF)
    monkeypatch.setattr(export_pkg, "build_score", boom)
    outdir = tmp_path / "out"
    out = export_ir(_fixture("hello"), outdir, FORMATS, source_name="h.json")
    by = {r.format: r for r in out.results}
    assert by["midi"].status == "written" and by["report"].status == "written"
    for fmt in ("musicxml", "mei", "pdf"):
        assert by[fmt].status == "failed" and by[fmt].files == [], fmt
        reason = by[fmt].reason or ""
        assert reason.startswith("unexpected error in the score builder: RuntimeError: score bug")
        assert "\n" not in reason and len(reason) < 200
    assert not out.ok
    assert sorted(p.name for p in outdir.iterdir()) == [
        "h.export-report.json",
        "h.export-report.md",
        "h.mid",
    ]
    rep = json.loads((outdir / "h.export-report.json").read_text(encoding="utf-8"))
    assert {e["format"]: e["status"] for e in rep["exports"]} == {
        "midi": "written",
        "musicxml": "failed",
        "mei": "failed",
        "pdf": "failed",
        "report": "written",
    }


def test_build_score_is_not_run_for_an_electronic_piece(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import musicascript.export as export_pkg

    def boom(ir: MusicIR) -> None:
        raise AssertionError("no score for an electronic piece")

    monkeypatch.setattr(export_pkg, "build_score", boom)
    out = export_ir(_fixture("tone_only"), tmp_path, FORMATS)
    assert out.ok
    assert {r.format: r.status for r in out.results}["musicxml"] == "skipped"


def test_build_report_crash_fails_the_report_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import musicascript.export as export_pkg

    def boom(*args: object) -> None:
        raise KeyError("report bug")

    monkeypatch.setattr(export_pkg, "build_report", boom)
    out = export_ir(_fixture("hello"), tmp_path, ["midi", "musicxml", "report"], source_name="h")
    by = {r.format: r for r in out.results}
    assert by["midi"].status == "written" and by["musicxml"].status == "written"
    assert by["report"].status == "failed" and by["report"].files == []
    assert by["report"].reason == "unexpected error in the report builder: KeyError: 'report bug'"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["h.mid", "h.musicxml"]
    assert out.report == {"exports": [r.to_dict() for r in out.results]}
    # without "report" requested, a report-builder crash fails nothing
    out = export_ir(_fixture("hello"), tmp_path / "b", ["midi"])
    assert out.ok and out.results[0].status == "written"


def _failing_write(monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    import musicascript.export as export_pkg

    real = export_pkg.safe_write

    def write(path: Path, data: bytes) -> None:
        if path.name.endswith(suffix):
            raise ExportError(f"cannot write {path.name}: No space left on device")
        real(path, data)

    monkeypatch.setattr(export_pkg, "safe_write", write)


@pytest.mark.parametrize("suffix", [".export-report.md", ".export-report.json"])
def test_report_pair_is_written_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    _failing_write(monkeypatch, suffix)
    out = export_ir(_fixture("hello"), tmp_path, ["midi", "report"], source_name="h.json")
    midi, rep = out.results
    assert midi.status == "written"
    assert rep.status == "failed" and rep.files == []
    assert rep.reason == f"cannot write h{suffix}: No space left on device"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["h.mid"]  # no half of the pair
    assert out.report["exports"][-1] == rep.to_dict()


def test_report_pair_replaced_from_an_earlier_run_is_removed_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    export_ir(_fixture("hello"), tmp_path, ["report"], source_name="h.json")
    _failing_write(monkeypatch, ".md")
    out = export_ir(_fixture("hello"), tmp_path, ["report"], source_name="h.json")
    assert out.results[0].status == "failed" and out.results[0].files == []
    # the new JSON (which would claim the pair was written) is not left behind
    assert not (tmp_path / "h.export-report.json").exists()


def test_report_pair_partial_file_that_cannot_be_removed_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _failing_write(monkeypatch, ".md")
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".export-report.json"):
            raise PermissionError(13, "Permission denied")
        real_unlink(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    out = export_ir(_fixture("hello"), tmp_path, ["report"], source_name="h.json")
    (rep,) = out.results
    assert rep.status == "failed"
    assert rep.files == ["h.export-report.json"]  # matches what is on disk
    assert rep.reason == (
        "cannot write h.export-report.md: No space left on device; "
        "the partial h.export-report.json could not be removed: Permission denied"
    )
    assert (tmp_path / "h.export-report.json").is_file()


def test_report_content_crash_writes_neither_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import musicascript.export as export_pkg

    def boom(rep: object) -> str:
        raise RuntimeError("markdown bug")

    monkeypatch.setattr(export_pkg, "report_markdown", boom)
    out = export_ir(_fixture("hello"), tmp_path, ["midi", "report"], source_name="h.json")
    midi, rep = out.results
    assert midi.status == "written"
    assert rep.status == "failed" and rep.files == []
    assert rep.reason == "unexpected error in the report exporter: RuntimeError: markdown bug"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["h.mid"]


# ---------------------------------------------------------------- #137: meters from external IR
@pytest.mark.parametrize("meter", [(0, 4), (-3, 4), (3, 0), (3, -4), (300, 4), (4, 3)])
def test_meter_the_formats_cannot_write_is_reported_not_written(meter: tuple[int, int]) -> None:
    """The compiler rejects most of these (MS215); IR JSON can still carry them. MIDI used to
    write a 0/4 time signature and crash on -3/4."""
    ir = _compile(_GRID_SRC).model_copy(update={"meter": meter})
    data, res = export_midi(ir)
    assert data is not None and res.status == "written"
    assert f"meter {meter[0]}/{meter[1]} cannot be a MIDI time signature; omitted" in res.warnings
    # (300, 4) is a valid MusicXML time signature, but since #147 the score also bounds the
    # count to the language's 1..255 (MS215), so it is framed as 4/4 like the others
    xml, xres = export_musicxml(ir)
    assert xml is not None and b"<beats>4</beats>" in xml and b"<beat-type>4</beat-type>" in xml
    assert any("cannot be notated as a time signature" in w for w in xres.warnings)


# ---------------------------------------------------------------- #146 / #147 export follow-ups
_SMALLEST_SUBNORMAL = 5e-324


def test_midi_float_handles_every_positive_finite_frequency() -> None:
    """freq / 440 underflows to 0.0 below about 2.2e-321 Hz; that crashed every format with a
    math domain error (#146). Ordinary frequencies keep the exact old expression."""
    for f in (_SMALLEST_SUBNORMAL, 1e-320, 2.2e-321, 5e-321):
        m = midi_float(f)
        assert math.isfinite(m) and m < -12_000
    assert midi_float(_SMALLEST_SUBNORMAL) == 69 + 12 * (-1074 - math.log2(440.0))
    for f in (1e-300, 8.1758, 261.6255653005986, 440.0, 15804.0, 23999.0):
        assert midi_float(f) == 69 + 12.0 * math.log2(f / 440.0)


def test_smallest_subnormal_freq_is_skipped_cleanly_by_every_format(tmp_path: Path) -> None:
    """#146: 5e-324 Hz made MIDI, MusicXML and MEI fail with an "unexpected error"."""
    ir = _extreme_octave_ir(_SMALLEST_SUBNORMAL)
    out = export_ir(
        ir, tmp_path, ["midi", "musicxml", "mei", "pdf", "report"], source_name="d.json"
    )
    by = {r.format: r for r in out.results}
    assert out.ok and {r.status for r in out.results} == {"skipped", "written"}
    assert by["report"].status == "written"
    assert by["midi"].status == "skipped"
    assert by["midi"].warnings == ["1 note(s) outside MIDI keys 0..127 were not written"]
    for fmt in ("musicxml", "mei", "pdf"):
        r = by[fmt]
        assert r.status == "skipped" and "outside the written octave range" in (r.reason or "")
        assert not any("unexpected" in w for w in r.warnings)
    assert "(octave -1078)" in by["musicxml"].warnings[-1]


def test_subnormal_note_in_a_mixed_piece_is_left_out_and_counted(tmp_path: Path) -> None:
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    notes = [
        NoteEvent(start=0.0, dur=1.0, freq=_SMALLEST_SUBNORMAL),
        NoteEvent(start=1.0, dur=1.0, freq=440.0),
    ]
    t = base.tracks[0].model_copy(update={"events": notes, "controls": []})
    ir = base.model_copy(update={"tracks": [t]})
    out = export_ir(ir, tmp_path, ["midi", "musicxml", "mei"], source_name="m.json")
    by = {r.format: r for r in out.results}
    assert {r.status for r in out.results} == {"written"}
    assert by["midi"].details["notes_written"] == 1
    for fmt in ("musicxml", "mei"):
        assert by[fmt].details["notes"] == 1
        assert by[fmt].details["notes_out_of_octave_range"] == 1


def test_skipped_score_formats_carry_the_out_of_range_count() -> None:
    """#147 item 2: ARCHITECTURE says details.notes_out_of_octave_range is set; it was empty
    when every note was out of range and the format was skipped."""
    ir = _extreme_octave_ir(440.0 / 32)
    for export in (export_musicxml, export_mei):
        data, res = export(ir)
        assert data is None and res.status == "skipped"
        assert res.details == {"notes": 0, "notes_out_of_octave_range": 1}


def _with_out_of_range_notes() -> MusicIR:
    base = _compile(HELLO_SRC.read_text(encoding="utf-8"))
    notes = [NoteEvent(start=0.0, dur=1.0, freq=440.0)] + [
        NoteEvent(start=1.0 + k, dur=0.5, freq=20000.0) for k in range(2)
    ]
    t = base.tracks[0].model_copy(update={"events": notes, "controls": []})
    return base.model_copy(update={"tracks": [t]})


def test_pdf_carries_the_dropped_notes_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#147 item 1: the PDF is engraved from the reduced MusicXML, so it lacks the same notes;
    its result (and the report.md row) now says so."""
    _fake_engraver(tmp_path, monkeypatch, _WRITE_PDF)
    out = export_ir(
        _with_out_of_range_notes(),
        tmp_path / "out",
        ["musicxml", "pdf", "report"],
        source_name="p.json",
    )
    mx, pdf, _ = out.results
    assert pdf.status == "written" and pdf.files == ["p.pdf"]
    (w,) = [w for w in mx.warnings if "octave range" in w]
    assert w.startswith("2 note(s) lie outside the written octave range 0..9")
    assert w in pdf.warnings
    assert pdf.details["notes_out_of_octave_range"] == 2
    md = (tmp_path / "out" / "p.export-report.md").read_text(encoding="utf-8")
    pdf_section = md[md.index("### pdf") :]
    assert "2 note(s) lie outside the written octave range" in pdf_section


def test_pdf_of_an_in_range_piece_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_engraver(tmp_path, monkeypatch, _WRITE_PDF)
    (pdf,) = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"]).results
    assert pdf.status == "written"
    assert not [w for w in pdf.warnings if "octave range" in w]
    assert "notes_out_of_octave_range" not in pdf.details


def test_pdf_skipped_for_out_of_range_notes_carries_the_warning(tmp_path: Path) -> None:
    out = export_ir(_extreme_octave_ir(440.0 / 32), tmp_path, ["pdf"])
    (pdf,) = out.results
    assert pdf.status == "skipped"
    assert any("(octave -1)" in w for w in pdf.warnings)
    assert pdf.details == {"notes_out_of_octave_range": 1}


def test_huge_external_ir_meter_is_framed_as_four_four_quickly(tmp_path: Path) -> None:
    """#147 item 5: meter (1000000, 4) from hand-written IR made one measure a million beats
    long and export ran for more than 20 s. The IR stays valid (no version change); the score
    bounds the count to 1..255 like the language (MS215)."""
    ir = _compile(_GRID_SRC).model_copy(update={"meter": (1_000_000, 4)})
    t0 = time.monotonic()
    out = export_ir(ir, tmp_path, ["midi", "musicxml", "mei", "report"], source_name="g.json")
    assert time.monotonic() - t0 < 5.0
    by = {r.format: r for r in out.results}
    assert {r.status for r in out.results} == {"written"}
    assert by["musicxml"].details["meter"] == "4/4"
    assert any("meter 1000000/4 cannot be notated" in w for w in by["musicxml"].warnings)
    assert "meter 1000000/4 cannot be a MIDI time signature; omitted" in by["midi"].warnings


def test_largest_language_meter_is_still_notated() -> None:
    ir = _compile(_GRID_SRC).model_copy(update={"meter": (255, 4)})
    xml, res = export_musicxml(ir)
    assert xml is not None and b"<beats>255</beats>" in xml
    assert res.details["meter"] == "255/4"
