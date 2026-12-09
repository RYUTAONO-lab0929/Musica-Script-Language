"""Post-tonal and non-12 tools (MS-032, #14): rows, pc sets, modes, isorhythm, rhythm, tuning.

Reference values are standard textbook facts (Forte 1973 names and prime forms; the Rahn
prime forms of the six classes where the algorithms differ, as printed in Rahn-convention
textbooks; well-known rows by Schoenberg, Berg and Webern; just-intonation cents values).
"""

import random
from fractions import Fraction
from itertools import combinations

import pytest

from musicascript.ir.models import MusicIR
from musicascript.lang.compiler import compile_source
from musicascript.theory import (
    OffGridError,
    RulesetScopeError,
    TheoryError,
    get_ruleset,
    isorhythm_from_track,
    pitch_classes,
    validate,
)
from musicascript.theory.modes import Scale, diatonic_mode, diatonic_mode_name, step_pattern
from musicascript.theory.pcset import (
    FORTE_PRIME_FORMS,
    as_pc,
    complement,
    forte_number,
    forte_prime_form,
    icv_string,
    interval_class_vector,
    invert,
    normal_form,
    prime_form,
    transpose,
    z_partner,
)
from musicascript.theory.rhythm import (
    IsoEvent,
    TaleaPeriod,
    added_value,
    augment,
    detect_isorhythm,
    diminish,
    is_nonretrogradable,
    isorhythm,
    retrograde,
    rotate,
    smallest_period,
    talea_period,
)
from musicascript.theory.serial import (
    RowError,
    identify_row_form,
    relative_label,
    row_form,
    row_forms,
    row_matrix,
    validate_row,
)
from musicascript.tuning.intervals import (
    cents_to_ratio,
    nearest_edo_step,
    octave_reduce,
    odd_limit,
    prime_limit,
    ratio_to_cents,
    reduce_ratio,
    stack,
)

F = Fraction


def pcs(text: str) -> tuple[int, ...]:
    return tuple("0123456789TE".index(c) for c in text)


# ------------------------------------------------------------------ pitch-class sets


@pytest.mark.parametrize(
    ("name", "prime", "icv"),
    [
        ("3-11", "037", "001110"),  # major / minor triad
        ("3-12", "048", "000300"),  # augmented triad
        ("3-10", "036", "002001"),  # diminished triad
        ("4-Z15", "0146", "111111"),  # all-interval tetrachords
        ("4-Z29", "0137", "111111"),
        ("4-27", "0258", "012111"),  # dominant / half-diminished seventh
        ("4-28", "0369", "004002"),  # diminished seventh
        ("6-1", "012345", "543210"),
        ("6-20", "014589", "303630"),  # hexatonic collection
        ("6-35", "02468T", "060603"),  # whole-tone collection
        ("7-35", "013568T", "254361"),  # diatonic collection
        ("8-28", "0134679T", "448444"),  # octatonic collection
    ],
)
def test_forte_textbook_values(name: str, prime: str, icv: str) -> None:
    assert forte_prime_form(name) == pcs(prime)
    assert forte_number(pcs(prime)) == name
    assert icv_string(interval_class_vector(pcs(prime))) == f"<{icv}>"


def test_forte_number_of_real_chords_any_order_or_transposition() -> None:
    assert forte_number([7, 11, 2]) == "3-11"  # G major
    assert forte_number([9, 0, 4]) == "3-11"  # A minor: same class (inversion)
    assert forte_number([7, 11, 2, 5]) == "4-27"  # G7
    assert forte_number([0, 2, 4, 5, 7, 9, 11]) == "7-35"  # C major scale
    assert forte_number([5, 11, 3, 8]) == "4-27"  # "Tristan chord" F B D# G#
    assert forte_number([0, 4, 8, 11]) == "4-19"  # C E G# B: 0148
    assert forte_prime_form("4-15") == forte_prime_form("4-Z15")
    with pytest.raises(TheoryError):
        forte_prime_form("4-99")


def test_forte_table_partitions_every_set_class() -> None:
    every = {prime_form(c) for k in range(13) for c in combinations(range(12), k)}
    assert len(every) == 224
    assert set(FORTE_PRIME_FORMS.values()) == every
    assert len(FORTE_PRIME_FORMS) == 224
    counts = {k: sum(1 for p in FORTE_PRIME_FORMS.values() if len(p) == k) for k in range(13)}
    assert counts == {
        0: 1, 1: 1, 2: 6, 3: 12, 4: 29, 5: 38, 6: 50, 7: 38, 8: 29, 9: 12, 10: 6, 11: 1, 12: 1,
    }  # fmt: skip


def test_forte_table_prime_forms_are_forte_prime_forms_and_z_labels_are_exact() -> None:
    for name, pf in FORTE_PRIME_FORMS.items():
        assert prime_form(pf) == pf, name
        has_partner = z_partner(pf) is not None
        assert has_partner == ("Z" in name), name


def test_complements_and_z_pairs_follow_forte_numbering() -> None:
    for name, pf in FORTE_PRIME_FORMS.items():
        card, rest = name.split("-")
        if int(card) in (6, 0, 12):
            continue
        assert forte_number(complement(pf)) == f"{12 - int(card)}-{rest}"
    # Hexachords: a Z hexachord's complement is its Z partner; others are self-complementary.
    assert forte_number(complement(forte_prime_form("6-Z44"))) == "6-Z19"
    assert z_partner(forte_prime_form("6-Z3")) == "6-Z36"
    assert forte_number(complement(forte_prime_form("6-20"))) == "6-20"
    assert z_partner(forte_prime_form("4-Z15")) == "4-Z29"


# Prime forms where Forte's and Rahn's algorithms disagree (Rahn values as printed in
# Rahn-convention textbooks, e.g. 5-20 (01568), 6-31 (014579)).
FORTE_VS_RAHN = {
    "5-20": ("01378", "01568"),
    "6-Z29": ("013689", "023679"),
    "6-31": ("013589", "014579"),
    "7-Z18": ("0123589", "0145679"),
    "7-20": ("0124789", "0125679"),
    "8-26": ("0124579T", "0134578T"),
}


@pytest.mark.parametrize(("name", "forms"), sorted(FORTE_VS_RAHN.items()))
def test_forte_and_rahn_prime_forms_on_the_differing_classes(
    name: str, forms: tuple[str, str]
) -> None:
    forte, rahn = (pcs(f) for f in forms)
    for member in (forte, rahn, transpose(rahn, 5), invert(forte, 3)):
        assert prime_form(member) == forte
        assert prime_form(member, algorithm="rahn") == rahn
        assert forte_number(member) == name


def test_forte_and_rahn_agree_everywhere_else() -> None:
    differing = {
        forte_number(p) for p in FORTE_PRIME_FORMS.values() if prime_form(p, algorithm="rahn") != p
    }
    assert differing == set(FORTE_VS_RAHN)


def test_normal_form_tie_breaks() -> None:
    assert normal_form([7, 0, 4]) == (0, 4, 7)
    assert normal_form([4, 7, 0, 10]) == (4, 7, 10, 0)  # C7 → E G Bb C
    # 5-20: Forte packs to the left, Rahn from the right.
    assert normal_form([0, 1, 5, 6, 8]) == (5, 6, 8, 0, 1)
    assert normal_form([0, 1, 5, 6, 8], algorithm="rahn") == (0, 1, 5, 6, 8)
    # transpositionally symmetric set: lowest first pc
    assert normal_form([3, 6, 9, 0]) == (0, 3, 6, 9)
    assert normal_form([]) == () and prime_form([]) == ()
    with pytest.raises(TheoryError, match="algorithm"):
        normal_form([0, 1], algorithm="bogus")  # type: ignore[arg-type]


def test_other_moduli_for_non_12_edo() -> None:
    # 19-EDO major triad (0, 6, 11) and its inversion share a prime form in modulus 19.
    assert prime_form([0, 6, 11], modulus=19) == prime_form([0, 5, 11], modulus=19)
    assert interval_class_vector([0, 6, 11], modulus=19) == (0, 0, 0, 0, 1, 1, 0, 1, 0)
    assert len(interval_class_vector([0], modulus=24)) == 12


def test_off_grid_pitch_classes_are_refused_not_rounded() -> None:
    assert as_pc(13) == 1 and as_pc(7.0) == 7
    with pytest.raises(OffGridError):
        prime_form([0, 4, 7.5])
    with pytest.raises(OffGridError):
        forte_number([60, 63.5, 67])
    with pytest.raises(TheoryError):
        as_pc(True)
    with pytest.raises(TheoryError):
        as_pc("C")


# ------------------------------------------------------------------ twelve-tone rows

SCHOENBERG_OP25 = [4, 5, 7, 1, 6, 3, 8, 2, 11, 0, 9, 10]  # E F G Db Gb Eb Ab D B C A Bb
BERG_VIOLIN_CONCERTO = [7, 10, 2, 6, 9, 0, 4, 8, 11, 1, 3, 5]  # G Bb D F# A C E G# B C# Eb F
WEBERN_OP21 = [9, 6, 7, 8, 4, 5, 11, 10, 2, 1, 0, 3]  # A F# G Ab E F B Bb D C# C Eb
WEBERN_OP24 = [11, 10, 2, 3, 7, 6, 8, 4, 5, 0, 1, 9]  # B Bb D Eb G F# Ab E F C C# A


def test_row_validation() -> None:
    assert validate_row(SCHOENBERG_OP25) == tuple(SCHOENBERG_OP25)
    with pytest.raises(RowError, match=r"repeated \[4\], missing \[10\]"):
        validate_row([4, 5, 7, 1, 6, 3, 8, 2, 11, 0, 9, 4])
    with pytest.raises(RowError):
        validate_row(SCHOENBERG_OP25[:11])
    with pytest.raises(OffGridError):
        validate_row([0.5, *range(1, 12)])


def test_row_forms_label_convention_is_by_pitch_class() -> None:
    # The given row starts on E, so it is P4 (labels name the first pc; R/RI the last).
    assert identify_row_form(SCHOENBERG_OP25, SCHOENBERG_OP25) == ["P4"]
    assert row_form(SCHOENBERG_OP25, "P0") == (0, 1, 3, 9, 2, 11, 4, 10, 7, 8, 5, 6)
    assert row_form(SCHOENBERG_OP25, "I4") == (4, 3, 1, 7, 2, 5, 0, 6, 9, 8, 11, 10)
    assert row_form(SCHOENBERG_OP25, "R4") == tuple(reversed(SCHOENBERG_OP25))
    assert row_form(SCHOENBERG_OP25, "RI4") == (10, 11, 8, 9, 6, 0, 5, 2, 7, 1, 3, 4)
    assert relative_label("P4", SCHOENBERG_OP25) == "P0"
    assert relative_label("RI6", SCHOENBERG_OP25) == "RI2"
    assert len(row_forms(SCHOENBERG_OP25)) == 48
    with pytest.raises(TheoryError):
        row_form(SCHOENBERG_OP25, "X3")
    with pytest.raises(TheoryError):
        row_form(SCHOENBERG_OP25, "P12")


def test_row_matrix() -> None:
    m = row_matrix(SCHOENBERG_OP25)
    assert m[0] == tuple(SCHOENBERG_OP25)
    assert tuple(r[0] for r in m) == row_form(SCHOENBERG_OP25, "I4")
    for line in m:
        assert sorted(line) == list(range(12))
        assert identify_row_form(line, SCHOENBERG_OP25) == [f"P{line[0]}"]
        assert identify_row_form(line[::-1], SCHOENBERG_OP25) == [f"R{line[0]}"]
    for j in range(12):
        col = tuple(r[j] for r in m)
        assert identify_row_form(col, SCHOENBERG_OP25) == [f"I{col[0]}"]
    # main diagonal of a matrix built on the given row is constant
    assert {m[i][i] for i in range(12)} == {4}


def test_symmetric_row_has_several_labels() -> None:
    # Webern Op. 21: the row's retrograde is a transposition of the row itself.
    assert identify_row_form(WEBERN_OP21, WEBERN_OP21) == ["P9", "R3"]
    assert identify_row_form(WEBERN_OP21[::-1], WEBERN_OP21) == ["P3", "R9"]


def test_famous_rows_set_content() -> None:
    # Webern Op. 24: four trichords, each of class 3-3 (014).
    tri = [WEBERN_OP24[i : i + 3] for i in range(0, 12, 3)]
    assert [forte_number(t) for t in tri] == ["3-3"] * 4
    # Berg Violin Concerto: stacked thirds (four triads 3-11) then a whole-tone tetrachord.
    b = BERG_VIOLIN_CONCERTO
    assert [forte_number(b[i : i + 3]) for i in (0, 2, 4, 6)] == ["3-11"] * 4
    assert forte_number(b[8:]) == "4-21"  # 0246


def test_identify_non_row_sequence() -> None:
    assert identify_row_form(list(range(12)), SCHOENBERG_OP25) == []


# ------------------------------------------------------------------ modes

MAJOR_12 = Scale.edo(12, [0, 2, 4, 5, 7, 9, 11])


def test_diatonic_mode_names_in_12_edo() -> None:
    names = [diatonic_mode_name(m) for m in MAJOR_12.modes()]
    assert names == ["ionian", "dorian", "phrygian", "lydian", "mixolydian", "aeolian", "locrian"]
    assert MAJOR_12.mode(1).degrees == (0, 2, 3, 5, 7, 9, 10)  # Dorian
    assert MAJOR_12.mode(5).degrees == (0, 2, 3, 5, 7, 8, 10)  # Aeolian
    assert MAJOR_12.mode(-1) == MAJOR_12.mode(6)
    assert diatonic_mode("phrygian").degrees == (0, 1, 3, 5, 7, 8, 10)
    assert diatonic_mode_name(Scale.edo(12, [0, 2, 3, 5, 7, 8, 11])) is None  # harmonic minor
    assert diatonic_mode_name(Scale.edo(12, [0, 2, 4, 7, 9])) is None  # pentatonic


def test_modes_in_other_edos() -> None:
    lydian_19 = diatonic_mode("lydian", edo=19, large=3, small=2)
    assert lydian_19.degrees == (0, 3, 6, 9, 11, 14, 17)
    assert diatonic_mode_name(lydian_19) == "lydian"
    dorian_31 = diatonic_mode("dorian", edo=31, large=5, small=3)
    assert diatonic_mode_name(dorian_31) == "dorian"
    with pytest.raises(TheoryError):
        diatonic_mode("ionian", edo=12, large=3, small=1)
    # a non-diatonic 7-note scale in 22-EDO has no diatonic name
    assert diatonic_mode_name(Scale.edo(22, [0, 3, 6, 9, 13, 16, 19])) is None
    # rotations of an arbitrary 9-EDO scale
    s = Scale.edo(9, [0, 2, 3, 5, 7])
    assert s.steps() == (2, 1, 2, 2, 2)
    assert s.mode(2).degrees == (0, 2, 4, 6, 8)


def test_pythagorean_ratio_modes_are_exact() -> None:
    pyth = Scale.from_ratios([1, F(9, 8), F(81, 64), F(4, 3), F(3, 2), F(27, 16), F(243, 128)])
    assert diatonic_mode_name(pyth) == "ionian"
    aeolian = pyth.mode(5)
    assert aeolian.degrees == (1, F(9, 8), F(32, 27), F(4, 3), F(3, 2), F(128, 81), F(16, 9))
    assert diatonic_mode_name(aeolian) == "aeolian"
    assert pyth.steps().count(F(256, 243)) == 2
    assert pyth.contains(F(81, 64)) and not pyth.contains(F(5, 4))
    assert pyth.contains(F(3, 1), tonic=F(2, 1))  # octave-equivalent: 3/2 above 2
    # just major scale: steps 9/8, 10/9, 16/15 — three sizes, so no diatonic (5L 2s) name
    just = Scale.from_ratios([1, F(9, 8), F(5, 4), F(4, 3), F(3, 2), F(5, 3), F(15, 8)])
    assert diatonic_mode_name(just) is None
    assert step_pattern([200, 200, 100]) == "LLs"


def test_scale_membership_and_off_grid_refusal() -> None:
    assert MAJOR_12.mode(1).contains(5, tonic=2)  # F in D dorian
    assert not MAJOR_12.mode(1).contains(6, tonic=2)
    with pytest.raises(OffGridError):
        MAJOR_12.contains(4.5)
    cents = Scale.from_cents([0, 203.9, 386.3, 498.0, 702.0, 884.4, 1088.3])
    assert cents.contains(386.0) and not cents.contains(400.0)
    assert cents.contains(386.0 + 1200.0)


def test_scale_from_ir_tuning() -> None:
    ir = compile_source(
        'piece "t" {\ntempo 60 tuning edo(19)\ninstrument s = synth.sine()\n'
        "part a on s { at 0b: seq [C4:1b] }\n}"
    )[0]
    assert len(Scale.from_tuning(ir.tuning)) == 19


# ------------------------------------------------------------------ rhythm


def test_rhythmic_transforms() -> None:
    r = [1, F(1, 2), F(1, 2), 2]
    assert augment(r, 2) == [2, 1, 1, 4]
    assert diminish(r, 2) == [F(1, 2), F(1, 4), F(1, 4), 1]
    assert diminish(["3/8", 0.75], 3) == [F(1, 8), F(1, 4)]
    assert retrograde(r) == [2, F(1, 2), F(1, 2), 1]
    assert rotate(r, 1) == [F(1, 2), F(1, 2), 2, 1]
    assert rotate(r, -1) == [2, 1, F(1, 2), F(1, 2)]
    with pytest.raises(TheoryError):
        augment([1, 0], 2)
    with pytest.raises(TheoryError):
        augment([1], -1)


def test_nonretrogradable_and_added_value() -> None:
    assert is_nonretrogradable([3, 5, 8, 5, 3])
    assert not is_nonretrogradable([1, 2, 3])
    base = [F(1, 4), F(1, 4), F(1, 2)]
    assert added_value(base, 1, F(1, 16)) == [F(1, 4), F(1, 4), F(1, 16), F(1, 2)]
    assert added_value(base, 0, F(1, 8), how="extend") == [F(3, 8), F(1, 4), F(1, 2)]
    assert added_value(base, -1) == [F(1, 4), F(1, 4), F(1, 2), F(1, 4)]  # default: smallest
    with pytest.raises(TheoryError):
        added_value(base, 3)


def test_isorhythm_generation_and_detection() -> None:
    color = ["D", "F", "G", "A"]
    talea = [2, 1, 3]
    ev = isorhythm(color, talea)
    assert len(ev) == 12  # lcm(4, 3): color stated 3 times, talea 4 times
    assert [e.pitch for e in ev[:5]] == ["D", "F", "G", "A", "D"]
    assert [e.dur for e in ev[:4]] == [2, 1, 3, 2]
    a = detect_isorhythm(ev)
    assert a.color_period == 4 and a.color == ("D", "F", "G", "A")
    assert a.talea is not None and a.talea.period == 3
    assert a.talea.factors == (1, 1, 1, 1) and a.talea_pattern == (2, 1, 3)


def test_isorhythm_with_rests_and_diminution() -> None:
    color = [0, 2, 4, 5, 7]
    ev = isorhythm(color, [2, 1, 1, 2], rests=[3], talea_factors=[1, 1, F(1, 2), F(1, 2)])
    assert [e.is_rest for e in ev[:4]] == [False, False, False, True]
    assert ev[8].dur == 1 and ev[11].dur == 1  # third statement halved
    a = detect_isorhythm(ev)
    assert a.talea is not None and a.talea.period == 4
    assert a.talea.factors == (1, 1, F(1, 2), F(1, 2))
    assert a.color_period == 5  # 12 pitched events: color stated 2.4 times


def test_color_period_detected_across_partial_statement() -> None:
    assert smallest_period([0, 2, 4, 5, 7, 0, 2, 4, 5, 7, 0, 2]) == 5
    assert smallest_period([1, 2, 3]) is None
    assert talea_period([2, 1, 1, 1, F(1, 2), F(1, 2)], scaled=False) is None
    tp = talea_period([2, 1, 2, 1, 1, F(1, 2), 1, F(1, 2)])
    assert tp is not None and tp.period == 2 and tp.factors == (1, 1, F(1, 2), F(1, 2))
    # one statement per factor is not a section: no scaled period accepted
    assert talea_period([2, 1, 1, F(1, 2)]) is None


def test_no_isorhythm_in_free_rhythm() -> None:
    ev = [IsoEvent(p, F(d)) for p, d in zip([0, 2, 4, 5, 7], [1, 2, 3, 1, 1], strict=True)]
    a = detect_isorhythm(ev)
    assert a.talea is None and a.color_period is None and not a.is_isorhythmic


# ------------------------------------------------------------------ tuning helpers


def test_cents_and_ratios() -> None:
    assert ratio_to_cents(F(3, 2)) == pytest.approx(701.955, abs=1e-3)
    assert ratio_to_cents(F(5, 4)) == pytest.approx(386.314, abs=1e-3)
    assert ratio_to_cents(F(81, 80)) == pytest.approx(21.506, abs=1e-3)  # syntonic comma
    assert ratio_to_cents("2/1") == pytest.approx(1200.0)
    assert cents_to_ratio(1200) == pytest.approx(2.0)
    assert cents_to_ratio(ratio_to_cents(F(7, 4))) == pytest.approx(1.75)
    assert reduce_ratio(6, 4) == F(3, 2)
    with pytest.raises(ValueError):
        ratio_to_cents(0)


def test_nearest_edo_step_and_error() -> None:
    assert nearest_edo_step(F(3, 2), 12) == (7, pytest.approx(-1.955, abs=1e-3))
    assert nearest_edo_step(F(5, 4), 12) == (4, pytest.approx(13.686, abs=1e-3))
    assert nearest_edo_step(F(5, 4), 31) == (10, pytest.approx(0.783, abs=1e-3))
    assert nearest_edo_step(F(3, 2), 53) == (31, pytest.approx(-0.068, abs=1e-3))
    assert nearest_edo_step(F(7, 4), 12) == (10, pytest.approx(31.174, abs=1e-3))
    assert nearest_edo_step(50.0, 12, cents=True) == (0, pytest.approx(-50.0))  # tie → lower
    assert nearest_edo_step(-100.0, 12, cents=True) == (-1, pytest.approx(0.0))


def test_reduction_limits_and_stacking() -> None:
    assert octave_reduce(3) == F(3, 2)
    assert octave_reduce(F(1, 3)) == F(4, 3)
    assert octave_reduce(F(9, 4), period=3) == F(9, 4)
    assert prime_limit(F(7, 4)) == 7 and prime_limit(F(9, 8)) == 3
    assert prime_limit(F(5, 4)) == 5 and prime_limit(1) == 1 and prime_limit(F(11, 8)) == 11
    assert odd_limit(F(9, 8)) == 9 and odd_limit(F(5, 3)) == 5
    assert stack([F(3, 2)] * 4, reduce=True) == F(81, 64)  # Pythagorean major third
    comma = stack([F(3, 2)] * 12) / 2**7
    assert comma == F(531441, 524288)
    assert ratio_to_cents(comma) == pytest.approx(23.460, abs=1e-3)  # Pythagorean comma


# ------------------------------------------------------------------ IR entry points & scope


def piece(parts: str, meta: str = "", decl: str = "tempo 60") -> MusicIR:
    meta_block = f"meta {{ {meta} }}\n" if meta else ""
    src = f'piece "t" {{\n{meta_block}{decl}\ninstrument s = synth.sine()\n{parts}\n}}'
    return compile_source(src)[0]


def test_pitch_classes_from_ir_refuse_off_grid_and_non_12() -> None:
    ir = piece("part a on s { at 0b: seq [C4:1b, E4:1b, G4:1b] }")
    assert pitch_classes(ir, "a") == [0, 4, 7]
    assert forte_number(pitch_classes(ir, "a")) == "3-11"
    with pytest.raises(OffGridError, match="not rounded"):
        pitch_classes(piece("part a on s { at 0b: seq [C4:1b, E4+30c:1b] }"), "a")
    with pytest.raises(RulesetScopeError, match="edo19"):
        pitch_classes(
            piece("part a on s { at 0b: seq [C4:1b] }", decl="tempo 60 tuning edo(19)"), "a"
        )


TENOR = "part t on s { at 0b: seq [D3:2b, F3:1b, G3:3b, A3:2b, D3:1b, F3:3b, G3:2b, A3:1b, D3:3b] }"


def test_isorhythm_from_ir_and_medieval_scope() -> None:
    rep = isorhythm_from_track(piece(TENOR, meta='style: "Ars Nova"'), "t")
    assert rep["isorhythmic"] and rep["talea_period"] == 3 and rep["color_period"] == 4
    assert rep["talea"] == ["2", "1", "3"]
    # works in other tunings too (no 12-EDO rounding involved)
    rep19 = isorhythm_from_track(piece(TENOR, decl="tempo 60 tuning edo(19)"), "t")
    assert rep19["talea_period"] == 3
    with pytest.raises(RulesetScopeError, match="medieval"):
        isorhythm_from_track(piece(TENOR, meta='style: "common practice"'), "t")


def test_isorhythm_from_ir_counts_gaps_as_rests() -> None:
    parts = "part t on s { at 0b: seq [D3:1b, F3:1b] at 3b: seq [G3:1b, A3:1b] at 6b: seq [D3:1b, F3:1b] }"
    rep = isorhythm_from_track(piece(parts), "t")
    assert rep["talea_period"] == 3 and rep["talea"] == ["1", "1", "1"]


# ------------------------------------------------------------------ serial ruleset

ROW_META = 'style: "twelve-tone", row: [4, 5, 7, 1, 6, 3, 8, 2, 11, 0, 9, 10]'
P4 = "E4:1b, F4:1b, G4:1b, Db4:1b, Gb4:1b, Eb4:1b, Ab4:1b, D4:1b, B4:1b, C4:1b, A4:1b, Bb4:1b"
I4 = "E4:1b, Eb4:1b, Db4:1b, G4:1b, D4:1b, F4:1b, C4:1b, Gb4:1b, A4:1b, Ab4:1b, B4:1b, Bb4:1b"


def test_serial_ruleset_accepts_row_forms_with_repetitions() -> None:
    ir = piece(f"part a on s {{ at 0b: seq [{P4}, Bb4:1b, {I4}] }}", meta=ROW_META)
    rep = validate(ir, "serial.twelve_tone")
    assert rep["passed"] and rep["violations"] == []


def test_serial_ruleset_reports_deviation() -> None:
    bad = P4.replace("Ab4:1b", "A4:1b", 1)
    ir = piece(f"part a on s {{ at 0b: seq [{bad}] }}", meta=ROW_META)
    rep = validate(ir, "serial.twelve_tone")
    (v,) = rep["violations"]
    assert v["rule"] == "serial.twelve_tone.row_adherence" and v["kind"] == "soft"
    assert v["location"]["event_index"] == 6 and "P4" in v["reason"]
    assert rep["passed"]  # soft


def test_serial_ruleset_partial_statement_and_string_row() -> None:
    meta = 'style: "serial", row: "4 5 7 1 6 3 8 2 b 0 9 a"'
    ok = piece("part a on s { at 0b: seq [E4:1b, F4:1b, G4:1b] }", meta=meta)
    assert validate(ok, "serial.twelve_tone")["violations"] == []
    with pytest.raises(TheoryError, match="meta.row"):
        validate(
            piece("part a on s { at 0b: seq [E4:1b] }", meta='style: "serial"'),
            "serial.twelve_tone",
        )
    with pytest.raises(TheoryError, match="meta.row"):
        validate(
            piece("part a on s { at 0b: seq [E4:1b] }", meta='style: "serial", row: [0, 1, 2]'),
            "serial.twelve_tone",
        )


def test_serial_and_common_practice_scopes_exclude_each_other() -> None:
    serial_piece = piece(f"part a on s {{ at 0b: seq [{P4}] }}", meta=ROW_META)
    with pytest.raises(RulesetScopeError):
        validate(serial_piece, "common_practice.basic")
    with pytest.raises(RulesetScopeError):
        validate(serial_piece, "common_practice.chorale")
    tonal = piece(
        f"part a on s {{ at 0b: seq [{P4}] }}",
        meta='style: "baroque", row: [4, 5, 7, 1, 6, 3, 8, 2, 11, 0, 9, 10]',
    )
    with pytest.raises(RulesetScopeError):
        validate(tonal, "serial.twelve_tone")
    with pytest.raises(RulesetScopeError):
        validate(
            piece(
                f"part a on s {{ at 0b: seq [{P4}] }}",
                meta=ROW_META,
                decl="tempo 60 tuning edo(19)",
            ),
            "serial.twelve_tone",
        )
    rs = get_ruleset("serial.twelve_tone")
    assert all(r.scope and "common_practice" not in r.scope for r in rs.rules)


def test_serial_ruleset_skips_off_grid_notes_and_lists_them() -> None:
    p = P4.replace("Ab4:1b", "Ab4:1b, C5+40c:1b", 1)
    rep = validate(
        piece(f"part a on s {{ at 0b: seq [{p}] }}", meta=ROW_META), "serial.twelve_tone"
    )
    assert rep["violations"] == [] and rep["counts"]["not_analysed"] == 1


# ------------------------------------------------------------------ review fixes (PR #55)


@pytest.mark.parametrize(
    "durs",
    [
        [1] * 8,
        [2, 2, 1, 1, 1, 1, 2, 2],
        [3, 3, 1, 1, 2, 2, 5, 5],
        [1, 1, 2, 2, 4, 4, 1, 1],
    ],
)
def test_trivial_or_value_pair_rhythms_are_not_isorhythmic(durs: list[int]) -> None:
    ev = [IsoEvent(i, F(d)) for i, d in enumerate(durs)]
    a = detect_isorhythm(ev)
    assert a.talea is None and not a.is_isorhythmic
    assert talea_period(durs) is None


def test_talea_scaling_limited_to_simple_factors_and_few_sections() -> None:
    # factor 1/5 is not an accepted diminution
    assert talea_period([2, 1, 2, 1, F(2, 5), F(1, 5), F(2, 5), F(1, 5)]) is None
    # single-statement sections are refused
    assert talea_period([2, 1, 4, 2, 1, F(1, 2), 6, 3]) is None
    # five sections (1, 2, 1/2, 3, 1) are too many (MAX_TALEA_SECTIONS = 4)
    assert (
        talea_period([2, 1, 2, 1, 4, 2, 4, 2, 1, F(1, 2), 1, F(1, 2), 6, 3, 6, 3, 2, 1, 2, 1])
        is None
    )
    # three sections of two statements each are accepted
    tp = talea_period([2, 1] * 2 + [1, F(1, 2)] * 2 + [F(2, 3), F(1, 3)] * 2)
    assert tp is not None and tp.factors == (1, 1, F(1, 2), F(1, 2), F(1, 3), F(1, 3))


def test_isorhythm_from_ir_recovers_third_second_durations() -> None:
    rep = isorhythm_from_track(piece(TENOR, decl="tempo 180"), "t")  # 1 beat = 1/3 s
    assert rep["talea_period"] == 3 and rep["talea"] == ["2/3", "1/3", "1"]


R4 = ", ".join(reversed(P4.split(", ")))


def test_serial_row_then_retrograde_with_restated_or_shared_pivot() -> None:
    restated = piece(f"part a on s {{ at 0b: seq [{P4}, {R4}] }}", meta=ROW_META)
    assert validate(restated, "serial.twelve_tone")["violations"] == []
    shared = ", ".join(R4.split(", ")[1:])  # R4 starts on the Bb that ended P4 (elision)
    elided = piece(f"part a on s {{ at 0b: seq [{P4}, {shared}] }}", meta=ROW_META)
    assert validate(elided, "serial.twelve_tone")["violations"] == []


def test_serial_single_omitted_note_gives_one_violation() -> None:
    notes = P4.split(", ")
    short = ", ".join(notes[:5] + notes[6:])  # Eb4 omitted
    ir = piece(f"part a on s {{ at 0b: seq [{short}, {P4}, {P4}] }}", meta=ROW_META)
    (v,) = validate(ir, "serial.twelve_tone")["violations"]
    assert v["location"]["event_index"] == 5 and "P4 for 5 note(s)" in v["reason"]


def test_review_minor_fixes() -> None:
    with pytest.raises(TheoryError):
        relative_label("Q3", SCHOENBERG_OP25)
    with pytest.raises(OffGridError):
        transpose([0, 4, 7], 0.5)
    with pytest.raises(OffGridError):
        invert([0, 4, 7], 1.5)
    ji = piece(
        "part a on s { at 0b: seq [C4:1b] }",
        decl="tempo 60 tuning ratios([1, 1.0667, 1.125, 1.2, 1.25, 1.3333, 1.40625, 1.5, "
        "1.6, 1.6667, 1.8, 1.875])",
    )
    scale = Scale.from_tuning(ji.tuning)
    assert scale.kind == "ratios" and F(5, 4) in scale.degrees and F(3, 2) in scale.degrees


# ------------------------------------------------------------------ follow-ups (MS-032a, #59)


def test_four_section_talea_with_proportions_6_4_2_3() -> None:
    # Four sections in the proportions 6:4:2:3, i.e. factors 1, 2/3, 1/3, 1/2 relative to the
    # first (the tenor layout the issue cites for Du Fay's *Nuper rosarum flores*, [verify]
    # in docs/THEORY_ENGINE.md); two statements per section.
    factors = [1, 1, F(2, 3), F(2, 3), F(1, 3), F(1, 3), F(1, 2), F(1, 2)]
    ev = isorhythm([0, 2, 4, 5, 7], [6, 3, 3, 6], rests=[3], talea_factors=factors)
    a = detect_isorhythm(ev)
    assert a.talea is not None and a.talea.period == 4
    assert a.talea.factors == tuple(factors) and a.talea_pattern == (6, 3, 3, 6)
    # a trailing partial statement after the last section is still accepted
    ev = isorhythm([0, 2, 4, 5, 7], [6, 3, 3, 6], rests=[3], talea_factors=[*factors, F(1, 2)])
    tp = talea_period([e.dur for e in ev[:-1]], [e.is_rest for e in ev[:-1]])
    assert tp is not None and tp.factors == (*factors, F(1, 2))


def test_raising_the_section_limit_adds_no_random_false_positives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Random rhythms (seeded): the 4-section limit accepts exactly what the 3-section limit
    # did, and almost nothing is called a talea (measured with the same generator,
    # random.Random(0) and random.Random(1), 20000 rhythms each: 0.03 % and 0.01 %).
    import musicascript.theory.rhythm as rhythm

    values = [F(1, 2), F(1), F(3, 2), F(2), F(3), F(4)]
    rng = random.Random(59)
    rhythms = [[rng.choice(values) for _ in range(rng.randint(6, 32))] for _ in range(3000)]
    found = {}
    for limit in (3, 4):
        monkeypatch.setattr(rhythm, "MAX_TALEA_SECTIONS", limit)
        found[limit] = [i for i, d in enumerate(rhythms) if talea_period(d) is not None]
    assert found[4] == found[3]
    assert len(found[4]) <= 3  # <= 0.1 %


def _old_and_new(monkeypatch: pytest.MonkeyPatch, durs: list[F]) -> tuple[object, object]:
    """talea_period under the earlier 3-section limit and under the current limit."""
    import musicascript.theory.rhythm as rhythm

    new = talea_period(durs)
    monkeypatch.setattr(rhythm, "MAX_TALEA_SECTIONS", 3)
    old = talea_period(durs)
    monkeypatch.undo()
    return old, new


def test_raising_the_section_limit_keeps_earlier_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = [F(2), F(1), F(1)]
    half = [x / 2 for x in a]
    # a two-section block (A, A, A/2, A/2) stated twice: one talea of period 12 with two
    # statements, not period 3 with four sections (1, 1, 1/2, 1/2, 1, 1, 1/2, 1/2)
    twice = (a + a + half + half) * 2
    assert talea_period(twice) == TaleaPeriod(12, (F(1), F(1)))
    # a three-section block stated twice: period 18, as before
    third = [x / 3 for x in a]
    block3 = a + a + half + half + third + third
    assert talea_period(block3 * 2) == TaleaPeriod(18, (F(1), F(1)))
    # the same blocks stated once are still sectioned taleae of period 3
    assert talea_period(a + a + half + half) == TaleaPeriod(3, (F(1), F(1), F(1, 2), F(1, 2)))
    assert talea_period(block3) == TaleaPeriod(3, (F(1), F(1), F(1, 2), F(1, 2), F(1, 3), F(1, 3)))
    # genuinely four sections: found only with the new limit
    four = a + a + [x * F(2, 3) for x in a] * 2 + third + third + half + half
    assert talea_period(four) == TaleaPeriod(
        3, (F(1), F(1), F(2, 3), F(2, 3), F(1, 3), F(1, 3), F(1, 2), F(1, 2))
    )
    for durs in (twice, block3 * 2, a + a + half + half, block3):
        old, new = _old_and_new(monkeypatch, durs)
        assert old == new
    assert _old_and_new(monkeypatch, four)[0] is None


def test_section_limit_structured_random_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    # Structured rhythms of 1-3 sections (2-3 statements each, the block stated once or
    # twice, sometimes a partial tail): every result found under the earlier 3-section
    # limit is returned unchanged (period and factors) under the 4-section limit.
    import musicascript.theory.rhythm as rhythm

    values = [F(1, 2), F(1), F(3, 2), F(2), F(3), F(4)]
    factors = sorted(rhythm.TALEA_FACTORS | {F(1)})
    rng = random.Random(59)
    inputs = []
    for _ in range(2000):
        pat = [rng.choice(values) for _ in range(rng.randint(2, 4))]
        block: list[F] = []
        for f in [F(1)] + [rng.choice(factors) for _ in range(rng.randint(0, 2))]:
            block += [x * f for x in pat] * rng.randint(2, 3)
        durs = block * rng.choice([1, 1, 2])
        if rng.random() < 0.3:
            durs += block[: rng.randint(1, len(pat))]
        inputs.append(durs)
    new = [talea_period(d) for d in inputs]
    monkeypatch.setattr(rhythm, "MAX_TALEA_SECTIONS", 3)
    old = [talea_period(d) for d in inputs]
    found = [i for i, r in enumerate(old) if r is not None]
    assert len(found) > 1500
    assert all(new[i] == old[i] for i in found)


def _serial(parts: str) -> list[dict[str, object]]:
    ir = piece(f"part a on s {{ at 0b: seq [{parts}] }}", meta=ROW_META)
    violations: list[dict[str, object]] = validate(ir, "serial.twelve_tone")["violations"]
    return violations


def test_serial_reports_unchecked_span_until_resync() -> None:
    notes = P4.split(", ")
    short = ", ".join(notes[:5] + notes[6:])  # Eb4 omitted: deviation at index 5
    (v,) = _serial(f"{short}, {P4}")
    # the remaining 5 notes of the broken statement (indices 6-10) were not checked
    assert "5 later note(s) unchecked until the next complete statement at 11.000 s" in str(
        v["reason"]
    )
    related = v["related"]
    assert isinstance(related, list) and related[-1]["event_index"] == 11


def test_serial_second_deviation_inside_unchecked_span_is_visible() -> None:
    notes = P4.split(", ")
    broken = notes[:5] + notes[6:]  # deviation at index 5
    broken[8] = "C5:1b"  # a second wrong note (index 8): inside the unchecked span
    (v,) = _serial(f"{', '.join(broken)}, {P4}")
    assert v["location"]["event_index"] == 5  # type: ignore[index]
    assert "5 later note(s) unchecked" in str(v["reason"])


def test_serial_garbage_to_end_is_reported_as_not_resynchronised() -> None:
    garbage = ", ".join(["E4:1b", "F4:1b", "E4:1b", "F4:1b"] * 3)
    (v,) = _serial(f"{P4}, E4:1b, F4:1b, Bb4:1b, {garbage}")
    assert v["location"]["event_index"] == 14  # type: ignore[index]
    assert "not resynchronised before the end of the track: 12 later note(s) unchecked" in str(
        v["reason"]
    )


def test_serial_deviation_at_a_new_statement_has_no_unchecked_span() -> None:
    notes = P4.split(", ")
    # a wrong note that itself begins a complete statement: nothing is left unchecked
    (v,) = _serial(f"{', '.join(notes[:3])}, {I4}")
    assert "unchecked" not in str(v["reason"])
    # the resync note is the deviating note itself: not repeated in `related`
    related = v["related"]
    assert isinstance(related, list) and [r["event_index"] for r in related] == [0]
    assert v["location"]["event_index"] == 3  # type: ignore[index]


def test_serial_unchecked_count_skips_repeats_and_off_grid_notes() -> None:
    notes = P4.split(", ")
    # Eb4 omitted (deviation at index 5), then an off-grid note and a repeated B4 inside
    # the unchecked span: still 5 row notes unchecked, not 7
    broken = notes[:5] + notes[6:8] + ["C5+40c:1b"] + notes[8:9] + ["B4:1b"] + notes[9:]
    (v,) = _serial(f"{', '.join(broken)}, {P4}")
    assert v["location"]["event_index"] == 5  # type: ignore[index]
    assert "5 later note(s) unchecked until the next complete statement at 13.000 s" in str(
        v["reason"]
    )


def test_serial_valid_partial_start_after_a_drift_does_not_resynchronise() -> None:
    notes = P4.split(", ")
    short = ", ".join(notes[:5] + notes[6:])  # deviation at index 5; indices 6-10 follow
    # the track then ends on E F G, the start of P4: an incomplete statement cannot
    # resynchronise, so its 3 notes are counted with the 5 before them
    (v,) = _serial(f"{short}, E4:1b, F4:1b, G4:1b")
    assert v["location"]["event_index"] == 5  # type: ignore[index]
    assert "not resynchronised before the end of the track: 8 later note(s) unchecked" in str(
        v["reason"]
    )
    # without the drift the same ending is an accepted final partial statement
    assert _serial(f"{P4}, E4:1b, F4:1b, G4:1b") == []


def test_forte_7_z18_is_computed_not_quoted() -> None:
    # 7-Z18 is derived, not typed in: the complement class of 5-Z18 (01457, typed from
    # Forte's list), prime form by Forte's algorithm as implemented. Whether Forte (1973)
    # prints this form is unverified ([verify] in docs/THEORY_ENGINE.md).
    comp = complement(forte_prime_form("5-Z18"))
    assert prime_form(comp) == pcs("0123589") == forte_prime_form("7-Z18")
    assert prime_form(comp, algorithm="rahn") == pcs("0145679")
    # 0145679 = T4(0123589) ({0,1,2,3,5,8,9} + 4 = {0,1,4,5,6,7,9}): two rotations of the
    # same set, both spanning 9; only the Forte vs Rahn tie-break chooses between them
    assert tuple(sorted(transpose(pcs("0123589"), 4))) == pcs("0145679")
    assert prime_form(pcs("0145679")) == pcs("0123589")
    # Z-relation: same ICV as 7-Z38, whose complement 5-Z38 is typed in
    assert interval_class_vector(forte_prime_form("7-Z18")) == interval_class_vector(
        forte_prime_form("7-Z38")
    )
    assert z_partner(pcs("0123589")) == "7-Z38"
