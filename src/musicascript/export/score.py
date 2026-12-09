"""Engine-neutral score layout shared by the MusicXML and MEI writers.

From IR note events (seconds) to measures/voices of written note values:

- Times -> beats via the IR tempo map (one beat = one quarter note), then onto a grid of
  1/8 beat (32nd notes). Positions already on the grid are exact; others (triplets,
  free-time onsets) are moved to the nearest grid point and counted in the warnings, with the
  largest shift in beats. Tuplets are not written.
- Notes with the same quantised onset and end form a chord; overlapping chords go to
  separate voices (greedy, first voice that is free).
- Notes and rests are split at barlines and then spelled against the metre's beats
  (`spell_span`): compound metres (6/8, 9/8, 12/8, 6/4, ...) beat in dotted values, other
  metres in their denominator. A value that starts off the beat is tied at the next beat, so
  the beat stays visible (in 6/8 a note from the 2nd to the 5th eighth is a quarter tied to
  an eighth, not a dotted quarter across the middle of the bar); whole beats are joined into
  one value where one exists; and in metres of four or more beats (4/4, 12/8, ...) only a
  value starting on the downbeat may cross the middle of the bar. Values come from whole to
  32nd, dotted or not, tied. Irregular groupings (5/8 as 2+3, ...) are not inferred: such
  metres beat in their denominator.
- `meter` comes from the IR; without one (or with a denominator that is not 1..32 and a power
  of two) 4/4 is used as a notational frame and that is reported.
- Pitches keep their exact deviation from the 12-semitone grid as a fractional alteration
  (1-cent resolution); see `pitch.spell`.
- A note whose written octave falls outside `OCTAVE_RANGE` (0..9) cannot be written as a
  MusicXML `<octave>`, and the MEI writer uses the same range: the note is left out of the
  score (its time becomes rest) and counted in the warnings, with the first few such notes
  named (#137). A part left with no notes is dropped; if no note is left at all the score has
  no parts and the writers skip it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR, NoteEvent

from .pitch import Spelling, midi_float, spell
from .timing import TempoReader

DIV = 8  # grid units (divisions) per quarter note: 32nd-note resolution
NOTE_VALUES: list[tuple[int, str, int]] = [
    (48, "whole", 1),
    (32, "whole", 0),
    (24, "half", 1),
    (16, "half", 0),
    (12, "quarter", 1),
    (8, "quarter", 0),
    (6, "eighth", 1),
    (4, "eighth", 0),
    (3, "16th", 1),
    (2, "16th", 0),
    (1, "32nd", 0),
]
_EPS = 1e-6
# Written octaves the score can hold (4 = the octave that starts at middle C). MusicXML: the
# `octave` simple type of the XSD bundled with music21 10.5.2 (`music21/musicxml/musicxml.xsd`,
# "Version 2.0 Strict Beta 1", 2008) is xs:integer 0..9; the MusicXML 4.0 XSD this writer
# targets is not available locally [verify]. MEI's octave range has not been checked against
# its schema either [verify] (docs/ARCHITECTURE.md, Export); the MEI writer uses this range.
OCTAVE_RANGE = (0, 9)
_OUT_OF_RANGE_SHOWN = 3  # notes named in the out-of-range warning


@dataclass
class Item:
    dur: int  # grid units
    type: str  # whole, half, quarter, eighth, 16th, 32nd ("" for a measure rest)
    dots: int
    pitches: list[Spelling]  # empty = rest
    tie_start: bool = False
    tie_stop: bool = False
    measure_rest: bool = False

    @property
    def is_rest(self) -> bool:
        return not self.pitches


@dataclass
class TempoMark:
    offset: int  # grid units from the measure start
    bpm: float
    ramp_to: float | None = None  # target tempo of a ramp starting here


@dataclass
class Measure:
    number: int
    voices: list[list[Item]]  # voices[v] may be empty (voice absent in this measure)
    tempo: list[TempoMark] = field(default_factory=list)


@dataclass
class Part:
    id: str
    clef: tuple[str, int]  # (sign, line)
    measures: list[Measure]
    voices: int


@dataclass
class Score:
    title: str
    meter: tuple[int, int]
    measure_units: int
    parts: list[Part]
    warnings: list[str]
    details: dict[str, Any]
    microtonal_notes: int
    max_abs_alter: float
    out_of_range_notes: int = 0  # left out: written octave outside OCTAVE_RANGE (#137)
    # the warning (also in `warnings`) that counts and names those notes; "" when none (#147)
    out_of_range_warning: str = ""


def has_notes(ir: MusicIR) -> bool:
    return any(isinstance(e, NoteEvent) for t in ir.tracks for e in t.events)


def no_writable_notes(score: Score) -> str:
    """Why a score with no parts left (every note outside OCTAVE_RANGE) is not written."""
    lo, hi = OCTAVE_RANGE
    return (
        f"all {score.out_of_range_notes} note(s) lie outside the written octave range "
        f"{lo}..{hi}, so a staff-notation score would be empty"
    )


# Largest notated meter count (#147). The IR model does not bound `meter`, and a hand-written IR
# with meter (1000000, 4) made one measure a million beats long, so laying out the score (run
# before every score format) took minutes. Bounded here rather than in the IR model, so every
# valid 0.6.0 document stays valid (no version change); a larger count falls back to the 4/4
# frame with a warning, like any other meter that cannot be notated. 255 is the language's own
# bound (LANGUAGE_SPEC MS215) and the largest count a MIDI time signature can hold.
MAX_METER_COUNT = 255


def _meter(ir: MusicIR, warnings: list[str]) -> tuple[int, int]:
    if ir.meter is None:
        warnings.append("the IR declares no meter; 4/4 is used as a notational frame only")
        return 4, 4
    n, d = ir.meter
    if 1 <= n <= MAX_METER_COUNT and 1 <= d <= 32 and d & (d - 1) == 0:
        return n, d
    warnings.append(f"meter {n}/{d} cannot be notated as a time signature; 4/4 used instead")
    return 4, 4


def decompose(units: int) -> list[tuple[int, str, int]]:
    """Greedy split of a duration into note values, largest first (no metric context)."""
    out: list[tuple[int, str, int]] = []
    while units > 0:
        v = next(nv for nv in NOTE_VALUES if nv[0] <= units)
        out.append(v)
        units -= v[0]
    return out


_VALUE_UNITS = {nv[0] for nv in NOTE_VALUES}


def beat_units(meter: tuple[int, int]) -> int:
    """Grid units of one beat: dotted in compound metres (numerator a multiple of 3, > 3)."""
    n, d = meter
    unit = DIV * 4 // d
    return 3 * unit if n % 3 == 0 and n > 3 else unit


def spell_span(a: int, b: int, meter: tuple[int, int]) -> list[tuple[int, str, int]]:
    """Note values for the span `[a, b)` of one measure (offsets from its start, grid units).

    Splits at the beats of `meter` (see the module doc): an off-beat start runs to the next
    beat, an off-beat end starts at the last beat before it, and the whole beats between are
    joined into the largest single values that do not cross the middle of a bar of four or
    more beats (unless they start on the downbeat). The values add up to `b - a` exactly.
    """
    beat = beat_units(meter)
    n_beats = meter[0] * DIV * 4 // meter[1] // beat
    half = n_beats // 2 * beat if n_beats >= 4 and n_beats % 2 == 0 else None
    first = -(-a // beat) * beat  # first beat at or after a
    last = b // beat * beat  # last beat at or before b
    if first >= last:  # inside one beat (or crossing one beat boundary without a whole beat)
        if a // beat == (b - 1) // beat:
            return decompose(b - a)
        return decompose(first - a) + decompose(b - first)
    out = decompose(first - a)
    pos = first
    while pos < last:
        joinable = [
            e
            for e in range(pos + beat, last + 1, beat)
            if e - pos in _VALUE_UNITS and (half is None or pos == 0 or not pos < half < e)
        ]
        # a beat with no single value of its own (e.g. 6/1) is still split exactly below
        end = max(joinable, default=pos + beat)
        out += decompose(end - pos)
        pos = end
    return out + decompose(b - last)


def build_score(ir: MusicIR) -> Score:
    """Lay out the note events of `ir`. Call only when `has_notes(ir)`."""
    warnings: list[str] = []
    tempo = TempoReader(ir.tempo)
    warnings += tempo.warnings
    meter = _meter(ir, warnings)
    mu = meter[0] * DIV * 4 // meter[1]

    moved_on, moved_len, max_shift, n_notes, micro, max_alter = 0, 0, 0.0, 0, 0, 0.0
    out_of_range: list[str] = []  # one short description per note left out (#137)
    parts_raw: list[tuple[str, dict[tuple[int, int], list[Spelling]], list[float]]] = []
    for t in ir.tracks:
        notes = [e for e in t.events if isinstance(e, NoteEvent)]
        if not notes:
            continue
        groups: dict[tuple[int, int], list[Spelling]] = {}
        midis: list[float] = []
        for e in notes:
            sp = spell(e.freq, e.label)
            if not OCTAVE_RANGE[0] <= sp.octave <= OCTAVE_RANGE[1]:
                out_of_range.append(
                    f"track '{shorten(t.id)}' at {e.start:g} s, {e.freq:.6g} Hz "
                    f"(octave {sp.octave})"
                )
                continue
            b0 = tempo.beats(e.start) * DIV
            b1 = tempo.beats(e.start + e.dur) * DIV
            q0, q1 = round(b0), round(b1)
            if q1 <= q0:
                q1 = q0 + 1
            if abs(b0 - q0) > _EPS:
                moved_on += 1
            if abs((b1 - b0) - (q1 - q0)) > _EPS:
                moved_len += 1
            max_shift = max(max_shift, abs(b0 - q0) / DIV, abs(b1 - q1) / DIV)
            n_notes += 1
            micro += sp.microtonal
            max_alter = max(max_alter, abs(sp.alter))
            midis.append(midi_float(e.freq))
            g = groups.setdefault((q0, q1), [])
            if sp not in g:
                g.append(sp)
        if groups:
            parts_raw.append((t.id, groups, midis))

    oor_warning = ""
    if out_of_range:
        shown = "; ".join(out_of_range[:_OUT_OF_RANGE_SHOWN])
        more = len(out_of_range) - _OUT_OF_RANGE_SHOWN
        oor_warning = (
            f"{len(out_of_range)} note(s) lie outside the written octave range "
            f"{OCTAVE_RANGE[0]}..{OCTAVE_RANGE[1]} and were left out of the score (e.g. {shown}"
            + (f"; and {more} more" if more > 0 else "")
            + ")"
        )
        warnings.append(oor_warning)
    if not parts_raw:
        empty: dict[str, Any] = {"notes": 0, "notes_out_of_octave_range": len(out_of_range)}
        return Score(
            ir.title, meter, mu, [], warnings, empty, 0, 0.0, len(out_of_range), oor_warning
        )

    total = max(q1 for _, g, _ in parts_raw for (_, q1) in g)
    n_measures = max(1, math.ceil(total / mu))
    marks = _tempo_marks(tempo, mu, n_measures)

    parts: list[Part] = []
    for pid, groups, midis in parts_raw:
        voices: list[list[tuple[int, int, list[Spelling]]]] = []
        for (q0, q1), ps in sorted(groups.items()):
            ps.sort(key=lambda s: (s.octave, "CDEFGAB".index(s.step), s.alter))
            for v in voices:
                if v[-1][1] <= q0:
                    v.append((q0, q1, ps))
                    break
            else:
                voices.append([(q0, q1, ps)])
        measures = [
            Measure(k + 1, [[] for _ in voices], [m for m in marks if m[0] == k][0][1])
            for k in range(n_measures)
        ]
        for vi, segs in enumerate(voices):
            _layout_voice(vi, segs, measures, mu, n_measures * mu, meter)
        midis.sort()
        clef = ("F", 4) if midis[len(midis) // 2] < 60 else ("G", 2)
        parts.append(Part(pid, clef, measures, len(voices)))

    if moved_on or moved_len:
        warnings.append(
            f"{moved_on} onset(s) and {moved_len} duration(s) are not on the 32nd-note grid "
            f"(e.g. tuplets or free time) and were moved to it (largest shift "
            f"{max_shift:.4g} beat); tuplets are not notated"
        )
    if any(p.ramp > 0 for p in tempo.pieces):
        warnings.append(
            "tempo ramps are notated as the start tempo plus 'accel.'/'rit.'; "
            "the exact curve is not representable"
        )
    details: dict[str, Any] = {
        "divisions_per_quarter": DIV,
        "beat_unit": "quarter note",
        "meter": f"{meter[0]}/{meter[1]}",
        "measures": n_measures,
        "parts": {p.id: {"voices": p.voices} for p in parts},
        "notes": n_notes,
        "onsets_moved_to_grid": moved_on,
        "durations_moved_to_grid": moved_len,
        "microtonal_notes": micro,
    }
    if out_of_range:  # only then: reports of pieces in range stay byte-identical
        details["notes_out_of_octave_range"] = len(out_of_range)
    return Score(
        ir.title,
        meter,
        mu,
        parts,
        warnings,
        details,
        micro,
        max_alter,
        len(out_of_range),
        oor_warning,
    )


def _tempo_marks(tempo: TempoReader, mu: int, n_measures: int) -> list[tuple[int, list[TempoMark]]]:
    by: dict[int, list[TempoMark]] = {k: [] for k in range(n_measures)}
    for p in tempo.pieces:
        u = round(p.start_beat * DIV)
        k = u // mu
        if k in by:
            by[k].append(TempoMark(u - k * mu, p.bpm0, p.bpm1 if p.ramp > 0 else None))
        if 0 < p.ramp < p.span:  # a ramp cut by the next segment has no end mark of its own
            u = round((p.start_beat + p.ramp) * DIV)
            k = u // mu
            if k in by:
                by[k].append(TempoMark(u - k * mu, p.bpm1))
    return sorted(by.items())


def _layout_voice(
    vi: int,
    segs: list[tuple[int, int, list[Spelling]]],
    measures: list[Measure],
    mu: int,
    total: int,
    meter: tuple[int, int],
) -> None:
    timeline: list[tuple[int, int, list[Spelling]]] = []
    pos = 0
    for q0, q1, ps in segs:
        if q0 > pos:
            timeline.append((pos, q0, []))
        timeline.append((q0, q1, ps))
        pos = q1
    if pos < total:
        timeline.append((pos, total, []))

    for s0, s1, ps in timeline:
        pieces: list[tuple[int, int, int]] = []  # (measure index, start, end)
        a = s0
        while a < s1:
            k = a // mu
            b = min(s1, (k + 1) * mu)
            pieces.append((k, a, b))
            a = b
        for pi, (k, a, b) in enumerate(pieces):
            vals = spell_span(a - k * mu, b - k * mu, meter)
            for vj, (units, typ, dots) in enumerate(vals):
                first = pi == 0 and vj == 0
                last = pi == len(pieces) - 1 and vj == len(vals) - 1
                measures[k].voices[vi].append(
                    Item(
                        units,
                        typ,
                        dots,
                        list(ps),
                        tie_start=bool(ps) and not last,
                        tie_stop=bool(ps) and not first,
                    )
                )
    for m in measures:
        items = m.voices[vi]
        if all(it.is_rest for it in items):
            m.voices[vi] = [Item(mu, "", 0, [], measure_rest=True)] if vi == 0 else []
