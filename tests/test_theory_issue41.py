"""Theory engine follow-ups (issue #41): style tags, tuning reference label, off-grid notes."""

from __future__ import annotations

import pytest

from musicascript.agent.team import run_theory
from musicascript.ir.models import MusicIR, ParamValue
from musicascript.knowledge.bindings import ANALYSIS_TOOLS
from musicascript.lang.compiler import compile_source
from musicascript.theory import (
    RulesetScopeError,
    ScoreView,
    TheoryError,
    analyze_harmony,
    fugue,
    isorhythm_from_track,
    normalize_style,
    pitch_classes,
    style_in_scope,
    style_tags,
    validate,
)
from musicascript.theory.view import reference_midi

CP = "common_practice.basic"
P5 = f"{CP}.parallel_fifths"
FIFTHS = "part up on s { at 0b: seq [C5:1b, D5:1b] }\npart lo on s { at 0b: seq [F4:1b, G4:1b] }"


def piece(parts: str, meta: str = "", decl: str = "tempo 60") -> MusicIR:
    meta_block = f"meta {{ {meta} }}\n" if meta else ""
    src = f'piece "t" {{\n{meta_block}{decl}\ninstrument s = synth.sine()\n{parts}\n}}'
    return compile_source(src)[0]


def with_meta(ir: MusicIR, **meta: object) -> MusicIR:
    """`meta` values the IR schema cannot hold (string lists), as a Python caller passes them."""
    new: dict[str, ParamValue | object] = {**ir.meta, **meta}
    return ir.model_copy(update={"meta": new})


def violations(rep: dict, rule: str) -> list[dict]:
    return [v for v in rep["violations"] if v["rule"] == rule]


# ------------------------------------------------------------------ style tags


@pytest.mark.parametrize(
    "tag",
    [
        "common_practice",
        "Common Practice",
        "common-practice",
        "  COMMON  practice ",
        "common__practice",
    ],
)
def test_style_tag_case_space_and_separator_folding(tag: str) -> None:
    assert normalize_style(tag) == "common_practice"
    assert validate(piece(FIFTHS, meta=f'style: "{tag}"'), CP)["passed"] is False


def test_style_list_is_a_set_of_tags_not_a_stringified_list() -> None:
    assert style_tags(None) is None
    assert style_tags("Baroque") == {"baroque"}
    assert style_tags(["Baroque", "common practice"]) == {"baroque", "common_practice"}
    scope = frozenset({"baroque", "common_practice"})
    assert style_in_scope(None, scope) and style_in_scope(["baroque"], scope)
    assert not style_in_scope(["baroque", "serial"], scope)  # every tag must be covered
    assert not style_in_scope([], scope)

    base = piece(FIFTHS)
    for style in (["baroque"], ("Baroque", "Common Practice")):
        rep = validate(with_meta(base, style=style), CP)
        assert len(violations(rep, P5)) == 1, style
        assert all(r["applied"] for r in rep["rules"])
    with pytest.raises(RulesetScopeError, match="serial"):
        validate(with_meta(base, style=["baroque", "serial"]), CP)
    # the chorale rules carry their own `Rule.scope` and accept the list too
    rep = validate(with_meta(base, style=["baroque"]), "common_practice.chorale")
    assert all(r["applied"] for r in rep["rules"])


def test_empty_style_list_is_refused_with_a_hint() -> None:
    # The compiler keeps only numbers in meta lists, so `style: ["baroque"]` arrives as [].
    ir = piece(FIFTHS, meta='style: ["baroque"]')
    assert ir.meta["style"] == []
    with pytest.raises(RulesetScopeError, match='Pass the tag as a string, e.g. style: "baroque"'):
        validate(ir, CP)
    assert validate(ir, "generic.ranges")["passed"]  # unscoped rulesets are unaffected


def test_style_lists_in_analysis_and_construction_tools() -> None:
    chord = piece("part a on s { at 0b: seq [C4:1b] }\npart b on s { at 0b: seq [E4:1b] }")
    labels = analyze_harmony(with_meta(chord, style=["Classical"], key="C major"))
    assert labels[0]["roman"] == "I"
    with pytest.raises(RulesetScopeError):
        analyze_harmony(with_meta(chord, style=["classical", "medieval"], key="C major"))
    tenor = piece(
        "part t on s { at 0b: seq [D3:2b, F3:1b, G3:3b, A3:2b, D3:1b, F3:3b, G3:2b, A3:1b, D3:3b] }"
    )
    assert isorhythm_from_track(with_meta(tenor, style=["Ars Nova"]), "t")["talea_period"] == 3
    fugue.check_scope(["Baroque"])
    with pytest.raises(RulesetScopeError, match="was requested"):
        fugue.check_scope(["baroque", "twelve-tone"])
    subject = fugue.make_line([("C4", 1), ("G4", 1)])
    assert fugue.answer(subject, "C major", style=("baroque", "Classical")).kind == "tonal"


def test_analysis_tool_styles_are_normalised() -> None:
    for tool in ANALYSIS_TOOLS.values():
        if tool.styles is not None:
            assert tool.styles == {normalize_style(t) for t in tool.styles}, tool.id


# ------------------------------------------------------------------ tuning reference label

C4_HZ = 261.6255653005986


def relabel(ir: MusicIR, label: str, hz: float) -> MusicIR:
    """A hand-written IR whose reference pitch is named `label` (the notes keep their Hz)."""
    tuning = ir.tuning.model_copy(update={"reference_label": label, "reference_hz": hz})
    return ir.model_copy(update={"tuning": tuning})


def test_reference_label_places_reference_hz_on_the_grid() -> None:
    ir = piece(FIFTHS)
    for label, hz in (
        ("A4", 440.0),
        ("C4", C4_HZ),
        ("Bb3", 233.08188075904496),
        ("F#5", 739.9888454232688),
    ):
        view = ScoreView(relabel(ir, label, hz))
        assert [n.midi for n in view.track("up").notes] == [72, 74], label
        assert all(abs(n.cents) < 1e-6 for t in view.tracks for n in t.notes)
        (v,) = violations(validate(relabel(ir, label, hz), CP), P5)
        assert "F4/C5 -> G4/D5" in v["reason"], label


def test_reference_label_fixes_pitch_classes_in_harmony() -> None:
    ir = with_meta(
        piece("part a on s { at 0b: seq [D4:1b] }\npart b on s { at 0b: seq [F#4:1b, A4:1b] }"),
        key="D major",
    )
    # With the label ignored, C4 = 261.6 Hz would be read as A4 and D4 as B3 (a minor
    # third lower), so the D major triad would not be labelled I in D major.
    assert analyze_harmony(relabel(ir, "C4", C4_HZ))[0]["roman"] == "I"


def test_reference_label_in_voice_range_reason() -> None:
    ir = relabel(piece("part soprano on s { at 0b: seq [C6:1b] }"), "C4", C4_HZ)
    (v,) = violations(
        validate(ir, "common_practice.chorale"), "common_practice.chorale.voice_range"
    )
    assert "C6 (1046.50 Hz, C4 = 261.626 Hz)" in v["reason"]
    default = piece("part soprano on s { at 0b: seq [C6:1b] }")
    (v,) = violations(
        validate(default, "common_practice.chorale"), "common_practice.chorale.voice_range"
    )
    assert "A4 = 440 Hz" in v["reason"]


def test_lower_case_reference_label() -> None:
    ir = relabel(piece(FIFTHS), "a4", 440.0)
    view = ScoreView(ir)
    assert view.reference_problem is None
    assert [n.midi for n in view.track("up").notes] == [72, 74]
    rep = validate(ir, "generic.ranges")
    assert rep["passed"] and "diagnostics" not in rep
    assert "diagnostics" not in validate(relabel(piece(FIFTHS), "c4", C4_HZ), CP)


@pytest.mark.parametrize("label", ["", "A", "A10", "concert A"])
def test_unparsable_reference_label_does_not_stop_analysis(label: str) -> None:
    ir = relabel(piece(FIFTHS), label, 440.0)
    view = ScoreView(ir)  # never raises: steps assume reference_hz is A4
    assert [n.midi for n in view.track("up").notes] == [72, 74]
    assert view.reference_problem is not None
    rep = validate(ir, "generic.ranges")
    assert rep["passed"] and "diagnostics" not in rep  # tuning-neutral: label irrelevant
    rep = validate(ir, CP)
    assert len(violations(rep, P5)) == 1
    (d,) = rep["diagnostics"]
    assert d["severity"] == "info" and "is not a note name" in d["reason"]
    # the agent's theory step keeps its full report instead of an error
    team = run_theory(ir, "common_practice.chorale")
    assert "error" not in team and team["ruleset"] == "common_practice.chorale"
    assert team["diagnostics"] == rep["diagnostics"]
    # APIs whose result *is* pitch classes refuse to guess
    with pytest.raises(TheoryError, match="not a note name"):
        pitch_classes(ir, "up")
    with pytest.raises(TheoryError, match="not a note name"):
        analyze_harmony(with_meta(ir, key="C major"))


def test_reference_label_on_other_tunings() -> None:
    ir19 = relabel(piece(FIFTHS, decl="tempo 60 tuning edo(19)"), "concert A", 440.0)
    assert reference_midi(ir19.tuning) == 69
    assert ScoreView(ir19).reference_problem is None  # no 12-EDO names derived there
    assert validate(ir19, "generic.ranges")["passed"]
    c4 = relabel(piece(FIFTHS, decl="tempo 60 tuning edo(19)"), "C4", C4_HZ)
    assert reference_midi(c4.tuning) == 60  # a parsable label is read on any tuning


# ------------------------------------------------------------------ off-grid notes between grid notes

ROW_META = 'style: "twelve-tone", row: [4, 5, 7, 1, 6, 3, 8, 2, 11, 0, 9, 10]'
P4 = "E4:1b, F4:1b, G4:1b, Db4:1b, Gb4:1b, Eb4:1b, Ab4:1b, D4:1b, B4:1b, C4:1b, A4:1b, Bb4:1b"
SERIAL = "serial.twelve_tone"


def row_report(notes: str) -> dict:
    return validate(piece(f"part a on s {{ at 0b: seq [{notes}] }}", meta=ROW_META), SERIAL)


def test_serial_off_grid_note_may_stand_for_a_row_member() -> None:
    # Ab4 played a quarter tone sharp: an inflected row member. Before #41 it was dropped
    # and D4 was compared with Eb4 as the next row note, giving a false violation.
    rep = row_report(P4.replace("Ab4:1b", "Ab4+45c:1b", 1) + ", " + P4)
    assert rep["violations"] == [] and rep["counts"]["not_analysed"] == 1


def test_serial_off_grid_extra_note_is_skipped() -> None:
    rep = row_report(P4.replace("Ab4:1b", "Ab4:1b, C5+40c:1b", 1))
    assert rep["violations"] == [] and rep["counts"]["not_analysed"] == 1
    rep = row_report("C5+40c:1b, " + P4)  # also at the start of the line
    assert rep["violations"] == []


def test_serial_repeated_note_across_an_off_grid_note() -> None:
    # G4, G4+30c, G4 is one repeated G (as before #41), not a deviation
    notes = P4.split(", ")
    notes[2] = "G4:1b, G4+30c:1b, G4:1b"
    rep = row_report(", ".join(notes))
    assert rep["violations"] == [] and rep["counts"]["not_analysed"] == 1


def test_serial_off_grid_note_stands_only_for_neighbouring_pitch_classes() -> None:
    notes = P4.split(", ")
    for inflected in ("Ab4+45c:1b", "G4+55c:1b"):  # between G and Ab / between G and Ab
        notes_ok = [*notes[:6], inflected, *notes[7:]]
        assert row_report(", ".join(notes_ok))["violations"] == [], inflected
    # C4+45c lies between C and C#: it cannot be the row's Ab, so D4 after Eb4 is reported
    bad = [*notes[:6], "C4+45c:1b", *notes[7:]]
    (v,) = row_report(", ".join(bad))["violations"]
    assert v["location"]["event_index"] == 7


def test_serial_off_grid_note_does_not_hide_a_wrong_note() -> None:
    notes = P4.split(", ")
    notes[6] = "Ab4+45c:1b"  # inflected 7th member
    notes[7] = "Gb4:1b"  # wrong 8th member (D4 expected)
    rep = row_report(", ".join(notes))
    (v,) = rep["violations"]
    assert v["location"]["event_index"] == 7 and "P4" in v["reason"]


def test_voice_leading_chains_break_at_off_grid_notes() -> None:
    # Bridging the off-grid Eb5+49c would compare C5/F4 -> D5/G4: parallel fifths. The 12-EDO
    # rules cannot say how the voices moved through the microtone, so nothing is compared.
    ir = piece(
        "part up on s { at 0b: seq [C5:1b, Eb5+49c:1b, D5:1b] }\n"
        "part lo on s { at 0b: seq [F4:1b, Ab4:1b, G4:1b] }"
    )
    for ruleset in (CP, "common_practice.chorale"):
        rep = validate(ir, ruleset)
        assert not [v for v in rep["violations"] if "parallel" in v["rule"]], ruleset
        assert rep["counts"]["not_analysed"] == 1
    # the same notes without the microtone: the fifths are flagged
    plain = piece(
        "part up on s { at 0b: seq [C5:1b, rest:1b, D5:1b] }\n"
        "part lo on s { at 0b: seq [F4:1b, Ab4:1b, G4:1b] }"
    )
    assert len(violations(validate(plain, CP), P5)) == 1


def test_tuning_neutral_leaps_include_off_grid_notes() -> None:
    ir = piece("part a on s { at 0b: seq [C3:1b, C6+49c:1b, C3:1b] }")
    rep = validate(ir, "generic.ranges")
    assert len(violations(rep, "generic.ranges.extreme_leap")) == 2
    assert rep["not_analysed"] == []  # generic.ranges is not a 12-EDO ruleset
