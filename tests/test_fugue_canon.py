"""MS-033 (#15): answers, countersubject search, episodes, expositions and canons."""

from __future__ import annotations

import itertools
import math
import runpy
import shutil
import sys
import time
from fractions import Fraction
from pathlib import Path

import pytest

from musicascript.ir.models import (
    DeviceDef,
    MusicIR,
    NoteEvent,
    Provenance,
    TempoSegment,
    Track,
    Tuning,
)
from musicascript.knowledge import load_catalog
from musicascript.knowledge.bindings import ANALYSIS_TOOLS, known_algorithms
from musicascript.knowledge.loader import builtin_pack_dir
from musicascript.theory import COMMON_PRACTICE_STYLES, RulesetScopeError, TheoryError, validate
from musicascript.theory import fugue as F
from musicascript.theory.counterpoint import SearchFailed, SearchLimitError, SearchLimits
from musicascript.theory.view import midi_name

ROOT = Path(__file__).resolve().parents[1]
PROFILES = builtin_pack_dir() / "profiles"

# Test subject (written for these tests): opens 5^ -> 1^, so the answer is tonal.
SUBJECT = F.make_line(
    [
        ("G4", 1),
        ("C5", 1),
        ("B4", 0.5),
        ("A4", 0.5),
        ("B4", 1),
        ("C5", 0.5),
        ("D5", 0.5),
        ("E5", 1),
        ("D5", 1),
        ("C5", 1),
    ]
)
MINOR_SUBJECT = F.make_line(
    [
        ("D4", 1),
        ("A4", 1),
        ("F4", 1),
        ("D4", 0.5),
        ("C#4", 0.5),
        ("D4", 1),
        ("E4", 1),
        ("F4", 1),
        ("E4", 0.5),
        ("D4", 0.5),
    ]
)


def names(line: F.Line) -> list[str | None]:
    return [None if t.pitch is None else midi_name(t.pitch) for t in line]


# ------------------------------------------------------------------ answers
def test_tonal_answer_exchanges_tonic_and_dominant_in_the_head() -> None:
    ans = F.answer(SUBJECT, "C major")
    assert ans.kind == "tonal" and ans.head == 2
    # G-C answered by C-G; the rest is transposed up a fifth (B -> F#, E -> B ...)
    assert names(ans.line) == ["C5", "G5", "F#5", "E5", "F#5", "G5", "A5", "B5", "A5", "G5"]
    assert [t.beats for t in ans.line] == [t.beats for t in SUBJECT]


def test_real_answer_is_an_exact_fifth_and_auto_picks_real_without_dominant_head() -> None:
    real = F.answer(SUBJECT, "C major", "real")
    assert real.kind == "real"
    assert [t.pitch for t in real.line] == [t.pitch + 7 for t in SUBJECT]  # type: ignore[operator]
    no_dominant = F.make_line([("C4", 1), ("D4", 1), ("E4", 1), ("C4", 1)])
    auto = F.answer(no_dominant, "C major")
    assert auto.kind == "real" and auto.head == 0
    assert names(auto.line) == ["G4", "A4", "B4", "G4"]


def test_tonal_answer_in_minor() -> None:
    ans = F.answer(MINOR_SUBJECT, "D minor")
    assert ans.kind == "tonal" and ans.head == 2
    assert names(ans.line)[:4] == ["A4", "D5", "C5", "A4"]  # D-A answered by A-D


def test_diatonic_shift_invert_and_sequence() -> None:
    c4, e4, g4 = 60, 64, 67
    assert F.diatonic_shift(c4, -4, "C major") == 53  # F3: a fifth below
    assert F.diatonic_shift(e4, 2, "C major") == g4
    assert F.diatonic_invert(e4, c4, "C major") == 57  # A3 mirrors E4 around C4
    assert F.diatonic_shift(68, 1, "A minor") == 69  # G#4 (harmonic-minor 7th) -> A4
    assert F.diatonic_shift(67, 1, "A minor") == 69  # natural G4 is the 7th degree too -> A4
    assert F.diatonic_shift(65, 1, "A minor") == 68  # F4 -> G#4 (harmonic-minor scale)
    assert F.diatonic_shift(61, 1, "C major") == 63  # C#4 keeps its alteration -> D#4
    frag = F.make_line([("E5", 0.5), ("D5", 0.5), ("C5", 1)])
    seq = F.sequence(frag, "C major", repeats=3, step=-1)
    assert names(seq) == ["E5", "D5", "C5", "D5", "C5", "B4", "C5", "B4", "A4"]


# ------------------------------------------------------------------ exposition (acceptance)
@pytest.fixture(scope="module")
def expo() -> F.FugueResult:
    return F.exposition(SUBJECT, "C major", seed=0)


def test_four_voice_exposition_passes_all_hard_constraints(expo: F.FugueResult) -> None:
    """Acceptance criterion of #15: a 4-voice exposition passes the hard rules of MS-031."""
    assert expo.passed, expo.report["violations"]
    assert expo.report["ruleset"] == "common_practice.chorale"
    assert expo.report["counts"]["hard"] == 0
    hard = [r["id"] for r in expo.report["rules"] if r["kind"] == "hard"]
    assert set(hard) == {
        "common_practice.chorale.parallel_fifths",
        "common_practice.chorale.parallel_octaves",
    }
    assert all(r["applied"] for r in expo.report["rules"])
    # independent re-validation of the IR, also with the basic ruleset
    ir = MusicIR.from_json(expo.ir.to_json())
    assert validate(ir, "common_practice.chorale")["passed"]
    assert validate(ir, "common_practice.basic")["passed"]
    assert [t.id for t in ir.tracks] == ["soprano", "alto", "tenor", "bass"]
    assert all(t.events for t in ir.tracks)
    assert expo.rests == ()


def test_exposition_entries_and_countersubject(expo: F.FugueResult) -> None:
    assert [(e.voice, e.kind) for e in expo.entries] == [
        ("alto", "subject"),
        ("soprano", "answer"),
        ("tenor", "subject"),
        ("bass", "answer"),
    ]
    spb = 60.0 / expo.ir.tempo[0].bpm
    for e in expo.entries:
        line = SUBJECT if e.kind == "subject" else expo.answer.line
        track = next(t for t in expo.ir.tracks if t.id == e.voice)
        got = [ev for ev in track.events if ev.params.get("role") == e.kind]  # type: ignore[union-attr]
        assert [round(ev.start / spb, 6) for ev in got][0] == float(e.start_beat)
        assert [ev.label for ev in got] == names(F._transpose(line, e.transposition))
    roles = {t.id: {ev.params.get("role") for ev in t.events} for t in expo.ir.tracks}  # type: ignore[union-attr]
    # the countersubject follows each entry in the voice that entered before
    assert {"countersubject" in roles[v] for v in ("alto", "soprano", "tenor")} == {True}
    assert "countersubject" not in roles["bass"]
    # the countersubject starts after the tonal head of the answer (a rest of 2 beats)
    assert expo.countersubject[0].pitch is None and expo.countersubject[0].beats == 2
    assert line_len(expo.countersubject) == line_len(SUBJECT)


def line_len(line: F.Line) -> Fraction:
    return F.line_beats(line)


def test_exposition_is_deterministic_and_seeded() -> None:
    a = F.exposition(SUBJECT, "C major", seed=3)
    b = F.exposition(SUBJECT, "C major", seed=3)
    assert a.ir.to_json() == b.ir.to_json()
    assert a.passed
    others = {F.exposition(SUBJECT, "C major", seed=s).ir.to_json() for s in range(4)}
    assert len(others) > 1  # the seed changes tie-breaking, hence the free voices


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_minor_tonal_exposition_with_episode_passes(seed: int) -> None:
    r = F.exposition(MINOR_SUBJECT, "D minor", seed=seed, episode_repeats=3)
    assert r.answer.kind == "tonal"
    assert r.passed, r.report["violations"]
    assert r.rests == ()
    lead = next(t for t in r.ir.tracks if t.id == r.entries[0].voice)
    episode = [ev.label for ev in lead.events if ev.params.get("role") == "episode"]  # type: ignore[union-attr]
    frag = F._fragment(MINOR_SUBJECT, F.line_beats(MINOR_SUBJECT) / 2)
    expected = F.sequence(F._transpose(frag, r.entries[0].transposition), "D minor", repeats=3)
    assert episode == names(expected)


def test_search_is_bounded_by_nodes_and_time() -> None:
    with pytest.raises(SearchLimitError, match="node cap"):
        F.exposition(SUBJECT, "C major", limits=SearchLimits(max_nodes=50))
    with pytest.raises(SearchLimitError, match="time limit"):
        F.exposition(SUBJECT, "C major", limits=SearchLimits(max_seconds=1e-6))
    for bad in ({"beam_width": 0}, {"max_nodes": 10**9}, {"max_seconds": 0}):
        with pytest.raises(TheoryError):
            SearchLimits(**bad)  # type: ignore[arg-type]


def test_bad_inputs_are_rejected() -> None:
    with pytest.raises(TheoryError):
        F.make_line([("C4", 0)])
    with pytest.raises(TheoryError):
        F.exposition(F.make_line([("C4", 1), (None, 1)]), "C major")
    with pytest.raises(TheoryError, match="grid"):
        F.exposition(F.make_line([("C4", Fraction(1, 16))]), "C major")
    with pytest.raises(TheoryError, match="entry_order"):
        F.exposition(SUBJECT, "C major", entry_order=("alto", "alto", "tenor", "bass"))


# ------------------------------------------------------------------ canon
def test_canon_search_passes_and_followers_are_strict_imitations() -> None:
    c = F.canon("C major", beats=12, voices=3, interval_steps=-4, lag_beats=2, seed=1)
    assert c.passed, c.report["violations"]
    lead, f1, f2 = c.ir.tracks
    assert lead.events[0].label == "C5"
    spb = 60.0 / c.ir.tempo[0].bpm
    for k, follower in ((1, f1), (2, f2)):
        expect = [midi_name(F.diatonic_shift(t.pitch, -4 * k, "C major")) for t in c.leader]  # type: ignore[arg-type]
        assert [e.label for e in follower.events] == expect
        assert follower.events[0].start == pytest.approx(2 * k * spb)


def test_canon_inversion_and_augmentation() -> None:
    leader = [("C4", 1), ("D4", 1), ("E4", 2)]
    c = F.canon_from_leader(
        leader, "C major", interval_steps=-7, lag_beats=1, inversion=True, augmentation=2
    )
    follower = c.ir.tracks[1]
    # inverted around C4 (C D E -> C B A), then an octave lower, durations doubled
    assert [e.label for e in follower.events] == ["C3", "B2", "A2"]
    spb = 60.0 / c.ir.tempo[0].bpm
    assert [round(e.dur / spb, 6) for e in follower.events] == [2.0, 2.0, 4.0]
    s = F.canon("A minor", beats=8, inversion=True, augmentation=2, seed=2)
    assert s.passed, s.report["violations"]


def test_canon_violations_are_reported_like_the_theory_engine() -> None:
    # leader C E G B, imitated an octave below after 2 beats: G4/C3 -> B4/E3 = parallel fifths
    c = F.canon_from_leader(
        [("C4", 1), ("E4", 1), ("G4", 1), ("B4", 1)],
        "C major",
        interval_steps=-7,
        lag_beats=2,
    )
    assert not c.passed
    v = next(
        v for v in c.report["violations"] if v["rule"] == "common_practice.chorale.parallel_fifths"
    )
    assert v["kind"] == "hard" and v["severity"] == "error"
    assert v["location"]["track"] == "soprano" and v["location"]["event_index"] == 3
    assert v["location"]["time"] == pytest.approx(3 * 60 / 72)
    assert "parallel fifths between 'soprano' and 'alto'" in v["reason"]
    assert v["fix_candidates"]


# ------------------------------------------------------------------ scope / bindings
@pytest.mark.parametrize("style", ["serialism", "medieval", "ars_nova", "spectral"])
def test_out_of_scope_styles_are_refused(style: str) -> None:
    with pytest.raises(RulesetScopeError):
        F.exposition(SUBJECT, "C major", style=style)
    with pytest.raises(RulesetScopeError):
        F.canon("C major", style=style)
    with pytest.raises(RulesetScopeError):
        F.answer(SUBJECT, "C major", style=style)
    with pytest.raises(RulesetScopeError):
        F.sequence(SUBJECT, "C major", style=style)


@pytest.mark.parametrize("tuning", ["edo19", "edo31", "ratios7"])
def test_out_of_scope_tunings_are_refused(tuning: str) -> None:
    with pytest.raises(RulesetScopeError):
        F.exposition(SUBJECT, "C major", tuning=tuning)
    with pytest.raises(RulesetScopeError):
        F.canon_from_leader([("C4", 1)], "C major", tuning=tuning)


@pytest.mark.parametrize("style", sorted(COMMON_PRACTICE_STYLES))
def test_in_scope_styles_are_accepted(style: str) -> None:
    assert F.answer(SUBJECT, "C major", style=style).kind == "tonal"


def test_subject_from_track_reads_back_and_gates_scope() -> None:
    c = F.canon_from_leader(list((t.pitch, t.beats) for t in SUBJECT), "C major")
    assert F.subject_from_track(c.ir, "soprano") == SUBJECT
    edo19 = c.ir.model_copy(update={"tuning": Tuning(kind="edo", reference_hz=440, divisions=19)})
    with pytest.raises(RulesetScopeError):
        F.subject_from_track(edo19, "soprano")
    serial = c.ir.model_copy(update={"meta": {**c.ir.meta, "style": "serial"}})
    with pytest.raises(RulesetScopeError):
        F.subject_from_track(serial, "soprano")


def test_tool_bindings_carry_the_tonal_scope() -> None:
    ids = {
        "theory.fugue.answer": F.answer,
        "theory.fugue.sequence": F.sequence,
        "theory.fugue.exposition": F.exposition,
        "theory.fugue.canon": F.canon,
        "theory.fugue.canon_from_leader": F.canon_from_leader,
    }
    for tool_id, func in ids.items():
        tool = ANALYSIS_TOOLS[tool_id]
        assert tool.func is func and tool_id in known_algorithms()
        assert tool.tunings == frozenset({"edo12"})
        assert tool.styles == COMMON_PRACTICE_STYLES


def test_bach_fugue_profile_binds_fugue_tools_without_errors() -> None:
    cat = load_catalog()
    assert not cat.errors, [i.message for i in cat.errors]
    prof = cat.profiles["composer.bach.fugue"].profile
    bound = {a.id for _, c in prof.claims() for a in c.algorithms}
    assert {"theory.fugue.answer", "theory.fugue.exposition", "theory.fugue.sequence"} <= bound


def _pack_with(tmp_path: Path, src_profile: str, edit: tuple[str, str]) -> Path:
    pack = tmp_path / "pack"
    (pack / "profiles").mkdir(parents=True)
    shutil.copy(builtin_pack_dir() / "sources.yaml", pack / "sources.yaml")
    text = (PROFILES / src_profile).read_text(encoding="utf-8")
    old_id = src_profile.removesuffix(".yaml")
    text = text.replace(f"id: {old_id}\n", "id: test.copy\n", 1)
    text = text.replace("parent: composer.bach\n", "", 1)
    assert edit[0] in text
    text = text.replace(edit[0], edit[1], 1)
    (pack / "profiles" / "p.yaml").write_text(text, encoding="utf-8")
    return pack


def test_loader_rejects_fugue_tools_for_19edo_scope(tmp_path: Path) -> None:
    pack = _pack_with(
        tmp_path, "composer.bach.fugue.yaml", ("  tunings: [edo12]\n", "  tunings: [edo19]\n")
    )
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    msgs = [i.message for i in cat.errors]
    assert any("12-EDO-only tool 'theory.fugue.exposition'" in m for m in msgs), msgs


def test_loader_rejects_fugue_tools_for_medieval_scope(tmp_path: Path) -> None:
    anchor = "      sources: [{id: SRC-FULLER-1992}]\n      status: established\n"
    pack = _pack_with(
        tmp_path,
        "composer.machaut.yaml",
        (
            anchor,
            anchor + "      algorithms: [{id: theory.fugue.exposition, status: implemented}]\n",
        ),
    )
    cat = load_catalog(builtin=False, plugins=False, paths=[pack])
    msgs = [i.message for i in cat.errors]
    assert any("'theory.fugue.exposition' is scoped to styles" in m for m in msgs), msgs


# ------------------------------------------------------------------ example
def test_example_script_writes_a_valid_ir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "fugue.ir.json"
    monkeypatch.setattr(sys, "argv", ["fugue_exposition.py", "-o", str(out)])
    with pytest.raises(SystemExit) as e:
        runpy.run_path(str(ROOT / "examples" / "fugue_exposition.py"), run_name="__main__")
    assert e.value.code == 0
    ir = MusicIR.from_json(out.read_text(encoding="utf-8"))
    assert validate(ir, "common_practice.chorale")["passed"]
    assert ir.meta["style"] == "baroque" and ir.meta["key"] == "C major"


# ------------------------------------------------------------------ review fixes (PR #84)
def test_countersubject_never_rests_beyond_the_tonal_head_for_any_entry_order() -> None:
    """Every SATB entry order either yields a passing exposition whose countersubject sounds
    throughout (after the tonal-head rest) or raises SearchFailed; never an all-rest line."""
    ok = 0
    for order in itertools.permutations(F.SATB):
        try:
            r = F.exposition(SUBJECT, "C major", entry_order=order)
        except SearchFailed as e:
            assert "no countersubject" in str(e) or "no pitch" in str(e)
            continue
        ok += 1
        assert r.passed, (order, r.report["violations"])
        head, *body = r.countersubject
        assert head.pitch is None and head.beats == 2
        assert body and all(t.pitch is not None for t in body), (order, r.countersubject)
        cs = next(x for x in r.search if x["line"] == "countersubject")
        assert cs["rest_notes"] == 0
        for x in r.search:
            if "rest_notes" in x and x["line"] != "countersubject":
                assert x["rest_notes"] <= x["notes"] // 4, (order, x)
    assert ok >= 8  # measured: 16 of 24 orders succeed for this subject


def test_limits_bound_the_whole_call_not_each_search() -> None:
    full = F.exposition(SUBJECT, "C major", seed=0)
    assert full.nodes > 0
    per_search = max(x.get("nodes", 0) for x in full.search)
    cap = (per_search + full.nodes) // 2  # above every single search, below the total
    assert per_search < cap < full.nodes
    with pytest.raises(SearchLimitError, match="node cap"):
        F.exposition(SUBJECT, "C major", seed=0, limits=SearchLimits(max_nodes=cap))
    ok = F.exposition(SUBJECT, "C major", seed=0, limits=SearchLimits(max_nodes=full.nodes))
    assert ok.nodes <= full.nodes


def test_time_limit_bounds_a_long_subject() -> None:
    long_subject = SUBJECT * 16  # 128 beats
    assert F.line_beats(long_subject) == 128
    t = time.monotonic()
    with pytest.raises(SearchLimitError, match="time limit"):
        F.exposition(
            long_subject,
            "C major",
            episode_repeats=2,
            limits=SearchLimits(max_seconds=0.3, max_nodes=5_000_000),
        )
    assert time.monotonic() - t < 2.0  # deadline 0.3 s + one clock-check interval + setup


@pytest.mark.parametrize(
    "kwargs",
    [
        {"bpm": 0},
        {"bpm": -5},
        {"bpm": math.nan},
        {"bpm": math.inf},
        {"bpm": True},
        {"bpm": 1001},
        {"seed": 1.5},
        {"seed": True},
        {"episode_repeats": 2, "episode_step": 10**6},
        {"episode_repeats": 1.5},
        {"voices": ("alto", "soprano", "tenor", "bass")},
        {"voices": ("soprano", "alto", "tenor", "baritone")},
    ],
)
def test_exposition_rejects_bad_arguments(kwargs: dict[str, object]) -> None:
    with pytest.raises(TheoryError):
        F.exposition(SUBJECT, "C major", **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"bpm": 0},
        {"beats": True},
        {"beats": 2.5},
        {"augmentation": 1.5},
        {"interval_steps": 10**6},
        {"voices": 5},
        {"inversion": "yes"},
        {"seed": "1"},
    ],
)
def test_canon_rejects_bad_arguments(kwargs: dict[str, object]) -> None:
    with pytest.raises(TheoryError):
        F.canon("C major", **kwargs)  # type: ignore[arg-type]


def test_bad_pitches_steps_and_limits_are_rejected() -> None:
    for pitch in (True, 128, -1, 2.5, "H4", "C10"):
        with pytest.raises(TheoryError):
            F.make_line([(pitch, 1)])  # type: ignore[list-item]
    assert F.make_line([(0, 1), (127, 1), ("G9", 1)])[2].pitch == 127
    with pytest.raises(TheoryError):
        F.sequence(SUBJECT, "C major", step=10**6)
    with pytest.raises(TheoryError):
        F.diatonic_shift(60, 10**6, "C major")
    for bad in (
        {"beam_width": 2.5},
        {"max_nodes": 1e5},
        {"max_nodes": True},
        {"max_seconds": math.nan},
    ):
        with pytest.raises(TheoryError):
            SearchLimits(**bad)  # type: ignore[arg-type]


def test_issue_85_shift_invert_and_sequence_stay_in_midi_range() -> None:
    with pytest.raises(TheoryError, match="MIDI range 0-127"):
        F.diatonic_shift(120, 70, "C major")  # used to return 240
    assert F.diatonic_shift(125, 1, "C major") == 127  # F9 -> G9: the top is fine
    with pytest.raises(TheoryError, match=r"pitch 128\)"):
        F.diatonic_shift(126, 1, "C major")  # F#9 -> G#9 = 128
    with pytest.raises(TheoryError, match=r"pitch -1\)"):
        F.diatonic_shift(0, -1, "C major")  # C-1 -> B-2
    for bad in (128, -1, True):
        with pytest.raises(TheoryError):
            F.diatonic_shift(bad, 0, "C major")
    assert F.diatonic_invert(127, 127, "C major") == 127
    with pytest.raises(TheoryError, match="MIDI range 0-127"):
        F.diatonic_invert(0, 120, "C major")
    with pytest.raises(TheoryError):
        F.diatonic_invert(60, 128, "C major")
    top = F.sequence(F.make_line([(125, 1)]), "C major", repeats=2, step=1)
    assert [t.pitch for t in top] == [125, 127]
    with pytest.raises(TheoryError, match=r"repeat 2 of 2.*pitch 128\)"):
        F.sequence(F.make_line([(126, 1)]), "C major", repeats=2, step=1)


def test_issue_85_episode_out_of_range_raises_theory_error() -> None:
    subject = [("C5", 1), ("D5", 1), ("E5", 1), ("C5", 1)]
    with pytest.raises(TheoryError, match="episode.*MIDI range 0-127"):
        F.exposition(subject, "C major", episode_repeats=8, episode_step=7)


def test_canon_from_leader_keeps_chromatic_notes_in_minor() -> None:
    # C minor: A natural and B natural (raised 6th/7th) stay raised an octave below
    c = F.canon_from_leader([("C4", 1), ("A4", 1), ("B4", 1)], "C minor", interval_steps=-7)
    assert [e.label for e in c.ir.tracks[1].events] == ["C3", "A3", "B3"]
    # and a natural-minor leader is imitated inside the natural-minor scale
    d = F.canon_from_leader([("C4", 1), ("Ab4", 1), ("Bb4", 1)], "C minor", interval_steps=-7)
    assert [e.label for e in d.ir.tracks[1].events] == ["C3", "Ab3", "Bb3"]


def test_tonal_answer_head_rule_is_pinned() -> None:
    """Modelling choice: only the opening run of 1^/5^ notes is mutated (here: just G)."""
    ans = F.answer(F.make_line([("G4", 1), ("A4", 1), ("B4", 1), ("C5", 1)]), "C major")
    assert ans.kind == "tonal" and ans.head == 1
    assert names(ans.line) == ["C5", "E5", "F#5", "G5"]


def test_subject_of_only_tonic_and_dominant_raises() -> None:
    only_1_5 = F.make_line([("C4", 1), ("G4", 1), ("C5", 1), ("G4", 1)])
    with pytest.raises(TheoryError, match="tonal head fills the whole subject"):
        F.exposition(only_1_5, "C major")
    assert F.exposition(only_1_5, "C major", answer_kind="real").passed


def _one_track_ir(events: list[NoteEvent], **meta: object) -> MusicIR:
    return MusicIR(
        title="t",
        duration=60,
        tempo=[TempoSegment(start_beat=0, start_time=0, bpm=60, bpm_end=60)],
        tuning=Tuning(kind="edo", reference_hz=440, divisions=12),
        instruments=[DeviceDef(id="i", kind="synth.sine")],
        tracks=[Track(id="v", instrument="i", events=events)],
        meta=meta,  # type: ignore[arg-type]
        provenance=Provenance(compiler="test", source_sha256=""),
    )


def test_subject_from_track_keeps_gaps_as_rests_and_refuses_off_grid_rhythm() -> None:
    hz = lambda m: 440.0 * 2 ** ((m - 69) / 12)  # noqa: E731
    ir = _one_track_ir(
        [
            NoteEvent(start=0.5, dur=1.0, freq=hz(60)),
            NoteEvent(start=2.0, dur=0.5, freq=hz(62)),
        ]
    )
    line = F.subject_from_track(ir, "v")
    assert [(t.pitch, t.beats) for t in line] == [
        (None, Fraction(1, 2)),
        (60, Fraction(1)),
        (None, Fraction(1, 2)),
        (62, Fraction(1, 2)),
    ]
    odd = _one_track_ir([NoteEvent(start=0.0, dur=0.3, freq=hz(60))])
    with pytest.raises(TheoryError, match="grid"):
        F.subject_from_track(odd, "v")
    medieval = _one_track_ir([NoteEvent(start=0.0, dur=1.0, freq=hz(60))], style="ars_nova")
    with pytest.raises(RulesetScopeError, match="reading a fugue subject"):
        F.subject_from_track(medieval, "v")
