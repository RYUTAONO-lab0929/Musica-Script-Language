"""Demonstration works (issue #32): every demo compiles to its committed IR, passes its checks,
and its committed / re-rendered measurements satisfy the claims in its README.

The full 48 kHz re-render (compared with the committed analysis.json) is `local_only`; CI
renders every demo at 22.05 kHz instead (all thirteen take a few seconds) and checks the same
claims on that audio.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("demos_build", ROOT / "demos" / "build.py")
assert _spec is not None and _spec.loader is not None
build = importlib.util.module_from_spec(_spec)
sys.modules["demos_build"] = build
_spec.loader.exec_module(build)

DEMOS = build.load_demos()
IDS = [d.id for d in DEMOS]


def _json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def test_demo_directories_are_complete() -> None:
    assert [d.number for d in DEMOS] == list(range(1, len(DEMOS) + 1))
    assert len(DEMOS) == 13
    for d in DEMOS:
        for name in ("README.md", "ir.json", "validation.json", "analysis.json", d.source):
            assert (d.path / name).is_file(), f"{d.id}: missing {name}"
        assert not list(d.path.glob("*.wav")), f"{d.id}: WAV files must not be committed"
        readme = (d.path / "README.md").read_text(encoding="utf-8")
        assert build.MEASURED_BEGIN in readme and build.MEASURED_END in readme
        assert (d.path / "ir.json").stat().st_size < 500_000


def _same(a: Any, b: Any, path: str = "") -> None:
    """Structural equality; floats may differ in the last bits across platforms' libm (the
    tempo-ramp times of demo 06 do between macOS and Linux), so they compare at 1e-9 relative."""
    if isinstance(a, float) or isinstance(b, float):
        assert isinstance(a, int | float) and isinstance(b, int | float), path
        assert a == pytest.approx(b, rel=1e-9, abs=1e-12), path
    elif isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), path
        for k in a:
            _same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _same(x, y, f"{path}[{i}]")
    else:
        assert a == b, path


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_source_compiles_to_committed_ir(demo: Any) -> None:
    ir = build.build_ir(demo)
    _same(json.loads(ir.to_json()), _json(demo.path / "ir.json"))
    assert build.warnings_of(demo) == []


@pytest.mark.parametrize("demo", [d for d in DEMOS if d.sketch], ids=lambda d: d.id)
def test_sketch_reproduces_source(demo: Any) -> None:
    assert build.sketch_output(demo) == demo.source_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_validation_passes_and_is_committed(demo: Any) -> None:
    ir = build.build_ir(demo)
    rep = build.validation(demo, ir)
    assert rep["passed"], rep
    for report in rep["rulesets"].values():
        assert report["counts"]["hard"] == 0
    assert build.dump(rep) == (demo.path / "validation.json").read_text(encoding="utf-8")


def test_declared_checks() -> None:
    by_num = {d.number: d for d in DEMOS}
    assert by_num[1].isorhythm_tracks == ("tenor",)
    assert "common_practice.chorale" in by_num[2].rulesets
    assert "common_practice.chorale" in by_num[3].rulesets
    assert "serial.twelve_tone" in by_num[5].rulesets
    iso = _json(by_num[1].path / "validation.json")["isorhythm"]["tenor"]
    assert iso["isorhythmic"] and iso["talea_period"] == 5 and iso["color_period"] == 10
    assert iso["talea_factors"] == ["1"] * 5 + ["1/2"] * 5
    chorale = _json(by_num[2].path / "validation.json")["rulesets"]["common_practice.chorale"]
    assert chorale["counts"]["soft"] == 0
    serial = _json(by_num[5].path / "validation.json")["rulesets"]["serial.twelve_tone"]
    assert serial["violations"] == []
    space = build.build_ir(by_num[6])
    assert space.channels == 8 and space.speakers is not None
    assert space.speakers.name == "ring8"
    assert by_num[7].rulesets == ("generic.ranges",)
    assert by_num[9].isorhythm_tracks == ("tenor", "motetus")
    assert by_num[12].rulesets == ("common_practice.chorale",)
    assert by_num[13].rulesets == ("common_practice.basic", "generic.ranges")


# Well-known published rows (pitch classes, C = 0); demo 05's row must be none of their 48
# forms. A demo row must be our own (issue #32); an earlier draft matched Webern's Op.24.
KNOWN_ROWS = {
    "Webern Op.21": [9, 6, 7, 8, 4, 5, 11, 10, 2, 1, 0, 3],
    "Webern Op.24": [11, 10, 2, 3, 7, 6, 8, 4, 5, 0, 1, 9],
    "Webern Op.27": [3, 11, 10, 2, 1, 0, 6, 4, 7, 5, 9, 8],
    "Webern Op.28": [10, 9, 0, 11, 3, 4, 1, 2, 6, 5, 8, 7],
    "Schoenberg Op.25": [4, 5, 7, 1, 6, 3, 8, 2, 11, 0, 9, 10],
    "Schoenberg Op.31": [10, 4, 6, 3, 5, 9, 2, 1, 7, 8, 11, 0],
    "Schoenberg Op.33a": [10, 5, 0, 11, 9, 6, 1, 3, 7, 8, 2, 4],
    "Berg Violin Concerto": [7, 10, 2, 6, 9, 0, 4, 8, 11, 1, 3, 5],
    "Berg Lyric Suite": [5, 4, 0, 9, 7, 2, 8, 1, 3, 6, 10, 11],
}
SERIAL_STATEMENTS = {
    "violin_part": ["P0", "R5", "I7", "RI0"],
    "clarinet_part": ["I3", "P8", "R3"],
    "cello_part": ["I5", "R0", "P5", "RI10"],
    "piano_part": ["RI5", "P2", "R11", "I0"],
}


def test_serial_row_is_original_and_statements_match_readme() -> None:
    from musicascript.theory.posttonal import pitch_classes
    from musicascript.theory.serial import identify_row_form, row_forms

    demo = next(d for d in DEMOS if d.number == 5)
    ir = build.build_ir(demo)
    row = [int(x) for x in ir.meta["row"]]
    forms = {tuple(f) for f in row_forms(row).values()}
    for name, known in KNOWN_ROWS.items():
        assert tuple(known) not in forms, f"demo 05 row is a form of {name}"
    readme = (demo.path / "README.md").read_text(encoding="utf-8")
    for track, labels in SERIAL_STATEMENTS.items():
        pcs = pitch_classes(ir, track)
        assert len(pcs) == 12 * len(labels)
        found = [identify_row_form(pcs[i : i + 12], row) for i in range(0, len(pcs), 12)]
        assert found == [[lab] for lab in labels], track
        part = track.removesuffix("_part")
        line = next(ln for ln in readme.splitlines() if ln.startswith(f"| {part} |"))
        assert [c.split(" ")[0] for c in line.split("|")[2].strip().split(", ")] == labels


# ---------------------------------------------------------------- works 07-13
def _demo(number: int) -> Any:
    return next(d for d in DEMOS if d.number == number)


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_no_violation_is_hidden(demo: Any) -> None:
    """No demo uses `meta.allow` to except a rule; every soft violation is in validation.json."""
    ir = build.build_ir(demo)
    assert "allow" not in ir.meta
    rep = _json(demo.path / "validation.json")
    for report in rep["rulesets"].values():
        assert report["counts"]["excepted"] == 0


# panels of demo 07: (start s, end s, collection); every attack in a panel uses only it
TAKEMITSU_PANELS = [
    (0.0, 13.0, {0, 1, 3, 4, 6, 7, 9, 10}),  # OCT(0,1)
    (13.0, 31.0, {0, 2, 4, 6, 8, 10}),  # WT(0)
    (31.0, 60.0, {1, 2, 4, 5, 7, 8, 10, 11}),  # OCT(1,2)
]
SEA_PCS = {3, 4, 9}  # the published "SEA" pitches (E-flat, E, A): not to be quoted literally


def test_takemitsu_panels_use_their_collections() -> None:
    import math

    from musicascript.ir.models import SynthEvent
    from musicascript.theory.view import ScoreView

    ir = build.build_ir(_demo(7))
    view = ScoreView(ir)
    ref = ir.tuning.reference_hz
    # every pitched attack: notes, and `tone` events with a frequency (e.g. the flute at 48 s)
    attacks: list[tuple[str, float, float, int]] = [
        (t.id, n.start, n.end, n.midi % 12) for t in view.tracks for n in t.notes
    ]
    tones = [
        (t.id, e.start, e.start + e.dur, round(69 + 12 * math.log2(e.freq / ref)) % 12)
        for t in ir.tracks
        for e in t.events
        if isinstance(e, SynthEvent) and e.freq is not None
    ]
    assert tones, "demo 07 has pitched tone events; they must be checked too"
    attacks += tones
    for track, start, _, pc in attacks:
        _, _, coll = next(p for p in TAKEMITSU_PANELS if p[0] <= start < p[1])
        assert pc in coll, (track, start, pc)
    for t in view.tracks:
        line = [(n.start, n.midi % 12) for n in t.melodic_line()]
        line += [(start, pc) for track, start, _, pc in tones if track == t.id]
        pcs = [pc for _, pc in sorted(line)]
        for i in range(len(pcs) - 2):
            assert set(pcs[i : i + 3]) != SEA_PCS, (t.id, i)
    # simultaneities too: at no attack do the pitches sounding together (all parts) contain it
    for at in sorted({start for _, start, _, _ in attacks}):
        sounding = {pc for _, start, end, pc in attacks if start <= at < end}
        assert not SEA_PCS <= sounding, (at, sorted(sounding))


def test_granular_isorhythm_uses_no_note_names_or_midi() -> None:
    import re

    from musicascript.ir.models import NoteEvent

    demo = _demo(9)
    src = demo.source_path.read_text(encoding="utf-8")
    code = "\n".join(ln.split("//")[0] for ln in src.splitlines())
    assert not re.search(r"\b[A-G](bb|x|#|b)?-?[0-9]\b", code), "a note name in the source"
    assert "^" not in code, "a degree pitch in the source"
    ir = build.build_ir(demo)
    kinds = {i.id: i.kind for i in ir.instruments}
    for t in ir.tracks:
        assert kinds[t.instrument] == "synth.granular"
        assert all(e.label is None for e in t.events if isinstance(e, NoteEvent))
    iso = _json(demo.path / "validation.json")["isorhythm"]
    assert iso["tenor"]["talea_period"] == 5 and iso["tenor"]["color_period"] == 6
    assert iso["motetus"]["talea_period"] == 7 and iso["motetus"]["color_period"] == 4
    for track in ("tenor", "motetus"):
        assert iso[track]["talea_factors"] == ["1"] * 3 + ["1/2"] * 3


def test_hindustani_demo_checks() -> None:
    from fractions import Fraction

    from musicascript.theory.hindustani import JI_5LIMIT_SVARA_RATIOS

    demo = _demo(10)
    ir = build.build_ir(demo)
    assert ir.tuning.kind == "ratios" and ir.tuning.tonic_hz == 196.0
    assert [Fraction(x).limit_denominator(100) for x in ir.tuning.steps] == list(
        JI_5LIMIT_SVARA_RATIOS
    )
    rep = _json(demo.path / "validation.json")
    for track in ("alap", "gat"):
        r = rep["raga"][track]
        assert r["raga"] == "bhimpalasi" and r["conforms"] and not r["off_grid"]
        assert r["vadi_rank"] == 1 and r["samvadi_rank"] == 2  # Ma, then Sa
    assert rep["raga"]["gat"]["pakad_occurrences"] == 1
    theka, bayan = rep["tala"]["theka"], rep["tala"]["bayan"]
    assert theka["tala"]["id"] == "jhaptal"
    assert theka["onsets"] == theka["onsets_on_matra"] == 31 and theka["onsets_on_sam"] == 4
    # the low stroke marks the tali vibhags only: never the khali vibhag ("0")
    assert set(bayan["per_vibhag_label"]) == {"x", "2", "3"}
    assert all(p["offset"] == "0" for p in bayan["positions"])
    # the same facts are declared in demo.toml and evaluated by build.py
    assert theka["expectations"] == {"all_on_matra": True}
    assert bayan["expectations"] == {"all_on_matra": True, "no_onsets_in": ["0"]}
    assert theka["expectation_failures"] == bayan["expectation_failures"] == []
    assert "expectations" not in rep["tala"]["gat"]


def test_failing_tala_expectation_fails_validation() -> None:
    demo = _demo(10)
    ir = build.build_ir(demo)
    # the gat has onsets between matras and in the khali vibhag
    gat = {"track": "gat", "tala": "jhaptal", "sam_beat": 36}
    strict = dataclasses.replace(
        demo, tala_checks=({**gat, "all_on_matra": True, "no_onsets_in": ["0"]},)
    )
    rep = build.validation(strict, ir)
    assert not rep["passed"]
    failures = rep["tala"]["gat"]["expectation_failures"]
    assert [f.split(":")[0] for f in failures] == ["all_on_matra", "no_onsets_in '0'"]
    # a label the tal does not have is a failure, not a vacuous pass
    typo = dataclasses.replace(demo, tala_checks=({**gat, "no_onsets_in": ["O"]},))
    rep = build.validation(typo, ir)
    assert not rep["passed"]
    assert "not a vibhag label" in rep["tala"]["gat"]["expectation_failures"][0]
    assert build.validation(dataclasses.replace(demo, tala_checks=(gat,)), ir)["passed"]


def _write_demo(tmp_path: Path, checks: str) -> Path:
    d = tmp_path / "99-probe"
    d.mkdir()
    toml = d / "demo.toml"
    toml.write_text(
        'number = 99\nslug = "probe"\ntitle = "probe"\nsource = "probe.msc"\n' + checks,
        encoding="utf-8",
    )
    return toml


@pytest.mark.parametrize(
    ("checks", "message"),
    [
        ('tala_checks = [{track = "t", tala = "jhaptal", sambeat = 36}]', "unknown key"),
        ('tala_checks = [{track = "t", tala = "jhaptal"}]', "missing required key.*sam_beat"),
        ('raga_checks = [{track = "t", rag = "bhimpalasi"}]', "unknown key"),
        (
            'tala_checks = [{track = "t", tala = "jhaptal", sam_beat = 0, all_on_matra = 1}]',
            "all_on_matra",
        ),
        (
            'tala_checks = [{track = "t", tala = "jhaptal", sam_beat = 0, no_onsets_in = "0"}]',
            "no_onsets_in",
        ),
        ('tala_checks = [{track = "t", tala = "jhaptal", sam_beat = true}]', "sam_beat"),
        ('tala_checks = [{track = "t", tala = "jhaptal", sam_beat = "36"}]', "sam_beat"),
        (
            'tala_checks = [{track = "t", tala = "jhaptal", sam_beat = 0, matra_beats = false}]',
            "matra_beats",
        ),
        ('tala_checks = [{track = 1, tala = "jhaptal", sam_beat = 0}]', "track"),
        ('tala_checks = [{track = "t", tala = 10, sam_beat = 0}]', "tala"),
        ('raga_checks = [{track = "t", raga = ["bhimpalasi"]}]', "raga"),
        (
            'tala_checks = [{track = "t", tala = "jhaptal", sam_beat = 0},'
            ' {track = "t", tala = "jhaptal", sam_beat = 10}]',
            "more than one check",
        ),
        ('tala_check = [{track = "t", tala = "jhaptal", sam_beat = 0}]', "unknown key.*tala_check"),
    ],
)
def test_check_keys_are_validated(tmp_path: Path, checks: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        build.load_demo(_write_demo(tmp_path, checks))


def test_valid_check_keys_load(tmp_path: Path) -> None:
    toml = _write_demo(
        tmp_path,
        'tala_checks = [{track = "t", tala = "jhaptal", sam_beat = 0, matra_beats = 0.5,'
        ' all_on_matra = true, no_onsets_in = ["0"]}]',
    )
    assert build.load_demo(toml).tala_checks[0]["no_onsets_in"] == ["0"]


def test_hybrid_electronics_carry_no_pitched_notes() -> None:
    from musicascript.ir.models import NoteEvent

    demo = _demo(12)
    ir = build.build_ir(demo)
    pitched = {t.id for t in ir.tracks if any(isinstance(e, NoteEvent) for e in t.events)}
    assert pitched == {"soprano", "alto", "tenor", "bass"}
    rep = _json(demo.path / "validation.json")["rulesets"]["common_practice.chorale"]
    assert rep["counts"]["hard"] == 0 and rep["counts"]["soft"] == 0


def test_vocal_scene_readme_matches_the_engine() -> None:
    """Demo 13's README says the engine has no vocal / formant synthesis; keep that true."""
    from musicascript.lang.stdlib import INSTRUMENT_KINDS

    words = ("voc", "voice", "formant", "sing")
    assert not [k for k in INSTRUMENT_KINDS if any(w in k for w in words)]
    readme = " ".join((_demo(13).path / "README.md").read_text(encoding="utf-8").split())
    assert "has no vocal, formant or text-to-singing synthesis" in readme
    for report in _json(_demo(13).path / "validation.json")["rulesets"].values():
        assert report["violations"] == []


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_committed_analysis_meets_claims(demo: Any) -> None:
    a = _json(demo.path / "analysis.json")
    assert a["sample_rate"] == 48000
    assert a["render"]["midi_used"] is False  # own DSP only
    assert build.check_claims(demo, build.build_ir(demo), a) == []
    readme = (demo.path / "README.md").read_text(encoding="utf-8")
    assert build.measured_block(a) in readme, "README numbers differ from analysis.json"


def test_index_lists_every_demo() -> None:
    text = (ROOT / "demos" / "README.md").read_text(encoding="utf-8")
    assert build.index_block(DEMOS) in text


@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_low_rate_render_meets_claims(demo: Any, tmp_path: Path) -> None:
    ir = build.build_ir(demo)
    a = build.measure(ir, tmp_path, sr=22050, min_free=300 * 2**20)
    assert not list(tmp_path.glob("*.wav"))
    assert build.check_claims(demo, ir, a) == []


def test_render_refuses_a_wav_dir_inside_the_repository() -> None:
    target = ROOT / "demos" / "wav-should-not-exist"
    with pytest.raises(RuntimeError, match="inside the repository"):
        build.measure(build.build_ir(DEMOS[0]), target, sr=22050)
    assert not target.exists()


@pytest.mark.local_only
@pytest.mark.parametrize("demo", DEMOS, ids=IDS)
def test_full_render_matches_committed_analysis(demo: Any, tmp_path: Path) -> None:
    ir = build.build_ir(demo)
    new = build.headline(build.measure(ir, tmp_path, sr=48000))
    old = build.headline(_json(demo.path / "analysis.json"))
    assert new["duration_s"] == pytest.approx(old["duration_s"], abs=1e-6)
    assert new["channels"] == old["channels"]
    for k in ("peak_dbfs", "true_peak_dbfs", "integrated_lufs"):
        assert new[k] == pytest.approx(old[k], abs=0.05), k
    assert new["onset_count"] == old["onset_count"]
