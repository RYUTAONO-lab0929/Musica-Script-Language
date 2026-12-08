"""Common-practice (four-part chorale) rules and roman-numeral analysis (issue #13)."""

from __future__ import annotations

import pytest

from musicascript.ir.models import MusicIR
from musicascript.lang.compiler import compile_source
from musicascript.theory import (
    COMMON_PRACTICE_STYLES,
    Key,
    Rule,
    Ruleset,
    RulesetScopeError,
    TheoryError,
    Violation,
    analyze_harmony,
    get_ruleset,
    identify_chord,
    parse_key,
    roman_numeral,
    validate,
)
from musicascript.theory.view import ScoreView

CH = "common_practice.chorale"
VOICES = ("soprano", "alto", "tenor", "bass")


def piece(parts: str, meta: str = "", decl: str = "tempo 60") -> MusicIR:
    meta_block = f"meta {{ {meta} }}\n" if meta else ""
    src = f'piece "t" {{\n{meta_block}{decl}\ninstrument s = synth.sine()\n{parts}\n}}'
    return compile_source(src)[0]


def parts(**voices: list[str]) -> str:
    """One `part` per voice, each note one beat long (= 1 s at tempo 60)."""
    return "\n".join(
        f"part {name} on s {{ at 0b: seq [{', '.join(n + ':1b' for n in notes)}] }}"
        for name, notes in voices.items()
    )


def satb(*chords: str) -> str:
    """Chords as 'S A T B' strings, top voice first."""
    cols = [c.split() for c in chords]
    return parts(**{v: [c[i] for c in cols] for i, v in enumerate(VOICES)})


def found(rep: dict, rule: str) -> list[dict]:
    return [v for v in rep["violations"] if v["rule"] == f"{CH}.{rule}"]


# I - IV - V - I in C major, written to satisfy every rule of the ruleset.
CLEAN = satb("C5 E4 G3 C3", "C5 F4 A3 F3", "B4 D4 G3 G2", "C5 E4 G3 C3")


# ------------------------------------------------------------------ whole-ruleset baseline
def test_clean_progression_has_no_findings() -> None:
    rep = validate(piece(CLEAN, meta='key: "C major"'), CH)
    assert rep["passed"] is True
    assert rep["violations"] == []
    assert rep["ruleset"] == CH


def test_every_rule_is_tagged_common_practice_and_scoped() -> None:
    rs = get_ruleset(CH)
    assert rs.tunings == frozenset({"edo12"}) and rs.uses_12edo
    assert rs.styles == COMMON_PRACTICE_STYLES
    assert len(rs.rules) == 8
    for r in rs.rules:
        assert "common_practice" in r.scope
        assert r.scope == COMMON_PRACTICE_STYLES
    rep = validate(piece(CLEAN), CH)
    assert all(r["scope"] and "common_practice" in r["scope"] for r in rep["rules"])
    assert all(r["applied"] for r in rep["rules"])


# ------------------------------------------------------------------ scope: never fires elsewhere
@pytest.mark.parametrize("style", ["medieval", "serialism", "serial", "twelve-tone", "gamelan"])
def test_refused_for_non_common_practice_styles(style: str) -> None:
    ir = piece(satb("C5 F4 A3 F3", "D5 G4 B3 G3"), meta=f'style: "{style}"')
    with pytest.raises(RulesetScopeError, match="style"):
        validate(ir, CH)
    with pytest.raises(RulesetScopeError, match="style"):
        analyze_harmony(ir, key="C major")


@pytest.mark.parametrize(
    "decl",
    [
        "tempo 60 tuning edo(19)",
        "tempo 60 tuning edo(24)",
        "tempo 60 tuning ratios([1, 1.0667, 1.125, 1.2, 1.25, 1.3333, 1.40625, 1.5, 1.6, "
        "1.6667, 1.8, 1.875])",
    ],
)
def test_refused_for_non_12edo_tunings(decl: str) -> None:
    ir = piece(satb("C5 F4 A3 F3", "D5 G4 B3 G3"), decl=decl)
    with pytest.raises(RulesetScopeError):
        validate(ir, CH)
    with pytest.raises(RulesetScopeError):
        analyze_harmony(ir, key="C major")


def test_common_practice_style_tags_accepted_and_normalised() -> None:
    fifths = parts(up=["C5", "D5"], lo=["F4", "G4"])
    for style in ("baroque", "Common-Practice", "common practice", "tonal"):
        rep = validate(piece(fifths, meta=f'style: "{style}"'), CH)
        assert len(found(rep, "parallel_fifths")) == 1


def test_rule_level_scope_skips_rule_outside_its_tags() -> None:
    def always(view: ScoreView) -> list[Violation]:
        t = view.tracks[0]
        return [Violation("x.r", "hard", t.notes[0].location(), "always")]

    rs = Ruleset(
        name="x",
        description="",
        rules=(Rule("x.r", "x", "hard", "", always, scope=frozenset({"baroque"})),),
    )
    one = parts(a=["C4"])
    assert validate(piece(one, meta='style: "baroque"'), rs)["counts"]["hard"] == 1
    rep = validate(piece(one, meta='style: "romantic"'), rs)
    assert rep["counts"]["hard"] == 0 and rep["rules"][0]["applied"] is False


# ------------------------------------------------------------------ parallels
def test_parallel_fifths_and_octaves_hard() -> None:
    rep = validate(piece(parts(up=["C5", "D5"], lo=["F4", "G4"])), CH)
    (v,) = found(rep, "parallel_fifths")
    assert v["kind"] == "hard" and rep["passed"] is False
    assert v["location"]["track"] == "up" and v["location"]["time"] == pytest.approx(1.0)
    assert v["fix_candidates"] and "F4/C5 -> G4/D5" in v["reason"]
    rep = validate(piece(parts(up=["C5", "D5"], lo=["C4", "D4"])), CH)
    assert len(found(rep, "parallel_octaves")) == 1 and not found(rep, "parallel_fifths")


def test_parallels_negative_and_exception() -> None:
    # P5 -> M6 (similar motion) and P5 held (oblique): no parallels
    rep = validate(piece(parts(up=["C5", "E5", "E5"], lo=["F4", "G4", "A4"])), CH)
    assert not found(rep, "parallel_fifths") and not found(rep, "parallel_octaves")
    rep = validate(
        piece(
            parts(up=["C5", "D5"], lo=["F4", "G4"]),
            meta=f'allow: "{CH}.parallel_fifths"',
        ),
        CH,
    )
    assert rep["passed"] is True and rep["counts"]["excepted"] == 1


def test_contrary_parallels_soft_and_separate() -> None:
    # F4/C5 (P5) -> C4/G5 (P12) by contrary motion
    ir = piece(parts(up=["C5", "G5"], lo=["F4", "C4"]))
    rep = validate(ir, CH)
    (v,) = found(rep, "contrary_parallels")
    assert v["kind"] == "soft" and v["severity"] == "warning"
    assert "contrary motion" in v["reason"]
    assert rep["passed"] is True and not found(rep, "parallel_fifths")
    # octave -> double octave by contrary motion
    rep = validate(piece(parts(up=["C5", "G5"], lo=["C4", "G3"])), CH)
    assert len(found(rep, "contrary_parallels")) == 1
    # basic ruleset keeps ignoring it
    assert validate(ir, "common_practice.basic")["violations"] == []


def test_contrary_motion_into_imperfect_interval_is_fine() -> None:
    rep = validate(piece(parts(up=["C5", "D5"], lo=["F4", "F3"])), CH)  # P5 -> M13
    assert not found(rep, "contrary_parallels")


# ------------------------------------------------------------------ crossing
def test_voice_crossing_positive_and_negative() -> None:
    rep = validate(
        piece(parts(soprano=["C5", "E4", "C5"], alto=["E4", "G4", "E4"], bass=["C3", "C3", "C3"])),
        CH,
    )
    (v,) = found(rep, "voice_crossing")
    assert v["kind"] == "soft" and v["location"]["track"] == "soprano"
    assert v["location"]["time"] == pytest.approx(1.0)
    assert not found(validate(piece(CLEAN), CH), "voice_crossing")


# ------------------------------------------------------------------ spacing
def test_spacing_between_upper_voices() -> None:
    rep = validate(piece(satb("C6 E4 G3 C3")), CH)  # soprano-alto 20 semitones
    (v,) = found(rep, "spacing")
    assert v["kind"] == "soft" and v["location"]["track"] == "soprano"
    assert "20 semitones" in v["reason"]
    assert {r["track"] for r in v["related"]} == {"alto"}
    rep = validate(piece(satb("E5 C5 G4 C3")), CH)  # tenor-bass 19 semitones is allowed
    assert not found(rep, "spacing")
    rep = validate(piece(satb("C5 E4 C4 C3")), CH)  # exactly an octave is allowed
    assert not found(rep, "spacing")


def test_spacing_needs_three_voices() -> None:
    assert not found(validate(piece(parts(up=["C6"], lo=["C3"])), CH), "spacing")


# ------------------------------------------------------------------ overlap
def test_overlap_upper_voice_moves_below_previous_lower_note() -> None:
    rep = validate(piece(parts(up=["E4", "B3"], lo=["D4", "G3"])), CH)
    (v,) = found(rep, "overlap")
    assert v["kind"] == "soft" and v["location"]["track"] == "up"
    assert "below" in v["reason"] and not found(rep, "voice_crossing")


def test_overlap_lower_voice_moves_above_previous_upper_note() -> None:
    rep = validate(piece(parts(up=["C4", "G4"], lo=["A3", "D4"])), CH)
    (v,) = found(rep, "overlap")
    assert v["location"]["track"] == "lo" and "above" in v["reason"]


def test_no_overlap_in_normal_motion() -> None:
    assert not found(validate(piece(parts(up=["E4", "F4"], lo=["C4", "D4"])), CH), "overlap")
    assert not found(validate(piece(CLEAN), CH), "overlap")


# ------------------------------------------------------------------ leading tone
def test_leading_tone_in_soprano_must_rise() -> None:
    bad = satb("C5 E4 G3 C3", "B4 D4 G3 G2", "G4 E4 C4 C3")  # V -> I, B4 falls to G4
    rep = validate(piece(bad, meta='key: "C major"'), CH)
    (v,) = found(rep, "leading_tone")
    assert v["kind"] == "soft" and v["location"]["track"] == "soprano"
    assert v["location"]["time"] == pytest.approx(2.0)
    assert "V -> I" in v["reason"] and "C5" in v["fix_candidates"][0]
    assert not found(validate(piece(CLEAN, meta='key: "C major"'), CH), "leading_tone")


def test_leading_tone_in_bass_and_deceptive_cadence() -> None:
    # V6 -> I: bass B2 must rise to C3 (here it falls to G2 under a I64)
    bad = satb("D5 G4 D4 B2", "C5 G4 E4 G2")
    rep = validate(piece(bad, meta='key: "C major"'), CH)
    assert [v["location"]["track"] for v in found(rep, "leading_tone")] == ["bass"]
    ok = satb("D5 G4 D4 B2", "C5 G4 E4 C3")
    assert not found(validate(piece(ok, meta='key: "C major"'), CH), "leading_tone")
    # V -> vi (deceptive): soprano B4 must still rise; here it falls to A4
    dec = satb("B4 D4 G3 G2", "A4 E4 C4 A2")
    rep = validate(piece(dec, meta='key: "C major"'), CH)
    assert len(found(rep, "leading_tone")) == 1


def test_inner_voice_leading_tone_is_exempt() -> None:
    # V -> I with the leading tone B3 in the tenor falling to G3 (frustrated leading tone)
    ir = piece(satb("D5 G4 B3 G2", "C5 G4 G3 C3"), meta='key: "C major"')
    assert not found(validate(ir, CH), "leading_tone")


def test_leading_tone_minor_key_and_no_key() -> None:
    bad = satb("G#4 E4 B3 E3", "E4 C4 A3 A2")  # a minor, V -> i, G#4 falls to E4
    rep = validate(piece(bad, meta='key: "a minor"'), CH)
    assert len(found(rep, "leading_tone")) == 1
    good = satb("G#4 E4 B3 E3", "A4 E4 C4 A2")
    assert not found(validate(piece(good, meta='key: "a minor"'), CH), "leading_tone")
    # without meta.key the rule cannot know the leading tone and reports nothing
    assert not found(validate(piece(bad), CH), "leading_tone")


# ------------------------------------------------------------------ ranges
def test_conventional_voice_ranges() -> None:
    rep = validate(piece(satb("A5 E4 G3 C3", "C5 E4 G3 D2")), CH)
    vs = found(rep, "voice_range")
    assert {(v["location"]["track"], v["location"]["time"]) for v in vs} == {
        ("soprano", 0.0),
        ("bass", 1.0),
    }
    assert all(v["kind"] == "soft" for v in vs)
    assert "above" in vs[0]["reason"] or "above" in vs[1]["reason"]
    assert not found(validate(piece(CLEAN), CH), "voice_range")


def test_range_from_meta_voice_role_and_hz_override() -> None:
    # 'top' declared as alto: D5 is the top of the alto range, E5 is above it
    rep = validate(piece(parts(top=["D5", "E5"]), meta='voice_top: "alto"'), CH)
    (v,) = found(rep, "voice_range")
    assert v["location"]["event_index"] == 1 and "alto" in v["reason"]
    # an instrument range in Hz overrides the voice convention
    rep = validate(piece(parts(soprano=["C6"]), meta="range_soprano: [200hz, 1100hz]"), CH)
    assert not found(rep, "voice_range")
    rep = validate(piece(parts(soprano=["C4"]), meta="range_soprano: [300hz, 1100hz]"), CH)
    (v,) = found(rep, "voice_range")
    assert "below" in v["reason"] and "Hz" in v["reason"]
    # tracks with no declared voice/range are not range-checked
    assert not found(validate(piece(parts(flute=["C8"])), CH), "voice_range")


def test_range_bad_meta_rejected() -> None:
    with pytest.raises(TheoryError, match="voice_x"):
        validate(piece(parts(x=["C4"]), meta='voice_x: "mezzo"'), CH)


# ------------------------------------------------------------------ roman-numeral analysis
def romans(chords: str, key: str, *more: str) -> list[str | None]:
    return [h["roman"] for h in analyze_harmony(piece(satb(chords, *more)), key=key)]


def test_roman_major_cadence() -> None:
    assert romans("C5 E4 G3 C3", "C major") == ["I"]
    labels = analyze_harmony(piece(CLEAN, meta='key: "C major"'))
    assert [h["roman"] for h in labels] == ["I", "IV", "V", "I"]
    assert labels[2]["root"] == "G" and labels[2]["quality"] == "major"
    assert labels[0]["location"]["track"] == "bass"


def test_roman_minor_with_sevenths_and_inversions() -> None:
    # a minor: i - ii°6 - V7 - i ; then iv64 and V65
    r = romans(
        "A4 E4 C4 A2",
        "a minor",
        "B4 F4 D4 D3",
        "B4 G#4 D4 E3",
        "A4 E4 C4 A2",
        "A4 F4 D4 A2",
        "D5 E4 B3 G#2",
    )
    assert r == ["i", "ii°6", "V7", "i", "iv64", "V65"]


def test_roman_applied_and_chromatic_chords() -> None:
    # C major: I - V7/V (D F# A C) - V - I ; vii°7 ; bII6 (Neapolitan sixth)
    r = romans(
        "C5 E4 G3 C3",
        "C major",
        "C5 F#4 A3 D3",
        "B4 D4 G3 G2",
        "Ab4 F4 B3 D3",
        "Db5 F4 Ab3 F3",
    )
    assert r == ["I", "V7/V", "V", "vii°65", "bII6"]


def test_roman_unclassified_and_figures() -> None:
    c = Key(0, "major")
    assert identify_chord(frozenset({0, 2, 4}), 0, c) is None  # cluster
    assert identify_chord(frozenset({0}), 0, c) is None  # single pitch class
    ch = identify_chord(frozenset({7, 11, 2, 5}), 5, c)  # G7 with F in the bass
    assert ch is not None and roman_numeral(ch, c) == "V42"
    ch = identify_chord(frozenset({0, 4}), 4, c)  # incomplete I6 (no fifth)
    assert ch is not None and ch.missing == 1 and roman_numeral(ch, c) == "I6"
    ch = identify_chord(frozenset({0, 4, 7, 11}), 0, c)
    assert ch is not None and roman_numeral(ch, c) == "IM7"
    ch = identify_chord(frozenset({11, 2, 5, 9}), 11, c)
    assert ch is not None and roman_numeral(ch, c) == "viiø7"
    ch = identify_chord(frozenset({3, 7, 11}), 3, Key(0, "minor"))
    assert ch is not None and roman_numeral(ch, Key(0, "minor")) == "III+"


def test_parse_key() -> None:
    assert parse_key("C major") == Key(0, "major")
    assert parse_key("f# minor") == Key(6, "minor")
    assert parse_key("Bb") == Key(10, "major")
    assert parse_key("e") == Key(4, "minor")
    assert parse_key("Eb min").name == "Eb minor"
    for bad in ("H major", "", "C dorian", 3):
        with pytest.raises(TheoryError):
            parse_key(bad)


def test_analyze_harmony_needs_a_key() -> None:
    with pytest.raises(TheoryError, match="needs a key"):
        analyze_harmony(piece(CLEAN))


# ------------------------------------------------------------------ review fixes (PR #50)
@pytest.mark.parametrize(
    ("pcs", "bass", "expected"),
    [
        # F#-A-C-Eb in C major: vii°7/V in all inversions
        ({6, 9, 0, 3}, 6, "vii°7/V"),
        ({6, 9, 0, 3}, 9, "vii°65/V"),
        ({6, 9, 0, 3}, 0, "vii°43/V"),
        ({6, 9, 0, 3}, 3, "vii°42/V"),
        # C#-E-G-Bb in C major: vii°7/ii in all inversions
        ({1, 4, 7, 10}, 1, "vii°7/ii"),
        ({1, 4, 7, 10}, 4, "vii°65/ii"),
        ({1, 4, 7, 10}, 7, "vii°43/ii"),
        ({1, 4, 7, 10}, 10, "vii°42/ii"),
        # B-D-F-Ab stays the key's own vii°7
        ({11, 2, 5, 8}, 2, "vii°65"),
        ({6, 9, 0}, 6, "vii°/V"),
    ],
)
def test_applied_diminished_sevenths(pcs: set[int], bass: int, expected: str) -> None:
    c = Key(0, "major")
    ch = identify_chord(frozenset(pcs), bass, c)
    assert ch is not None and roman_numeral(ch, c) == expected


def test_minor_key_picardy_raised_sixth_and_augmented() -> None:
    cm = Key(0, "minor")

    def rn(pcs: set[int], bass: int) -> str | None:
        ch = identify_chord(frozenset(pcs), bass, cm)
        return None if ch is None else roman_numeral(ch, cm)

    assert rn({0, 4, 7}, 0) == "I"  # Picardy third
    assert rn({5, 9, 0}, 5) == "IV"  # melodic-minor IV (raised 6)
    assert rn({2, 5, 9}, 2) == "ii"  # melodic-minor ii
    assert rn({0, 4, 7, 10}, 0) == "V7/iv"  # with a seventh it is applied
    assert rn({3, 7, 11}, 7) == "III+6"


def test_microtonal_note_breaks_parallel_chain() -> None:
    # up: C5, D5+49c, D5 over lo: F4, G4, G4. Without the off-grid note this would read
    # F4/C5 -> G4/D5; the 49-cent note in between must not be bridged.
    ir = piece(parts(up=["C5", "D5+49c", "D5"], lo=["F4", "G4", "G4"]))
    for rs in (CH, "common_practice.basic"):
        rep = validate(ir, rs)
        assert rep["counts"]["hard"] == 0 and rep["counts"]["not_analysed"] == 1
    ir = piece(parts(up=["C5", "C5+40c", "D5"], lo=["F4", "F4", "G4"]))
    assert validate(ir, CH)["violations"] == []
    # control: the same line without the microtonal note is a real parallel
    ir = piece(parts(up=["C5", "D5", "D5"], lo=["F4", "G4", "G4"]))
    assert len(found(validate(ir, CH), "parallel_fifths")) == 1


def test_microtonal_note_breaks_overlap_chain() -> None:
    ir = piece(parts(up=["E4", "E4+45c", "B3"], lo=["D4", "D4", "G3"]))
    assert not found(validate(ir, CH), "overlap")
    control = piece(parts(up=["E4", "E4", "B3"], lo=["D4", "D4", "G3"]))
    assert len(found(validate(control, CH), "overlap")) == 1


def test_analysis_does_not_round_off_grid_notes() -> None:
    ir = piece(parts(s=["Bb4+45c", "C5"], a=["G4", "G4"], t=["E4", "E4"], b=["C3", "C3"]))
    labels = analyze_harmony(ir, key="C major")
    assert labels[0]["roman"] is None and labels[0]["quality"] is None
    assert [o["track"] for o in labels[0]["off_grid"]] == ["s"]
    assert labels[0]["off_grid"][0]["cents_from_12edo"] == pytest.approx(45.0)
    assert labels[1]["roman"] == "I" and labels[1]["off_grid"] == []


def test_leading_tone_into_applied_chord_not_flagged() -> None:
    # V -> V7/IV: B4 -> Bb4 is chromatic motion, not a failed resolution
    ir = piece(satb("B4 D4 G3 G2", "Bb4 E4 G3 C3"), meta='key: "C major"')
    assert analyze_harmony(ir)[1]["roman"] == "V7/IV"
    assert not found(validate(ir, CH), "leading_tone")


def test_leading_tone_outer_voice_is_global_extreme() -> None:
    # The soprano rests on the V chord: the alto is then the highest *sounding* voice but an
    # inner voice of the texture, so its frustrated leading tone is not reported.
    src = "part soprano on s { at 0b: seq [E5:1b]\nat 2b: seq [E5:1b] }\n" + parts(
        alto=["G4", "B4", "G4"], tenor=["C4", "D4", "C4"], bass=["C3", "G2", "C3"]
    )
    ir = piece(src, meta='key: "C major"')
    assert [h["roman"] for h in analyze_harmony(ir)] == ["I", "V", "I"]
    assert not found(validate(ir, CH), "leading_tone")


def test_scope_tags_normalised_at_construction() -> None:
    r = Rule("x.r", "x", "soft", "", lambda v: [], scope=frozenset({"Common-Practice"}))
    assert r.scope == frozenset({"common_practice"})
    rs = Ruleset(name="x", description="", rules=(r,), styles=frozenset({"Late Romantic"}))
    assert rs.styles == frozenset({"late_romantic"})
    rep = validate(piece(parts(a=["C4"]), meta='style: "late-romantic"'), rs)
    assert rep["rules"][0]["applied"] is False


def test_parse_key_mode_word_case_insensitive() -> None:
    assert parse_key("C Major") == Key(0, "major")
    assert parse_key("a MINOR") == Key(9, "minor")
    assert parse_key("Eb Min") == Key(3, "minor")


def test_no_duplicate_overlap_when_voices_cross() -> None:
    # 'up' drops to D4, below both lo's previous E4 (overlap) and its current G4 (crossing):
    # reported once, as a crossing
    rep = validate(piece(parts(up=["C5", "D4"], lo=["E4", "G4"], b=["C3", "C3"])), CH)
    assert len(found(rep, "voice_crossing")) == 1
    assert not found(rep, "overlap")
