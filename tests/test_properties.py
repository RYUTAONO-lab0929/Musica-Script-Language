"""Property-based tests (Hypothesis) for numeric invariants: tempo map, tunings, theory
(chord/key helpers, pc-set transforms and set-class invariants in any modulus, rows, rhythm),
Music IR serialisation/migration and renderer safety.

Language-level properties (source generator, formatter, sequence transforms) are in
tests/test_properties_lang.py. Settings come from the deterministic "ci" profile in
tests/conftest.py; heavier properties set a smaller `max_examples` with `@settings`, which
overrides the profile (also `HYPOTHESIS_PROFILE=dev`).
"""

from __future__ import annotations

import json
import math
from fractions import Fraction

import numpy as np
import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st
from scipy.integrate import quad

from musicascript.ir import SCHEMA_VERSION, MusicIR, load_ir, migrate
from musicascript.ir import models as IR
from musicascript.lang.compiler import TempoMap
from musicascript.lang.stdlib import DEVICES, Param
from musicascript.runtime.standalone.renderer import CEILING_DBFS, render
from musicascript.theory import pcset, rhythm, serial
from musicascript.theory.harmony import _PC_NAMES, Key, identify_chord, parse_key
from musicascript.theory.view import midi_name
from musicascript.tuning import degree_frequency, frequency, hz_to_midi, parse_note

# ================================================================ tempo map
bpms = st.floats(min_value=1.0, max_value=1000.0, allow_nan=False)
ramps = st.floats(min_value=1e-3, max_value=2000.0, allow_nan=False)
beat_pos = st.floats(min_value=0.0, max_value=4000.0, allow_nan=False)


@st.composite
def tempo_maps(draw: st.DrawFn) -> TempoMap:
    """Constant tempo, or a ramp bpm0 -> bpm1 over `ramp` beats then constant (the only
    shapes the language has; see LANGUAGE_SPEC "tempo"). Includes near-equal ramp ends."""
    bpm0 = draw(bpms)
    kind = draw(st.sampled_from(["const", "ramp", "near"]))
    if kind == "const":
        return TempoMap(bpm0)
    if kind == "near":  # bpm1 within a few ulps..1e-6 of bpm0: catastrophic-cancellation zone
        rel = draw(st.floats(min_value=1e-15, max_value=1e-6))
        bpm1 = min(1000.0, bpm0 * (1 + draw(st.sampled_from([-1, 1])) * rel))
    else:
        bpm1 = draw(bpms)
    return TempoMap(bpm0, bpm1, draw(ramps))


def _close(a: float, b: float, rel: float = 1e-9, abs_: float = 1e-9) -> bool:
    return math.isclose(a, b, rel_tol=rel, abs_tol=abs_)


@given(tempo_maps(), beat_pos)
# regression: math.log/exp lost ~1e-9 relative precision when bpm1 ~= bpm0 (now log1p/expm1)
@example(TempoMap(120.0, 120.0 * (1 + 1e-12), 16.0), 1.0)
def test_tempo_beats_seconds_round_trip(tm: TempoMap, beat: float) -> None:
    t = tm.seconds(beat)
    assert math.isfinite(t) and t >= 0
    assert _close(tm.beats(t), beat, abs_=1e-9 * max(1.0, beat))


@given(tempo_maps(), st.floats(min_value=0.0, max_value=3600.0))
def test_tempo_seconds_beats_round_trip(tm: TempoMap, secs: float) -> None:
    b = tm.beats(secs)
    assert math.isfinite(b) and b >= 0
    assert _close(tm.seconds(b), secs, abs_=1e-9 * max(1.0, secs))


@given(tempo_maps(), beat_pos, st.floats(min_value=1e-3, max_value=100.0))
def test_tempo_strictly_monotonic(tm: TempoMap, beat: float, step: float) -> None:
    assert tm.seconds(0.0) == 0.0
    assert tm.seconds(beat + step) > tm.seconds(beat)


@pytest.mark.filterwarnings("ignore::scipy.integrate.IntegrationWarning")
@given(tempo_maps(), beat_pos)
def test_tempo_seconds_integrate_the_bpm_curve(tm: TempoMap, beat: float) -> None:
    """seconds(b) == integral_0^b 60 / bpm(x) dx, with bpm linear in beats during the ramp
    and constant afterwards: the closed form is checked against numerical quadrature."""

    def spb(x: float) -> float:  # seconds per beat at beat x
        if tm.ramp > 0 and x < tm.ramp:
            return 60.0 / (tm.bpm0 + (tm.bpm1 - tm.bpm0) * x / tm.ramp)
        return 60.0 / tm.bpm1

    ramp_end = min(beat, tm.ramp) if tm.ramp > 0 else 0.0
    ramp_part = quad(spb, 0.0, ramp_end, epsabs=0, epsrel=1e-12, limit=200)[0] if ramp_end else 0.0
    expected = ramp_part + (beat - ramp_end) * 60.0 / tm.bpm1
    assert _close(tm.seconds(beat), expected, rel=1e-8)


@given(tempo_maps())
def test_tempo_segments_agree_with_map(tm: TempoMap) -> None:
    segs = tm.segments()
    assert segs[0].start_beat == 0 and segs[0].start_time == 0
    for s in segs[1:]:
        assert _close(s.start_time, tm.seconds(s.start_beat))
    for a, b in zip(segs, segs[1:], strict=False):
        assert a.end_beat == b.start_beat and a.bpm_end == b.bpm


# ================================================================ tunings
_LETTERS = "CDEFGAB"
_ACCS = ["", "#", "b", "x", "bb"]
note_names = st.builds(
    lambda letter, acc, octv: f"{letter}{acc}{octv}",
    st.sampled_from(_LETTERS),
    st.sampled_from(_ACCS),
    st.integers(min_value=0, max_value=8),
)
edo_n = st.integers(min_value=1, max_value=400)
ref_hz = st.floats(min_value=100.0, max_value=1000.0)
cents_off = st.floats(min_value=-1200.0, max_value=1200.0)


def _edo(n: int, ref: float = 440.0) -> IR.Tuning:
    return IR.Tuning(kind="edo", divisions=n, reference_hz=ref)


def _semis_from_a4(name: str) -> int:
    pc, octv = parse_note(name)
    return (octv - 4) * 12 + pc - 9


def _cents(a: float, b: float) -> float:
    return 1200 * math.log2(a / b)


@given(note_names, edo_n, ref_hz, cents_off)
def test_cents_offset_is_exact_ratio(name: str, n: int, ref: float, c: float) -> None:
    """cents <-> ratio: a +c cents offset multiplies the frequency by 2**(c/1200), and
    converting the ratio back to cents gives c."""
    t = _edo(n, ref)
    f0, f1 = frequency(name, 0.0, t), frequency(name, c, t)
    assert _close(f1 / f0, 2 ** (c / 1200))
    assert _close(_cents(f1, f0), c, abs_=1e-7)


@given(note_names, edo_n, ref_hz)
def test_edo_maps_names_to_nearest_step(name: str, n: int, ref: float) -> None:
    """edo(n): a spelled name sounds on a step of n-EDO, at most half a step from its 12-EDO
    pitch (LANGUAGE_SPEC: "the 12 spelled names map to the nearest step")."""
    t = _edo(n, ref)
    f = frequency(name, 0.0, t)
    steps = n * math.log2(f / ref)
    assert _close(steps, round(steps), abs_=1e-6)
    ideal = ref * 2 ** (_semis_from_a4(name) / 12)
    assert abs(_cents(f, ideal)) <= 1200 / (2 * n) + 1e-6
    # a name exactly halfway between two steps takes the upper one (LANGUAGE_SPEC)
    exact = Fraction(n * _semis_from_a4(name), 12)
    if exact.denominator == 2:
        assert round(steps) == math.ceil(exact)


@pytest.mark.parametrize(
    ("name", "n", "step"),
    [
        ("D#4", 19, -9),  # -6 semitones = -9.5 steps of 19-EDO
        ("D#5", 19, 10),  # +6 semitones = 9.5 steps
        ("A#4", 6, 1),  # +1 semitone = 0.5 steps of 6-EDO
        ("G#4", 6, 0),  # -1 semitone = -0.5 steps
        ("D#0", 1, -4),  # -54 semitones = -4.5 octaves of 1-EDO
    ],
)
def test_edo_ties_round_to_the_upper_step(name: str, n: int, step: int) -> None:
    """A spelled name exactly halfway between two n-EDO steps sounds on the upper step,
    for ties above and below a4 (not half-to-even, not toward a4)."""
    assert _close(frequency(name, 0.0, _edo(n)), 440.0 * 2 ** (step / n))


@given(st.sampled_from(_LETTERS), st.sampled_from(_ACCS), st.integers(0, 7), edo_n)
# regressions: half-to-even rounding put D#5 at 20 steps above A4 but D#4 at -10 in 19-EDO
@example("D", "#", 4, 19)
@example("B", "", 4, 15)
@example("D", "#", 0, 1)
def test_edo_spelled_names_are_octave_equivalent(letter: str, acc: str, o: int, n: int) -> None:
    """The same spelling one octave up is exactly one octave higher, in every EDO."""
    t = _edo(n)
    lo, hi = frequency(f"{letter}{acc}{o}", 0, t), frequency(f"{letter}{acc}{o + 1}", 0, t)
    assert _close(hi / lo, 2.0)


@given(note_names, note_names, edo_n)
def test_edo_mapping_is_monotonic(a: str, b: str, n: int) -> None:
    t = _edo(n)
    if _semis_from_a4(a) <= _semis_from_a4(b):
        assert frequency(a, 0, t) <= frequency(b, 0, t) * (1 + 1e-12)


@given(edo_n, st.data(), ref_hz)
def test_edo_degree_arithmetic_any_modulus(n: int, data: st.DataObject, base: float) -> None:
    """Degrees of n-EDO form a group under addition for any modulus n: degree d+k is
    2**(k/n) above degree d, and d+n is exactly an octave (d, k within +-4 octaves)."""
    d = data.draw(st.integers(-4 * n, 4 * n))
    k = data.draw(st.integers(-4 * n, 4 * n))
    t = _edo(n)
    fd = degree_frequency(d, t, base)
    assert _close(degree_frequency(d + k, t, base) / fd, 2 ** (k / n))
    assert _close(degree_frequency(d + n, t, base), 2 * fd)


@given(st.integers(1, 100), st.integers(-800, 800), ref_hz)
def test_cents_and_ratio_tunings_agree_with_edo(n: int, d: int, base: float) -> None:
    """cents([0, 1200/n, ...]) and ratios([2**(k/n) ...]) define the same scale as edo(n):
    cents -> ratio -> degree frequency round-trips across tuning kinds."""
    cents_steps = [k * 1200 / n for k in range(n)]
    ratio_steps = [2 ** (c / 1200) for c in cents_steps]
    t_c = IR.Tuning(kind="cents", steps=cents_steps, reference_hz=440.0)
    t_r = IR.Tuning(kind="ratios", steps=ratio_steps, reference_hz=440.0)
    f_edo = degree_frequency(d, _edo(n), base)
    assert _close(degree_frequency(d, t_c, base), f_edo)
    assert _close(degree_frequency(d, t_r, base), f_edo)


@given(st.lists(st.floats(1.0, 1199.0), min_size=11, max_size=11, unique=True), note_names)
def test_twelve_step_cents_tuning_octaves(steps: list[float], name: str) -> None:
    """A 12-step cents tuning: each spelled name is an octave below the same name +1 octave,
    and A4 sounds at the reference frequency."""
    t = IR.Tuning(kind="cents", steps=[0.0, *sorted(steps)], reference_hz=440.0)
    assert _close(frequency("A4", 0, t), 440.0)
    letter_acc, octv = name[:-1], int(name[-1])
    assume(octv < 8)
    up = f"{letter_acc}{octv + 1}"
    assert _close(frequency(up, 0, t) / frequency(name, 0, t), 2.0)


@given(st.integers(0, 127))
def test_midi_name_parse_and_hz_round_trip(m: int) -> None:
    """midi_name -> parse_note -> 12-EDO frequency -> hz_to_midi returns the MIDI number."""
    pc, octv = parse_note(midi_name(m))
    assert (octv + 1) * 12 + pc == m
    f = frequency(midi_name(m), 0, _edo(12))
    assert _close(hz_to_midi(f), m, abs_=1e-9)


# ================================================================ theory (pitch classes)
pcs_sets = st.frozensets(st.integers(0, 11), min_size=2, max_size=5)


@given(pcs_sets, st.data(), st.integers(0, 11))
def test_identify_chord_quality_is_transposition_invariant(
    pcs: frozenset[int], data: st.DataObject, k: int
) -> None:
    """Without a key, transposing every pitch class by k transposes the chord: same
    quality, root and bass shifted by k (mod 12), same inversion."""
    bass = data.draw(st.sampled_from(sorted(pcs)))
    c = identify_chord(pcs, bass)
    ct = identify_chord(frozenset((p + k) % 12 for p in pcs), (bass + k) % 12)
    if c is None:
        assert ct is None
        return
    assert ct is not None
    assert (ct.quality, ct.root, ct.bass, ct.missing) == (
        c.quality,
        (c.root + k) % 12,
        (c.bass + k) % 12,
        c.missing,
    )
    assert ct.inversion == c.inversion


@given(st.integers(0, 11), st.sampled_from(["major", "minor"]), st.integers(-30, 30))
def test_key_scale_and_degree_mod_12(tonic: int, mode: str, k: int) -> None:
    key = Key(tonic, mode)  # type: ignore[arg-type]
    shifted = Key((tonic + k) % 12, mode)  # type: ignore[arg-type]
    assert shifted.scale == frozenset((p + k) % 12 for p in key.scale)
    for p in range(12):
        assert key.degree(p) == key.degree(p + 12 * k) == shifted.degree(p + k)
    assert parse_key(key.name) == key
    assert key.name.split()[0] == _PC_NAMES[tonic]


# ================================================================ theory: pc-set / serial / rhythm
# Transforms work in any modulus (n-EDO step sets), so every property draws the modulus too.
moduli = st.integers(min_value=1, max_value=48)


@st.composite
def pcs_mod(draw: st.DrawFn, min_size: int = 0) -> tuple[list[int], int]:
    m = draw(moduli)
    # raw integers (negative / > m too): the functions must reduce them modulo m
    pcs = draw(st.lists(st.integers(-3 * m, 3 * m), min_size=min_size, max_size=min(m, 10) + 2))
    return pcs, m


@given(pcs_mod(), st.integers(-100, 100), st.integers(-100, 100))
def test_pc_transpose_group_action(pm: tuple[list[int], int], a: int, b: int) -> None:
    """T_a T_b = T_(a+b), T_0 = reduction mod m, T_-a undoes T_a; order and duplicates kept."""
    pcs, m = pm
    red = tuple(p % m for p in pcs)
    assert pcset.transpose(pcs, 0, m) == red
    assert pcset.transpose(pcset.transpose(pcs, a, m), b, m) == pcset.transpose(pcs, a + b, m)
    assert pcset.transpose(pcset.transpose(pcs, a, m), -a, m) == red


@given(pcs_mod(), st.integers(-100, 100), st.integers(-100, 100))
def test_pc_inversion_involution_and_dihedral_relations(
    pm: tuple[list[int], int], n: int, k: int
) -> None:
    """T_nI is an involution; T_nI = T_n . I; I . T_k = T_-k . I (the dihedral relation)."""
    pcs, m = pm
    red = tuple(p % m for p in pcs)
    assert pcset.invert(pcset.invert(pcs, n, m), n, m) == red
    assert pcset.invert(pcs, n, m) == pcset.transpose(pcset.invert(pcs, 0, m), n, m)
    assert pcset.invert(pcset.transpose(pcs, k, m), 0, m) == pcset.transpose(
        pcset.invert(pcs, 0, m), -k, m
    )


@given(pcs_mod(min_size=1), st.integers(-50, 50), st.booleans(), st.sampled_from(["forte", "rahn"]))
def test_set_class_invariants_under_tn_tni(
    pm: tuple[list[int], int], n: int, inv: bool, algorithm: str
) -> None:
    """Prime form and interval-class vector are set-class invariants (T_n / T_nI) in every
    modulus and for both prime-form algorithms; the normal form is transposition-equivariant
    up to the symmetric-set tie-break (same shape, same pitch-class content)."""
    pcs, m = pm
    alg = algorithm  # Literal checked by the function itself
    img = pcset.invert(pcs, n, m) if inv else pcset.transpose(pcs, n, m)
    assert pcset.prime_form(img, m, alg) == pcset.prime_form(pcs, m, alg)  # type: ignore[arg-type]
    assert pcset.interval_class_vector(img, m) == pcset.interval_class_vector(pcs, m)
    pf = pcset.prime_form(pcs, m, alg)  # type: ignore[arg-type]
    assert pf[0] == 0 and list(pf) == sorted(pf) and len(pf) == len(set(p % m for p in pcs))
    if not inv:
        nf, nf_t = pcset.normal_form(pcs, m, alg), pcset.normal_form(img, m, alg)  # type: ignore[arg-type]
        assert set(nf_t) == set(pcset.transpose(nf, n, m))
        offs = [(p - nf[0]) % m for p in nf]
        assert offs == [(p - nf_t[0]) % m for p in nf_t]


@given(pcs_mod())
def test_icv_sum_and_complement_theorem(pm: tuple[list[int], int]) -> None:
    """|ICV| = C(k, 2), and the complement's ICV differs by (m - 2k) in every interval class
    (half that for the tritone-like class m/2 when m is even): the general hexachord /
    complement theorem."""
    pcs, m = pm
    s = pcset.pc_set(pcs, m)
    k = len(s)
    icv = pcset.interval_class_vector(s, m)
    assert sum(icv) == k * (k - 1) // 2
    comp = pcset.complement(s, m)
    assert len(comp) == m - k and not set(comp) & set(s)
    assert pcset.complement(comp, m) == s
    icv_c = pcset.interval_class_vector(comp, m)
    for ic in range(1, m // 2 + 1):
        diff = m - 2 * k
        expected = diff // 2 if m % 2 == 0 and ic == m // 2 else diff
        assert icv_c[ic - 1] - icv[ic - 1] == expected


@given(st.frozensets(st.integers(0, 11)), st.integers(0, 11), st.booleans())
def test_forte_names_are_set_class_invariants(pcs: frozenset[int], n: int, inv: bool) -> None:
    name = pcset.forte_number(pcs)
    img = pcset.invert(pcs, n) if inv else pcset.transpose(pcs, n)
    assert pcset.forte_number(img) == name
    assert pcset.forte_prime_form(name) == pcset.prime_form(pcs)
    z = pcset.z_partner(pcs)
    assert (z is not None) == ("Z" in name)
    if z is not None:  # Z-relation is symmetric and preserves the ICV
        partner = pcset.forte_prime_form(z)
        assert pcset.z_partner(partner) == name
        assert pcset.interval_class_vector(partner) == pcset.interval_class_vector(pcs)


@st.composite
def rows(draw: st.DrawFn) -> tuple[list[int], int]:
    m = draw(st.integers(2, 24))
    return draw(st.permutations(range(m))), m


@given(rows(), st.data())
def test_row_forms_relations(rm: tuple[list[int], int], data: st.DataObject) -> None:
    """R reverses P, RI reverses I, I_n = T_n I of P_0, every labelled form is identified by
    its own label, and the matrix lines/columns are the P / I forms (any modulus)."""
    row, m = rm
    n = data.draw(st.integers(0, m - 1))
    p_n = serial.row_form(row, f"P{n}", m)
    i_n = serial.row_form(row, f"I{n}", m)
    assert serial.row_form(row, f"R{n}", m) == p_n[::-1]
    assert serial.row_form(row, f"RI{n}", m) == i_n[::-1]
    assert p_n[0] == n and i_n[0] == n
    assert i_n == pcset.invert(p_n, 2 * n, m)  # inversion about the first pitch class
    for lab in ("P", "I", "R", "RI"):
        form = serial.row_form(row, f"{lab}{n}", m)
        assert serial.validate_row(form, m) == form
        assert f"{lab}{n}" in serial.identify_row_form(form, row, m)
    mat = serial.row_matrix(row, m)
    assert mat[0] == tuple(row)
    for i, line in enumerate(mat):
        assert line == serial.row_form(row, f"P{line[0]}", m)
        col = tuple(r[i] for r in mat)
        assert col == serial.row_form(row, f"I{mat[0][i]}", m)
    assert serial.relative_label(f"P{row[0]}", row, m) == "P0"


durs = st.lists(
    st.fractions(min_value=Fraction(1, 64), max_value=8, max_denominator=64), max_size=12
)


@given(
    durs,
    st.integers(-30, 30),
    st.integers(-30, 30),
    st.fractions(Fraction(1, 8), 8, max_denominator=16),
)
def test_rhythm_transform_identities(d: list[Fraction], a: int, b: int, f: Fraction) -> None:
    assert rhythm.retrograde(rhythm.retrograde(d)) == d
    assert rhythm.rotate(rhythm.rotate(d, a), b) == rhythm.rotate(d, a + b)
    if d:
        assert rhythm.rotate(d, len(d)) == d
    assert rhythm.diminish(rhythm.augment(d, f), f) == d  # exact (Fractions)
    assert sum(rhythm.augment(d, f)) == f * sum(d)
    assert rhythm.is_nonretrogradable(d + d[::-1])
    assert rhythm.is_nonretrogradable(d) == (rhythm.retrograde(d) == d)


# ================================================================ Music IR
finite = st.floats(allow_nan=False, allow_infinity=False)  # full double range
pos_time = st.floats(min_value=0.0, max_value=600.0)
pos_dur = st.floats(min_value=1e-4, max_value=30.0)
freqs = st.floats(min_value=1e-3, max_value=23999.0)
vels = st.floats(min_value=0.0, max_value=1.0)
ids = st.text("abcdefghijklmnopqrstuvwxyz_0123456789", min_size=1, max_size=8)
# #187: track, instrument and bus ids are NAMEs; a bus effect id is `<bus>.<index>`
names = st.from_regex(r"[a-z_][a-z0-9_]{0,7}", fullmatch=True)
labels = st.none() | st.text(max_size=12)
param_values = finite | st.text(max_size=10) | st.lists(finite, max_size=4)
params = st.dictionaries(ids, param_values, max_size=3)
sources = st.builds(IR.SourceRef, line=st.integers(0, 10_000), beat=st.none() | pos_time)
# registry-id shaped asset references (IR 0.4.0: first character alphanumeric, no path chars)
asset_ids = st.builds(
    lambda a, b: a + b,
    st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"),
    st.text("abcdefghijklmnopqrstuvwxyz_0123456789.-", max_size=12),
)


@st.composite
def audio_slices(draw: st.DrawFn) -> IR.AudioSlice:
    by = draw(st.sampled_from(["onsets", "count", "times"]))
    if by == "count":
        count = draw(st.integers(1, IR.MAX_SLICES))
        return IR.AudioSlice(by="count", index=draw(st.integers(0, count - 1)), count=count)
    if by == "times":
        times = sorted(set(draw(st.lists(st.floats(1e-3, 600.0), min_size=1, max_size=6))))
        return IR.AudioSlice(by="times", index=draw(st.integers(0, len(times))), times=times)
    return IR.AudioSlice(by="onsets", index=draw(st.integers(0, IR.MAX_SLICES - 1)))


events = st.one_of(
    st.builds(
        IR.NoteEvent,
        start=pos_time,
        dur=pos_dur,
        freq=freqs,
        label=labels,
        velocity=vels,
        params=params,
        source=sources,
    ),
    st.builds(
        IR.SynthEvent,
        start=pos_time,
        dur=pos_dur,
        freq=st.none() | freqs,
        velocity=vels,
        params=params,
        source=sources,
    ),
    st.builds(
        IR.AudioEvent,
        start=pos_time,
        dur=pos_dur,
        asset=asset_ids,
        offset=pos_time,
        rate=st.floats(min_value=0.01, max_value=8.0),
        velocity=vels,
        source=sources,
        length=st.none() | pos_dur,
        slice=st.none() | audio_slices(),
        reverse=st.booleans(),
        loop=st.booleans(),
        loop_xfade=st.floats(0.0, 10.0),
        stretch=st.floats(1 / 16, 16.0),
        pitch=st.floats(-4800.0, 4800.0),
        gain_db=st.floats(-120.0, 24.0),
        fade_in=st.floats(0.0, 10.0),
        fade_out=st.floats(0.0, 10.0),
        fade_shape=st.sampled_from(["equal_power", "linear"]),
    ),
)


@st.composite
def curves(
    draw: st.DrawFn,
    target: str,
    device: str | None = None,
    values: st.SearchStrategy[float] = finite,
) -> IR.ControlCurve:
    ts = sorted(draw(st.lists(pos_time, min_size=1, max_size=5)))
    return IR.ControlCurve(
        target=target,
        points=[(t, draw(values)) for t in ts],
        interp=draw(st.sampled_from(["linear", "exp", "step", "smooth"])),
        unit=draw(st.none() | st.sampled_from(["dB", "hz", "s"])),
        device=device,
    )


TRACK_TARGETS = ["gain", "pan", "azimuth", "elevation", "distance", "cutoff"]
TRAJECTORY_RANGE = {"elevation": (-90.0, 90.0), "distance": (0.0, IR.MAX_DISTANCE_M)}


@st.composite
def track_controls(
    draw: st.DrawFn, inst: str, layout: IR.SpeakerLayout | None
) -> list[IR.ControlCurve]:
    """Valid track controls: unique `control_key`; `elevation`/`distance` trajectories
    (device null) only with a layout and in range; no device-null `pan` with a layout."""
    out: list[IR.ControlCurve] = []
    keys = draw(
        st.lists(
            st.tuples(st.sampled_from([None, inst]), st.sampled_from(TRACK_TARGETS)),
            # same key as IR.control_key: the device only distinguishes layout targets
            unique_by=lambda k: (k[0] if k[1] in IR.LAYOUT_TARGETS else None, k[1]),
        )
    )
    for dev, target in keys:
        if dev is None and target in IR.LAYOUT_TARGETS:
            if layout is None:
                continue
            lo, hi = TRAJECTORY_RANGE[target]
            out.append(draw(curves(target, None, st.floats(lo, hi))))
        elif dev is None and target == "pan" and layout is not None:
            continue
        else:
            out.append(draw(curves(target, dev)))
    return out


@st.composite
def music_irs(draw: st.DrawFn) -> MusicIR:
    inst_ids = draw(st.lists(names, min_size=1, max_size=3, unique=True))
    instruments = [
        IR.DeviceDef(id=i, kind=draw(st.sampled_from(sorted(DEVICES))), params=draw(params))
        for i in inst_ids
    ]
    buses = []
    for b in draw(st.lists(names, max_size=2, unique=True)):
        n_fx = draw(st.integers(0, 3))
        fx = [IR.DeviceDef(id=f"{b}.{i}", kind="fx.gain", params=draw(params)) for i in range(n_fx)]
        ctl = [draw(curves("level", device=e.id)) for e in fx]
        buses.append(IR.Bus(id=b, effects=fx, gain_db=draw(finite), controls=ctl))
    layout = draw(
        st.none()
        | st.sampled_from(sorted(IR.SPEAKER_PRESETS)).map(IR.speaker_layout)
        | st.lists(
            st.integers(-359, 359).map(float),
            min_size=2,
            max_size=16,
            unique_by=lambda a: a % 360,
        ).map(
            lambda az: IR.SpeakerLayout(name="custom", speakers=[IR.Speaker(azimuth=a) for a in az])
        )
    )
    tracks = []
    for tid in draw(st.lists(names, min_size=1, max_size=3, unique=True)):
        inst = draw(st.sampled_from(inst_ids))
        tracks.append(
            IR.Track(
                id=tid,
                instrument=inst,
                bus=draw(st.none() | st.sampled_from([b.id for b in buses] or [None])),
                events=draw(st.lists(events, max_size=6)),
                controls=draw(track_controls(inst, layout)),
            )
        )
    ramp = draw(st.booleans())
    tm = TempoMap(draw(bpms), draw(bpms), draw(ramps)) if ramp else TempoMap(draw(bpms))
    tuning_kind = draw(st.sampled_from(["edo", "ratios", "cents"]))
    if tuning_kind == "edo":
        tuning = IR.Tuning(kind="edo", divisions=draw(edo_n), reference_hz=draw(ref_hz))
    else:
        steps = sorted(draw(st.lists(st.floats(0.0, 1199.0), min_size=1, max_size=12)))
        if tuning_kind == "ratios":
            steps = [2 ** (c / 1200) for c in steps]
        tuning = IR.Tuning(kind=tuning_kind, steps=steps, reference_hz=draw(ref_hz))
    form: list[IR.SectionSpan] = []
    t0 = 0.0
    seen: dict[str, int] = {}
    for name in draw(st.lists(st.sampled_from(["A", "B", "coda"]), max_size=4)):
        t0 += draw(st.floats(0.0, 4.0))
        length = draw(st.floats(0.25, 16.0))
        seen[name] = seen.get(name, 0) + 1
        form.append(IR.SectionSpan(name=name, start=t0, end=t0 + length, occurrence=seen[name]))
        t0 += length
    return MusicIR(
        title=draw(st.text(max_size=30)),
        seed=draw(st.integers(0, 2**31 - 1)),
        duration=draw(st.floats(min_value=0.01, max_value=IR.MAX_DURATION_S)),
        channels=len(layout.speakers) if layout else draw(st.integers(1, 16)),
        meter=draw(st.none() | st.tuples(st.integers(1, 32), st.sampled_from([1, 2, 4, 8, 16]))),
        tempo=tm.segments(),
        tuning=tuning,
        instruments=instruments,
        buses=buses,
        tracks=tracks,
        speakers=layout,
        form=form,
        meta=draw(st.dictionaries(ids, param_values, max_size=3)),
        provenance=IR.Provenance(
            compiler="hypothesis",
            source_sha256="0" * 64,
            notes=draw(st.lists(st.text(), max_size=2)),
        ),
    )


@settings(max_examples=40)
@given(music_irs())
def test_ir_json_round_trip(ir: MusicIR) -> None:
    text = ir.to_json()
    back = MusicIR.from_json(text)
    assert back == ir
    assert back.to_json() == text  # serialisation is canonical (stable bytes)


@settings(max_examples=40)
@given(music_irs())
def test_ir_migration_is_identity_and_idempotent_on_current_docs(ir: MusicIR) -> None:
    raw = json.loads(ir.to_json())
    once = migrate(raw)
    assert once == raw  # current-version docs are unchanged
    assert migrate(once) == once  # idempotent
    assert raw == json.loads(ir.to_json())  # input never mutated
    assert load_ir(ir.to_json()) == ir


def _has_v050_fields(ir: MusicIR) -> bool:
    return bool(ir.form) or any(
        isinstance(e, IR.NoteEvent) and e.params for t in ir.tracks for e in t.events
    )


def _downgrade_to_v040(raw: dict[str, object]) -> dict[str, object]:
    """Express a current document as schema 0.4.0: drop `MusicIR.form` and
    `NoteEvent.params`, the only fields 0.5.0 added."""
    out = json.loads(json.dumps(raw))
    out["schema_version"] = "0.4.0"
    out.pop("form")
    for t in out["tracks"]:  # type: ignore[union-attr]
        for e in t["events"]:
            if e["kind"] == "note":
                e.pop("params")
    return out


@settings(max_examples=40)
@given(music_irs())
def test_ir_v040_docs_migrate_to_current(ir: MusicIR) -> None:
    """0.4.0 -> 0.5.0 only changes the version for documents without form / note params,
    and a 0.4.0 document that already uses one of them is rejected."""
    v040 = _downgrade_to_v040(json.loads(ir.to_json()))
    up = migrate(v040)
    assert up["schema_version"] == SCHEMA_VERSION
    assert migrate(up) == up
    model = MusicIR.model_validate(up)
    assert model.form == []
    if not _has_v050_fields(ir):
        assert model == ir
    bad = json.loads(json.dumps(v040))
    bad["form"] = []
    with pytest.raises(ValueError, match="schemas before 0.5.0 have no MusicIR.form"):
        migrate(bad)
    notes = [
        (i, j)
        for i, t in enumerate(v040["tracks"])  # type: ignore[arg-type]
        for j, e in enumerate(t["events"])
        if e["kind"] == "note"
    ]
    if notes:
        i, j = notes[0]
        bad = json.loads(json.dumps(v040))
        bad["tracks"][i]["events"][j]["params"] = {}
        with pytest.raises(ValueError, match="schemas before 0.5.0 have no NoteEvent.params"):
            migrate(bad)


def _downgrade_to_v030(raw: dict[str, object]) -> dict[str, object]:
    """Express a current document as schema 0.3.0: on top of the 0.4.0 downgrade, audio
    events lose their 0.4.0 fields (whose defaults mean plain playback)."""
    out = _downgrade_to_v040(raw)
    out["schema_version"] = "0.3.0"
    for t in out["tracks"]:  # type: ignore[union-attr]
        for e in t["events"]:
            if e["kind"] == "audio":
                for k in IR.AUDIO_FIELDS_040:
                    e.pop(k)
    return out


def _without_040_audio_fields(ir: MusicIR) -> MusicIR:
    """`ir` with every 0.4.0 audio-event field and 0.5.0 field at its default (what a
    0.3.0 doc can say)."""
    return MusicIR.model_validate(migrate(_downgrade_to_v030(json.loads(ir.to_json()))))


@settings(max_examples=40)
@given(music_irs())
def test_ir_v030_docs_migrate_to_current(ir: MusicIR) -> None:
    """0.3.0 -> 0.4.0 only changes the version: the new audio fields take their defaults,
    and a 0.3.0 document that already uses one of them is rejected."""
    v030 = _downgrade_to_v030(json.loads(ir.to_json()))
    up = migrate(v030)
    assert up["schema_version"] == SCHEMA_VERSION
    assert {k: v for k, v in up.items() if k != "schema_version"} == {
        k: v for k, v in v030.items() if k != "schema_version"
    }
    assert migrate(up) == up
    model = MusicIR.model_validate(up)
    for t in model.tracks:
        for e in t.events:
            if isinstance(e, IR.AudioEvent):
                assert (e.slice, e.stretch, e.pitch, e.loop, e.reverse) == (
                    None,
                    1.0,
                    0.0,
                    False,
                    False,
                )
    audio = [
        (i, j)
        for i, t in enumerate(v030["tracks"])  # type: ignore[arg-type]
        for j, e in enumerate(t["events"])
        if e["kind"] == "audio"
    ]
    if audio:
        i, j = audio[0]
        bad = json.loads(json.dumps(v030))
        bad["tracks"][i]["events"][j]["stretch"] = 2.0
        with pytest.raises(ValueError, match="0.3.0 AudioEvent has no stretch"):
            migrate(bad)


def _downgrade_to_v020(raw: dict[str, object]) -> dict[str, object]:
    """Express a layout-free current document as schema 0.2.0: in 0.2.0, `elevation` and
    `distance` track controls could only be instrument parameters, written device-null."""
    out = _downgrade_to_v030(raw)
    out["schema_version"] = "0.2.0"
    out.pop("speakers")
    for t in out["tracks"]:  # type: ignore[union-attr]
        for c in t["controls"]:
            if c["target"] in IR.LAYOUT_TARGETS:
                c["device"] = None
    return out


@settings(max_examples=40)
@given(music_irs())
def test_ir_v020_docs_migrate_to_current(ir: MusicIR) -> None:
    """0.2.0 -> current is lossless for layout-free documents: the old device-null
    `elevation`/`distance` instrument params come back device-qualified, everything else is
    unchanged, and migrating again is a no-op."""
    assume(ir.speakers is None)
    v020 = _downgrade_to_v020(json.loads(ir.to_json()))
    up = migrate(v020)
    assert up["schema_version"] == SCHEMA_VERSION
    assert migrate(up) == up
    assert MusicIR.model_validate(up) == _without_040_audio_fields(ir)


@settings(max_examples=40)
@given(music_irs())
def test_ir_v010_docs_migrate_to_current(ir: MusicIR) -> None:
    """A 0.1.0 document (no Bus.controls / ControlCurve.device / speakers) walks the whole
    chain to the current version; the result validates and is a fixed point."""
    assume(ir.speakers is None)
    raw = _downgrade_to_v020(json.loads(ir.to_json()))
    raw["schema_version"] = "0.1.0"
    for b in raw["buses"]:  # type: ignore[union-attr]
        b.pop("controls")
    for t in raw["tracks"]:  # type: ignore[union-attr]
        for c in t["controls"]:
            c.pop("device")
    up = migrate(raw)
    assert up["schema_version"] == SCHEMA_VERSION
    assert migrate(up) == up
    model = MusicIR.model_validate(up)
    assert all(not b.controls for b in model.buses)
    for t in model.tracks:
        for c in t.controls:  # only layout targets gained a device during migration
            assert c.device == (t.instrument if c.target in IR.LAYOUT_TARGETS else None)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_ir_rejects_non_finite_floats(bad: float) -> None:
    """Non-finite floats cannot round-trip through JSON (pydantic writes them as null), so
    the IR must reject them at construction instead of producing unloadable JSON."""
    with pytest.raises(ValueError):
        IR.TempoSegment(start_beat=0, start_time=bad, bpm=60, bpm_end=60)
    with pytest.raises(ValueError):
        IR.ControlCurve(target="gain", points=[(0.0, bad)])
    with pytest.raises(ValueError):
        IR.SourceRef(beat=bad)


# ================================================================ renderer safety
def _param_strategy(p: Param) -> st.SearchStrategy[float | str | list[float]] | None:
    if p.type in ("time", "hz", "db", "num") and p.min is not None and p.max is not None:
        hi = min(p.max, 0.05) if p.type == "time" else p.max  # keep envelopes/delays tiny
        return st.floats(min_value=p.min, max_value=max(p.min, hi), allow_subnormal=False)
    if p.choices:
        return st.sampled_from(p.choices)
    if p.type == "list":
        return st.lists(st.floats(0.0, 1.0), min_size=1, max_size=6)
    return None


@st.composite
def device_params(draw: st.DrawFn, kind: str) -> dict[str, IR.ParamValue]:
    out: dict[str, IR.ParamValue] = {}
    for name, p in DEVICES[kind].items():
        s = _param_strategy(p)
        if s is not None and draw(st.booleans()):
            out[name] = draw(s)
    return out


RENDERABLE_INSTRUMENTS = sorted(k for k in DEVICES if k.startswith("synth."))
EFFECTS = sorted(k for k in DEVICES if k.startswith("fx."))
RENDER_DUR = 0.15


@st.composite
def small_irs(draw: st.DrawFn) -> MusicIR:
    kind = draw(st.sampled_from(RENDERABLE_INSTRUMENTS))
    inst = IR.DeviceDef(id="i", kind=kind, params=draw(device_params(kind)))
    fx_kinds = draw(st.lists(st.sampled_from(EFFECTS), max_size=3))
    fx = [
        IR.DeviceDef(id=f"b.{j}", kind=k, params=draw(device_params(k)))
        for j, k in enumerate(fx_kinds)
    ]
    bus = IR.Bus(id="b", effects=fx, gain_db=draw(st.floats(-24.0, 24.0)))
    evs: list[IR.NoteEvent | IR.SynthEvent | IR.AudioEvent] = [
        IR.NoteEvent(
            start=draw(st.floats(0.0, RENDER_DUR - 0.01)),
            dur=draw(st.floats(0.005, 0.1)),
            freq=draw(st.floats(20.0, 20000.0)),
            velocity=draw(vels),
        )
        for _ in range(draw(st.integers(1, 6)))
    ]
    gain = IR.ControlCurve(
        target="gain", points=[(0.0, draw(st.floats(-60.0, 12.0))), (RENDER_DUR, 12.0)]
    )
    controls = [gain]
    layout = draw(st.none() | st.sampled_from(sorted(IR.SPEAKER_PRESETS)).map(IR.speaker_layout))
    spatial = ["azimuth"] + (["elevation", "distance"] if layout else ["pan"])
    for target in draw(st.lists(st.sampled_from(spatial), unique=True)):
        lo, hi = {"azimuth": (-360.0, 360.0), "pan": (-1.0, 1.0)}.get(target) or TRAJECTORY_RANGE[
            target
        ]
        controls.append(draw(curves(target, None, st.floats(lo, hi))))
    track = IR.Track(
        id="t",
        instrument="i",
        bus="b" if draw(st.booleans()) else None,
        events=evs,
        controls=controls,
    )
    return MusicIR(
        title="prop",
        seed=draw(st.integers(0, 2**31 - 1)),
        duration=RENDER_DUR,
        channels=len(layout.speakers) if layout else draw(st.sampled_from([1, 2, 4])),
        speakers=layout,
        tempo=TempoMap(60).segments(),
        tuning=_edo(12),
        instruments=[inst],
        buses=[bus],
        tracks=[track],
        provenance=IR.Provenance(compiler="hypothesis", source_sha256="0" * 64),
    )


@settings(max_examples=25)
@given(small_irs())
def test_render_output_is_finite_and_below_ceiling(ir: MusicIR) -> None:
    res = render(ir, sr=22050, stems=False)
    assert res.mix.shape == (math.ceil(ir.duration * 22050), ir.channels)
    assert np.all(np.isfinite(res.mix))
    peak = float(np.max(np.abs(res.mix)))
    assert peak <= 10 ** (CEILING_DBFS / 20) * (1 + 1e-9)
    # Determinism: the same IR renders bit-identically.
    assert np.array_equal(render(ir, sr=22050, stems=False).mix, res.mix)
