"""Exports (#31): MIDI, MusicXML, MEI, PDF via an installed engraver, provenance report."""

from __future__ import annotations

import ast
import json
import math
import os
import stat
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from musicascript.cli import main
from musicascript.export import FORMATS, ExportError, export_ir, parse_formats
from musicascript.export import pdf as pdf_mod
from musicascript.export.mei import MEI_NS, export_mei
from musicascript.export.midi import decode_notes, export_midi, read_smf
from musicascript.export.musicxml import export_musicxml
from musicascript.export.pitch import midi_float, spell
from musicascript.export.score import build_score
from musicascript.export.timing import TempoReader
from musicascript.ir import load_ir
from musicascript.ir.models import MusicIR, NoteEvent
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
    music21 = pytest.importorskip("music21")
    data, _ = export_musicxml(_compile(HELLO_SRC.read_text(encoding="utf-8")))
    assert data is not None
    p = tmp_path / "hello.musicxml"
    p.write_bytes(data)
    s = music21.converter.parse(str(p))
    pitches = [p for n in s.flatten().notes for p in n.pitches]
    assert len(pitches) == 11
    assert any(abs(p.microtone.cents - 50) < 1 for p in pitches)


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
    monkeypatch.setattr(pdf_mod.shutil, "which", lambda name: None)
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
        "printf '%%PDF-1.4 fake\\n%%%%EOF\\n' > \"$2\"\n"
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
    fake.write_text("#!/bin/sh\nprintf '%%PDF-1.4\\n%%%%EOF\\n' > \"$2\"\nexit 134\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    out = export_ir(_fixture("hello"), tmp_path / "out", ["pdf"], source_name="hello.json")
    (r,) = out.results
    assert r.status == "written" and r.files == ["hello.pdf"]
    assert any("code 134" in w and "kept" in w for w in r.warnings)


@pytest.mark.local_only
def test_pdf_with_real_engraver(tmp_path: Path) -> None:
    if pdf_mod.find_engraver() is None:
        pytest.skip("no engraver installed")
    out = export_ir(_fixture("hello"), tmp_path, ["pdf"], source_name="hello.json")
    (r,) = out.results
    assert r.status == "written", r.reason
    assert (tmp_path / "hello.pdf").read_bytes().startswith(b"%PDF-")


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
    assert rep["ir"]["seed"] == 7 and rep["ir"]["schema_version"] == "0.3.0"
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
    """Layering: export imports musicascript.ir (and itself), never lang/runtime/agent."""
    pkg = ROOT / "src" / "musicascript" / "export"
    for f in pkg.glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                if node.module.startswith("musicascript"):
                    assert node.module.startswith("musicascript.ir"), (f.name, node.module)
            elif isinstance(node, ast.Import):
                assert not any(a.name.startswith("musicascript") for a in node.names), f.name
