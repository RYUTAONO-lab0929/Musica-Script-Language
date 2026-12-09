"""Fugue and canon construction (MS-033, issue #15): answers, countersubject search, episode
sequencing, fugal expositions and canons, emitted as Music IR and validated by the
`common_practice.chorale` ruleset (MS-031, #13).

Scope: these are tonal (common-practice / baroque) tools on a 12-EDO grid. Every public
entry point takes `style` and `tuning` and raises `RulesetScopeError` when the style is not
one of `COMMON_PRACTICE_STYLES` or the tuning is not `edo12`; `subject_from_track` applies
the same gate to an existing IR. Pitches are 12-EDO step numbers in MIDI numbering (C4 = 60,
A4 = 69 = `reference_hz`); durations are beats (`Fraction`). The output is Music IR (one
track per voice, frequencies in Hz); MIDI numbers are only the internal search grid.

Modelling choices (none of these is a citation; see docs/THEORY_ENGINE.md):

- Real answer: the subject transposed up a perfect fifth (7 semitones), exactly.
- Tonal answer: the *head* of the subject is its longest opening run of notes on the tonic or
  dominant pitch class. Inside the head, a dominant is answered by the tonic (up a fourth)
  and a tonic by the dominant (up a fifth); every later note is transposed up a fifth.
  `answer(kind="auto")` gives a tonal answer iff the head contains the dominant. E.g. in C
  major G A B C is answered C E F# G (only the opening G is mutated). A subject made only of
  tonic and dominant notes has no non-head part: `exposition` then raises `TheoryError`
  (no countersubject can fit), use `answer_kind="real"`.
- Countersubject: searched once (`counterpoint.search_line`) against *every* entry it will
  accompany in the exposition at the same time (answer and subject versions, above and
  below), with fifths and fourths against the partner treated as dissonances and at most an
  octave between the two lines, so the same line works in invertible counterpoint at the
  octave. It is silent only during the tonal head of the answer (rounded up to a beat) and
  never rests otherwise. Rhythm: one note per beat where the partner moves in shorter
  values, else two; if that fails, two per beat, then one per beat. If no rhythm works the
  call raises `SearchFailed` (some entry orders put the countersubject voice too far from its
  partners, e.g. the bass under a soprano answer).
- Free counterpoint: quarter notes (one per beat), searched voice by voice against all
  voices already placed; at most a quarter of its notes may be rests (`rest_notes` in
  `search`). If no line satisfies the hard constraints, that voice rests for that entry and
  the result lists it in `rests`.
- Bounds: `SearchLimits.max_nodes` and `max_seconds` bound the whole call (one shared
  `SearchBudget` for every search and retry; `result.nodes` is the total).
- Episode: the opening `fragment_beats` of the subject, in the voice that entered first,
  repeated `repeats` times, each repetition moved by `step` scale degrees (diatonic
  sequence); the other voices are free counterpoint.
- Minor keys use the harmonic-minor scale for answers, countersubjects and episodes, with no
  melodic augmented second; canons use the natural-minor scale so that diatonic imitation
  stays inside one seven-note scale (leader notes outside it keep their alteration).
- Inputs are checked at the edge (`TheoryError`): pitches are MIDI numbers 0-127, bpm finite
  in (0, 1000], seeds and counts integers, sequence steps within an octave.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any, Literal

from musicascript.echo import shorten
from musicascript.ir.models import (
    DeviceDef,
    Event,
    MusicIR,
    NoteEvent,
    Provenance,
    SourceRef,
    TempoSegment,
    Track,
    Tuning,
)
from musicascript.theory.core import (
    RulesetScopeError,
    TheoryError,
    style_in_scope,
    style_scope_hint,
    style_tags,
)
from musicascript.theory.counterpoint import (
    Derived,
    FixedVoice,
    LineProblem,
    SearchBudget,
    SearchFailed,
    SearchLimits,
    SearchStats,
    World,
    search_line,
)
from musicascript.theory.engine import validate
from musicascript.theory.harmony import COMMON_PRACTICE_STYLES, Key, parse_key
from musicascript.theory.rulesets.chorale import VOICE_RANGES
from musicascript.theory.view import ScoreView, midi_name, tuning_key
from musicascript.tuning import parse_note

GENERATOR_ID = "musicascript.theory.fugue"
VALIDATION_RULESET = "common_practice.chorale"
SATB = ("soprano", "alto", "tenor", "bass")
MAJOR = (0, 2, 4, 5, 7, 9, 11)
HARMONIC_MINOR = (0, 2, 3, 5, 7, 8, 11)
NATURAL_MINOR = (0, 2, 3, 5, 7, 8, 10)
MAX_TICKS_PER_BEAT = 8
MAX_BEATS = 512
MAX_BPM = 1000.0  # TempoSegment limit
MAX_STEPS = 70  # diatonic steps (10 octaves)
MAX_SEQUENCE_STEP = 7  # an episode moves by at most an octave per repetition

ScaleVariant = Literal["harmonic", "natural"]
AnswerKind = Literal["auto", "real", "tonal"]


# ------------------------------------------------------------------------ basic types
@dataclass(frozen=True)
class Tone:
    """One note (`pitch` = 12-EDO step, MIDI numbering) or rest (`pitch` None), in beats."""

    pitch: int | None
    beats: Fraction

    def to_dict(self) -> dict[str, Any]:
        return {
            "pitch": None if self.pitch is None else midi_name(self.pitch),
            "midi": self.pitch,
            "beats": str(self.beats),
        }


Line = tuple[Tone, ...]


def _int(name: str, value: object, lo: int, hi: int) -> int:
    """`value` as an int in [lo, hi] (bool and non-integers rejected) or TheoryError."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TheoryError(f"{name} must be an integer, got {value!r}")
    if not lo <= value <= hi:
        raise TheoryError(f"{name} must be in [{lo}, {hi}], got {value}")
    return value


def _bpm(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TheoryError(f"bpm must be a number, got {value!r}")
    if not (math.isfinite(value) and 0 < value <= MAX_BPM):
        raise TheoryError(f"bpm must be finite and in (0, {MAX_BPM}], got {value!r}")
    return float(value)


def _pitch(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            pc, octave = parse_note(value)
        except ValueError as e:
            raise TheoryError(str(e)) from None
        value = 12 * (octave + 1) + pc
    return _int("pitch (MIDI number)", value, 0, 127)


def as_beats(value: object) -> Fraction:
    """Exact beats from an int, Fraction, decimal float (0.5 -> 1/2) or string ("3/2")."""
    if isinstance(value, bool) or not isinstance(value, int | float | str | Fraction):
        raise TheoryError(f"duration must be a number, got {value!r}")
    try:
        return Fraction(str(value)) if isinstance(value, float) else Fraction(value)
    except (ValueError, ZeroDivisionError) as e:
        raise TheoryError(f"bad duration {value!r}: {e}") from None


def make_line(notes: Sequence[tuple[int | str | None, object]]) -> Line:
    """Line from (pitch, beats) pairs; pitch is a MIDI number 0-127, a name like "F#4", or
    None (rest)."""
    out: list[Tone] = []
    for item in notes:
        if not (isinstance(item, tuple | list) and len(item) == 2):
            raise TheoryError(f"each note must be a (pitch, beats) pair, got {item!r}")
        p, d = item
        beats = as_beats(d)
        if beats <= 0:
            raise TheoryError(f"duration must be positive, got {d!r}")
        out.append(Tone(_pitch(p), beats))
    if not out:
        raise TheoryError("a line needs at least one note")
    if sum((t.beats for t in out), Fraction(0)) > MAX_BEATS:
        raise TheoryError(f"line longer than {MAX_BEATS} beats")
    return tuple(out)


def line_beats(line: Line) -> Fraction:
    return sum((t.beats for t in line), Fraction(0))


def _transpose(line: Line, semitones: int) -> Line:
    return tuple(Tone(None if t.pitch is None else t.pitch + semitones, t.beats) for t in line)


def check_scope(style: object = "baroque", tuning: str = "edo12") -> None:
    """Raise `RulesetScopeError` unless `style` is a common-practice tag and `tuning` 12-EDO."""
    if tuning != "edo12":
        raise RulesetScopeError(
            "fugue/canon construction is scoped to 12-EDO tonal music; "
            f"got tuning {shorten(repr(tuning))}"
        )
    if not style_in_scope(style, COMMON_PRACTICE_STYLES):
        raise RulesetScopeError(
            f"fugue/canon construction is scoped to styles {sorted(COMMON_PRACTICE_STYLES)}, "
            f"but style {shorten(repr(style))} was requested{style_scope_hint(style)}"
        )


def _style_meta(style: object) -> dict[str, str | list[str]]:
    """`meta.style` of a generated piece: one tag as a string, several (all common-practice
    tags, `check_scope` ensures it) as a sorted list of tags (IR 0.6.0)."""
    tags = style_tags(style)
    if not tags:
        return {}
    return {"style": next(iter(tags)) if len(tags) == 1 else sorted(tags)}


def _key(key: str | Key) -> Key:
    return key if isinstance(key, Key) else parse_key(key)


def dominant_key(key: Key) -> Key:
    return Key((key.tonic + 7) % 12, key.mode)


def scale_of(key: Key, variant: ScaleVariant = "harmonic") -> tuple[int, ...]:
    if key.mode == "major":
        return MAJOR
    return HARMONIC_MINOR if variant == "harmonic" else NATURAL_MINOR


def _degree(pitch: int, key: Key, scale: tuple[int, ...]) -> tuple[int, int]:
    """(scale degree counted from the tonic of octave 0, chromatic alteration).

    With the harmonic-minor scale (fugues, episodes) the 6th and 7th degrees of minor exist
    in two forms (natural / raised); either form is read as that degree without alteration,
    so it moves as the scale's own form of the degree it lands on. Every other note outside
    the scale (and, with the natural-minor scale used for canons, every note outside it)
    keeps its alteration from the scale note below it."""
    octave, pc = divmod(pitch - key.tonic, 12)
    if scale == HARMONIC_MINOR and pc in (8, 9, 10, 11):
        return octave * 7 + (5 if pc in (8, 9) else 6), 0
    idx = max(i for i, s in enumerate(scale) if s <= pc)
    return octave * 7 + idx, pc - scale[idx]


def _from_degree(degree: int, alteration: int, key: Key, scale: tuple[int, ...]) -> int:
    octave, idx = divmod(degree, 7)
    return key.tonic + 12 * octave + scale[idx] + alteration


def _midi_out(pitch: int, what: str) -> int:
    """`pitch` unchanged if it is a MIDI number 0-127, else TheoryError naming `what`."""
    if not 0 <= pitch <= 127:
        raise TheoryError(f"{what} leaves the MIDI range 0-127 (pitch {pitch})")
    return pitch


def _shift(pitch: int, steps: int, k: Key, variant: ScaleVariant) -> int:
    """`diatonic_shift` without range checks (callers check the final pitch)."""
    sc = scale_of(k, variant)
    deg, alt = _degree(pitch, k, sc)
    return _from_degree(deg + steps, alt, k, sc)


def _invert(pitch: int, axis: int, k: Key, variant: ScaleVariant) -> int:
    """`diatonic_invert` without range checks (callers check the final pitch)."""
    sc = scale_of(k, variant)
    deg, alt = _degree(pitch, k, sc)
    adeg, _ = _degree(axis, k, sc)
    return _from_degree(2 * adeg - deg, -alt, k, sc)


def diatonic_shift(
    pitch: int, steps: int, key: str | Key, variant: ScaleVariant = "harmonic"
) -> int:
    """Move `pitch` by `steps` scale degrees (a chromatic note keeps its alteration).

    `pitch` and the result must be MIDI numbers 0-127 (`TheoryError` otherwise)."""
    _int("pitch (MIDI number)", pitch, 0, 127)
    _int("steps", steps, -MAX_STEPS, MAX_STEPS)
    out = _shift(pitch, steps, _key(key), variant)
    return _midi_out(out, f"diatonic_shift({pitch}, {steps})")


def diatonic_invert(
    pitch: int, axis: int, key: str | Key, variant: ScaleVariant = "harmonic"
) -> int:
    """Mirror `pitch` around the scale degree of `axis` (diatonic inversion).

    `pitch`, `axis` and the result must be MIDI numbers 0-127 (`TheoryError` otherwise)."""
    _int("pitch (MIDI number)", pitch, 0, 127)
    _int("axis (MIDI number)", axis, 0, 127)
    out = _invert(pitch, axis, _key(key), variant)
    return _midi_out(out, f"diatonic_invert({pitch}, axis {axis})")


# ------------------------------------------------------------------------ answers
@dataclass(frozen=True)
class Answer:
    kind: Literal["real", "tonal"]
    line: Line
    head: int  # number of opening notes answered tonally (0 for a real answer)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "head": self.head, "notes": [t.to_dict() for t in self.line]}


def real_answer(subject: Line) -> Line:
    """The subject transposed up a perfect fifth."""
    return _transpose(subject, 7)


def subject_head(subject: Line, key: str | Key) -> int:
    """Length of the opening run of notes on the tonic or dominant pitch class."""
    k = _key(key)
    n = 0
    for t in subject:
        if t.pitch is None or k.degree(t.pitch % 12) not in (0, 7):
            break
        n += 1
    return n


def tonal_answer(subject: Line, key: str | Key) -> Answer:
    """Tonal answer: dominant <-> tonic exchanged in the head, the rest up a fifth."""
    k = _key(key)
    head = subject_head(subject, k)
    out: list[Tone] = []
    for i, t in enumerate(subject):
        if t.pitch is None:
            out.append(t)
        elif i < head and k.degree(t.pitch % 12) == 7:
            out.append(Tone(t.pitch + 5, t.beats))  # 5^ -> 1^ (up a fourth)
        else:
            out.append(Tone(t.pitch + 7, t.beats))  # 1^ -> 5^ and the rest: up a fifth
    has_dominant = any(t.pitch is not None and k.degree(t.pitch % 12) == 7 for t in subject[:head])
    return Answer("tonal" if has_dominant else "real", tuple(out), head if has_dominant else 0)


def answer(
    subject: Line,
    key: str | Key,
    kind: AnswerKind = "auto",
    *,
    style: object = "baroque",
    tuning: str = "edo12",
) -> Answer:
    """Real or tonal answer. `auto`: tonal iff the subject's head contains the dominant."""
    check_scope(style, tuning)
    if kind == "real":
        return Answer("real", real_answer(subject), 0)
    tonal = tonal_answer(subject, key)
    if kind == "tonal" or tonal.kind == "tonal":
        return tonal
    return Answer("real", real_answer(subject), 0)


def sequence(
    fragment: Line,
    key: str | Key,
    *,
    repeats: int = 3,
    step: int = -1,
    variant: ScaleVariant = "harmonic",
    style: object = "baroque",
    tuning: str = "edo12",
) -> Line:
    """Diatonic sequence: `fragment` and `repeats - 1` copies, each `step` degrees further.

    Every pitch of the result must be a MIDI number 0-127 (`TheoryError` otherwise)."""
    check_scope(style, tuning)
    _int("repeats", repeats, 1, 16)
    _int("step", step, -MAX_SEQUENCE_STEP, MAX_SEQUENCE_STEP)
    k = _key(key)
    out: list[Tone] = []
    for r in range(repeats):
        for t in fragment:
            p = None
            if t.pitch is not None:
                p = _midi_out(
                    _shift(t.pitch, r * step, k, variant),
                    f"sequence (repeat {r + 1} of {repeats}, step {step})",
                )
            out.append(Tone(p, t.beats))
    return tuple(out)


def subject_from_track(ir: MusicIR, track: str) -> Line:
    """A subject read from an IR track's melodic line (12-EDO common-practice scope only).

    Onsets and durations must lie on a grid of 1/8 beat (within 1e-6 beat); anything else
    raises `TheoryError` instead of being rounded. Gaps between notes become rests; a note
    cut short by the next onset ends there."""
    tk = tuning_key(ir.tuning)
    style = ir.meta.get("style")
    if tk != "edo12" or not style_in_scope(style, COMMON_PRACTICE_STYLES):
        raise RulesetScopeError(
            "reading a fugue subject is scoped to 12-EDO music in styles "
            f"{sorted(COMMON_PRACTICE_STYLES)}; this piece uses {tk} and style "
            f"{shorten(repr(style))}{style_scope_hint(style)}"
        )
    if len(ir.tempo) != 1 or ir.tempo[0].bpm != ir.tempo[0].bpm_end:
        raise TheoryError("subject_from_track needs a single constant tempo")
    bpm = ir.tempo[0].bpm
    view = ScoreView(ir)
    view.require_reference()
    notes = view.track(track).melodic_line()
    if not notes:
        raise TheoryError(f"track {shorten(repr(track))} has no notes")

    def grid(seconds: float, what: str) -> Fraction:
        beats = seconds * bpm / 60
        q = Fraction(round(beats * MAX_TICKS_PER_BEAT), MAX_TICKS_PER_BEAT)
        if abs(float(q) - beats) > 1e-6:
            raise TheoryError(
                f"{what} of {shorten(repr(track))} ({beats:.6g} beats) is not on a "
                f"1/{MAX_TICKS_PER_BEAT}-"
                "beat grid; not rounded"
            )
        return q

    out: list[tuple[int | None, object]] = []
    for i, n in enumerate(notes):
        if not n.on_12edo_grid:
            raise TheoryError(
                f"note {i} of {shorten(repr(track))} is off the 12-EDO grid; not rounded"
            )
        start = grid(n.start, f"onset of note {i}")
        end = grid(min(n.end, notes[i + 1].start) if i + 1 < len(notes) else n.end, f"note {i}")
        if i == 0 and start > 0:
            out.append((None, start))
        out.append((n.midi, end - start))
        if i + 1 < len(notes):
            gap = grid(notes[i + 1].start, f"onset of note {i + 1}") - end
            if gap > 0:
                out.append((None, gap))
    return make_line(out)


# ------------------------------------------------------------------------ texture
@dataclass
class _Texture:
    voices: tuple[str, ...]
    ticks: int
    tpb: int
    pitch: dict[str, list[int | None]] = field(default_factory=dict)
    onset: dict[str, list[bool]] = field(default_factory=dict)
    role: dict[str, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for v in self.voices:
            self.pitch[v] = [None] * self.ticks
            self.onset[v] = [False] * self.ticks
            self.role[v] = [""] * self.ticks

    def place(self, voice: str, t0: int, line: Line, role: str) -> None:
        t = t0
        for tone in line:
            d = _ticks(tone.beats, self.tpb)
            for k in range(d):
                if t + k < self.ticks:
                    self.pitch[voice][t + k] = tone.pitch
                    self.onset[voice][t + k] = k == 0 and tone.pitch is not None
                    self.role[voice][t + k] = role
            t += d

    def place_pitches(
        self, voice: str, t0: int, durs: Sequence[int], pitches: Sequence[int | None], role: str
    ) -> None:
        line = tuple(Tone(p, Fraction(d, self.tpb)) for p, d in zip(pitches, durs, strict=True))
        self.place(voice, t0, line, role)

    def fixed(self, voice: str, end: int) -> FixedVoice:
        return FixedVoice(tuple(self.pitch[voice][:end]), tuple(self.onset[voice][:end]))

    def history(self, active: str, t0: int) -> dict[tuple[str, str], tuple[int, int]]:
        """Last common sonority before t0 of `active` with every other voice."""
        out: dict[tuple[str, str], tuple[int, int]] = {}
        for other in self.voices:
            if other == active:
                continue
            for t in range(t0 - 1, -1, -1):
                pa, po = self.pitch[active][t], self.pitch[other][t]
                if pa is not None and po is not None:
                    a, b = sorted((active, other))
                    out[(a, b)] = (pa, po) if a == active else (po, pa)
                    break
        return out

    def to_ir(self, title: str, bpm: float, key: Key, meta: dict[str, Any], seed: int) -> MusicIR:
        spb = 60.0 / bpm
        tracks: list[Track] = []
        for v in self.voices:
            events: list[Event] = []
            pitches, onsets, roles = self.pitch[v], self.onset[v], self.role[v]
            t = 0
            while t < self.ticks:
                p = pitches[t]
                if p is None or not onsets[t]:
                    t += 1
                    continue
                e = t + 1
                while e < self.ticks and not onsets[e] and pitches[e] == p:
                    e += 1
                beat = t / self.tpb
                events.append(
                    NoteEvent(
                        start=beat * spb,
                        dur=(e - t) / self.tpb * spb,
                        freq=440.0 * 2.0 ** ((p - 69) / 12.0),
                        label=midi_name(p),
                        velocity=0.8 if roles[t] in ("subject", "answer") else 0.65,
                        params={"role": roles[t]} if roles[t] else {},
                        source=SourceRef(beat=beat),
                    )
                )
                t = e
            tracks.append(Track(id=v, instrument="organ", events=events))
        total = self.ticks / self.tpb * spb
        return MusicIR(
            title=title,
            seed=seed,
            duration=total + 1.0,
            tempo=[TempoSegment(start_beat=0, start_time=0, bpm=bpm, bpm_end=bpm)],
            tuning=Tuning(kind="edo", reference_hz=440.0, divisions=12),
            instruments=[
                DeviceDef(
                    id="organ",
                    kind="synth.additive",
                    params={"partials": [1.0, 0.45, 0.25, 0.12], "attack": 0.02, "release": 0.12},
                )
            ],
            tracks=tracks,
            meta={"key": key.name, **meta},
            provenance=Provenance(
                compiler=GENERATOR_ID,
                source_sha256="",
                notes=["generated by musicascript.theory.fugue (no source text)"],
            ),
        )


def _ticks(beats: Fraction, tpb: int) -> int:
    t = beats * tpb
    if t.denominator != 1:
        raise TheoryError(f"duration {beats} beats is not on a 1/{tpb}-beat grid")
    return int(t)


def _ticks_per_beat(line: Line) -> int:
    tpb = 2
    for t in line:
        tpb = tpb * t.beats.denominator // math.gcd(tpb, t.beats.denominator)
    if tpb > MAX_TICKS_PER_BEAT:
        raise TheoryError(f"durations need a 1/{tpb}-beat grid; at most 1/{MAX_TICKS_PER_BEAT}")
    return tpb


def _octave_for(line: Line, voice: str) -> int:
    lo, hi = VOICE_RANGES[voice]
    pitches = [t.pitch for t in line if t.pitch is not None]
    center = (lo + hi) / 2

    def score(k: int) -> tuple[int, float]:
        out = sum(max(0, lo - (p + 12 * k)) + max(0, p + 12 * k - hi) for p in pitches)
        return out, abs(sum(pitches) / len(pitches) + 12 * k - center)

    return 12 * min(range(-5, 6), key=score)


def _domain(
    lo: int, hi: int, keys: Callable[[int], Key], variant: ScaleVariant, rests: bool = False
) -> Callable[[int, int], list[int | None]]:
    def dom(_i: int, start: int) -> list[int | None]:
        k = keys(start)
        pcs = {(k.tonic + s) % 12 for s in scale_of(k, variant)}
        out: list[int | None] = [p for p in range(lo, hi + 1) if p % 12 in pcs]
        return [*out, None] if rests else out

    return dom


def _aug2(key: Key) -> frozenset[frozenset[int]]:
    if key.mode != "minor":
        return frozenset()
    return frozenset({frozenset({(key.tonic + 8) % 12, (key.tonic + 11) % 12})})


# ------------------------------------------------------------------------ exposition
@dataclass(frozen=True)
class Entry:
    voice: str
    kind: Literal["subject", "answer"]
    start_beat: Fraction
    transposition: int  # semitones added to the subject/answer as given

    def to_dict(self) -> dict[str, Any]:
        return {
            "voice": self.voice,
            "kind": self.kind,
            "start_beat": str(self.start_beat),
            "transposition": self.transposition,
        }


@dataclass(frozen=True)
class FugueResult:
    ir: MusicIR
    report: dict[str, Any]
    answer: Answer
    countersubject: Line
    entries: tuple[Entry, ...]
    search: tuple[dict[str, Any], ...]
    rests: tuple[str, ...]
    nodes: int = 0  # search nodes used by the whole call (shared budget)

    @property
    def passed(self) -> bool:
        return bool(self.report["passed"])

    def summary(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "counts": self.report["counts"],
            "answer": self.answer.to_dict(),
            "countersubject": [t.to_dict() for t in self.countersubject],
            "entries": [e.to_dict() for e in self.entries],
            "search": list(self.search),
            "nodes": self.nodes,
            "rests": list(self.rests),
        }


def _complementary_rhythm(partner: FixedVoice, t0: int, length: int, tpb: int) -> list[int]:
    """Ticks per note: one note per beat where the partner moves faster, else two."""
    durs: list[int] = []
    t = t0
    while t < t0 + length:
        beat_end = min(t + tpb, t0 + length)
        onsets = sum(1 for u in range(t, beat_end) if partner.onset[u])
        span = beat_end - t
        if onsets >= 2 or span < 2:
            durs.append(span)
        else:
            durs.extend([span // 2, span - span // 2])
        t = beat_end
    return durs


def _beats_rhythm(length: int, tpb: int) -> list[int]:
    durs = [tpb] * (length // tpb)
    if length % tpb:
        durs.append(length % tpb)
    return durs


def exposition(
    subject: Line | Sequence[tuple[int | str | None, object]],
    key: str,
    *,
    entry_order: Sequence[str] = ("alto", "soprano", "tenor", "bass"),
    voices: Sequence[str] = SATB,
    answer_kind: AnswerKind = "auto",
    episode_repeats: int = 0,
    episode_step: int = -1,
    fragment_beats: object = None,
    bpm: float = 72.0,
    seed: int = 0,
    limits: SearchLimits | None = None,
    style: object = "baroque",
    tuning: str = "edo12",
    title: str = "fugal exposition",
) -> FugueResult:
    """A fugal exposition: each voice of `entry_order` enters in turn, alternating subject and
    answer; the previous voice continues with the countersubject and earlier voices with free
    counterpoint. Optionally an episode (diatonic sequence of the subject's opening) follows.

    The IR is validated with `common_practice.chorale`; `result.report` is that report.
    """
    check_scope(style, tuning)
    bpm = _bpm(bpm)
    _int("seed", seed, -(2**63), 2**63 - 1)
    _int("episode_repeats", episode_repeats, 0, 8)
    _int("episode_step", episode_step, -MAX_SEQUENCE_STEP, MAX_SEQUENCE_STEP)
    budget = SearchBudget(limits or SearchLimits())
    k = _key(key)
    subj = _as_line(subject)
    if any(t.pitch is None for t in subj):
        raise TheoryError("the subject must not contain rests")
    voices = tuple(voices)
    entry_order = tuple(entry_order)
    unknown = [v for v in voices if v not in VOICE_RANGES]
    if unknown:
        raise TheoryError(f"voices must be among {list(SATB)}; got {unknown}")
    if list(voices) != sorted(voices, key=SATB.index) or len(set(voices)) != len(voices):
        raise TheoryError(f"voices must be distinct and in score order {list(SATB)}")
    if sorted(entry_order) != sorted(voices) or len(set(entry_order)) != len(entry_order):
        raise TheoryError("entry_order must name every voice exactly once")
    if not 2 <= len(voices) <= 4:
        raise TheoryError("an exposition needs 2 to 4 voices")
    ans = answer(subj, k, answer_kind, style=style, tuning=tuning)
    tpb = _ticks_per_beat(subj)
    length = _ticks(line_beats(subj), tpb)
    rank = {v: i for i, v in enumerate(voices)}
    n = len(entry_order)

    frag: Line = ()
    if episode_repeats:
        fb = as_beats(fragment_beats) if fragment_beats is not None else None
        frag = _fragment(subj, fb if fb is not None else line_beats(subj) / 2)
    ep_len = _ticks(line_beats(frag), tpb) * episode_repeats if episode_repeats else 0
    tex = _Texture(tuple(voices), n * length + ep_len, tpb)

    entries: list[Entry] = []
    for i, v in enumerate(entry_order):
        kind: Literal["subject", "answer"] = "subject" if i % 2 == 0 else "answer"
        base = subj if kind == "subject" else ans.line
        off = _octave_for(base, v)
        entries.append(Entry(v, kind, Fraction(i * length, tpb), off))
        tex.place(v, i * length, _transpose(base, off), kind)

    def entry_line(e: Entry) -> Line:
        return _transpose(subj if e.kind == "subject" else ans.line, e.transposition)

    def seg_key(i: int) -> Key:
        return k if entries[i].kind == "subject" else dominant_key(k)

    search: list[dict[str, Any]] = []
    rests: list[str] = []
    cs_line: Line = ()
    if n >= 2:
        head_ticks = sum(_ticks(t.beats, tpb) for t in ans.line[: ans.head])
        rest = -(-head_ticks // tpb) * tpb if ans.kind == "tonal" else 0
        if rest >= length:
            raise TheoryError(
                "the tonal head fills the whole subject (it uses only the tonic and dominant), "
                "so no countersubject fits; use answer_kind='real' or a longer subject"
            )
        cs_line, stats = _countersubject(
            entries, entry_line, tex, k, rank, tpb, length, rest, seed, budget
        )
        search.append({"line": "countersubject", **stats})
        e1 = entries[1]
        for i in range(1, n):
            shift = _cs_shift(entries, i, rank, e1)
            cs_i = _transpose(cs_line, shift)
            tex.place(entries[i - 1].voice, i * length, cs_i, "countersubject")
        for i in range(2, n):
            t0 = i * length
            for j in range(i - 1):
                v = entries[j].voice
                ok = _free_voice(
                    tex,
                    v,
                    t0,
                    t0 + length,
                    seg_key(i),
                    rank,
                    tpb,
                    seed + 31 * i + j,
                    budget,
                    search,
                    f"free {v} at entry {i + 1}",
                )
                if not ok:
                    rests.append(f"{v} rests during entry {i + 1}")
    if episode_repeats:
        t0 = n * length
        lead = entries[0]
        try:
            seq = sequence(
                _transpose(frag, lead.transposition), k, repeats=episode_repeats, step=episode_step
            )
        except TheoryError as e:
            raise TheoryError(
                f"the episode {e}; use fewer episode_repeats or a smaller episode_step"
            ) from None
        tex.place(lead.voice, t0, seq, "episode")
        for j in range(1, n):
            v = entries[j].voice
            ok = _free_voice(
                tex,
                v,
                t0,
                t0 + ep_len,
                k,
                rank,
                tpb,
                seed + 97 + j,
                budget,
                search,
                f"free {v} in episode",
            )
            if not ok:
                rests.append(f"{v} rests during the episode")
    ir = tex.to_ir(
        title,
        bpm,
        k,
        {
            **_style_meta(style),
            "generator": "theory.fugue.exposition",
            "answer": ans.kind,
        },
        seed,
    )
    report = validate(ir, VALIDATION_RULESET)
    return FugueResult(
        ir, report, ans, cs_line, tuple(entries), tuple(search), tuple(rests), budget.nodes
    )


def _as_line(x: Line | Sequence[tuple[int | str | None, object]]) -> Line:
    if isinstance(x, tuple) and all(isinstance(t, Tone) for t in x):
        return x
    return make_line(x)  # type: ignore[arg-type]


def _fragment(subject: Line, beats: Fraction) -> Line:
    out: list[Tone] = []
    acc = Fraction(0)
    for t in subject:
        if acc >= beats:
            break
        out.append(t)
        acc += t.beats
    if not out:
        raise TheoryError("fragment_beats must be positive")
    return tuple(out)


def _cs_shift(entries: list[Entry], i: int, rank: dict[str, int], e1: Entry) -> int:
    """Transposition of the countersubject (as searched against entry 1) for entry i."""
    ei, cs_v, cs_v1 = entries[i], entries[i - 1].voice, entries[0].voice
    base = 0
    if e1.kind == "answer" and ei.kind == "subject":
        base = -7
    elif e1.kind == "subject" and ei.kind == "answer":
        base = 7
    shift = base + ei.transposition - e1.transposition
    above_1 = rank[cs_v1] < rank[e1.voice]
    above_i = rank[cs_v] < rank[ei.voice]
    if above_1 and not above_i:
        shift -= 12
    elif above_i and not above_1:
        shift += 12
    return shift


def _countersubject(
    entries: list[Entry],
    entry_line: Callable[[Entry], Line],
    tex: _Texture,
    key: Key,
    rank: dict[str, int],
    tpb: int,
    length: int,
    rest: int,
    seed: int,
    budget: SearchBudget,
) -> tuple[Line, dict[str, Any]]:
    """Search the countersubject against every entry it accompanies (see module doc).

    `rest`: ticks of silence before it starts (the tonal head of the answer, rounded up to a
    beat: against a mutated head the same line cannot fit both the subject and the answer).
    No other rest is allowed: if no sounding line fits, `SearchFailed` is raised.
    """
    e0, e1 = entries[0], entries[1]
    worlds: list[World] = []
    for i in range(1, len(entries)):
        ei, cs_v = entries[i], entries[i - 1].voice
        partner = _Texture((ei.voice,), length, tpb)
        partner.place(ei.voice, 0, entry_line(ei), "")
        shift = _cs_shift(entries, i, rank, e1)
        prev = [t.pitch for t in entry_line(entries[i - 1]) if t.pitch is not None][-1]
        worlds.append(
            World(
                fixed={ei.voice: partner.fixed(ei.voice, length)},
                derived=(Derived(cs_v, (lambda s: lambda p: p + s)(shift)),),
                end=length,
                ranks={cs_v: rank[cs_v], ei.voice: rank[ei.voice]},
                ranges={cs_v: VOICE_RANGES[cs_v]},
                invertible_with=frozenset({ei.voice}),
                prev_pitch={cs_v: prev},
            )
        )
    lo, hi = VOICE_RANGES[e0.voice]
    k1 = key if e1.kind == "subject" else dominant_key(key)
    prev0 = [t.pitch for t in entry_line(e0) if t.pitch is not None][-1]
    rhythms = (
        (
            "complementary",
            _complementary_rhythm(worlds[0].fixed[e1.voice], rest, length - rest, tpb),
        ),
        ("two per beat", _beats_rhythm(length - rest, tpb // 2)),
        ("one per beat", _beats_rhythm(length - rest, tpb)),
    )
    failures: list[str] = []
    for rhythm_name, durs in rhythms:
        problem = LineProblem(
            t0=rest,
            durations=tuple(durs),
            ticks_per_beat=tpb,
            domain=_domain(lo, hi, lambda _t: k1, "harmonic"),
            worlds=tuple(worlds),
            prev_pitch=prev0,
            forbidden_steps=_aug2(k1),
            seed=seed,
        )
        try:
            pitches, stats = _search_wide(problem, budget)
            break
        except SearchFailed as e:
            failures.append(f"{rhythm_name} rhythm: {e}")
    else:
        raise SearchFailed(
            f"no countersubject in {e0.voice!r} fits all entries of this entry order; "
            + "; ".join(failures)
        )
    line = tuple(Tone(p, Fraction(d, tpb)) for p, d in zip(pitches, durs, strict=True))
    if rest:
        line = (Tone(None, Fraction(rest, tpb)), *line)
    return line, {"rhythm": rhythm_name, "rest_notes": 0, **stats.to_dict()}


def _wide(budget: SearchBudget) -> int:
    return min(budget.limits.beam_width * 4, 4096)


def _search_wide(
    problem: LineProblem, budget: SearchBudget
) -> tuple[list[int | None], SearchStats]:
    """`search_line` on the shared budget, then once more with a 4x wider beam if the beam
    died."""
    try:
        return search_line(problem, budget)
    except SearchFailed:
        return search_line(problem, budget, beam_width=_wide(budget))


def _free_voice(
    tex: _Texture,
    voice: str,
    t0: int,
    t1: int,
    key: Key,
    rank: dict[str, int],
    tpb: int,
    seed: int,
    budget: SearchBudget,
    search: list[dict[str, Any]],
    label: str,
) -> bool:
    """Search free counterpoint for `voice` in [t0, t1). Attempts, in order: quarter notes;
    quarter notes with a 4x wider beam; half notes; quarter notes allowing voice crossing (a
    soft rule) at a cost. All attempts draw on the call's shared `budget`. At most a quarter
    of the notes may be rests. False if every attempt fails (the voice then rests)."""
    prev = tex.pitch[voice][t0 - 1] if t0 > 0 else None
    lo, hi = VOICE_RANGES[voice]
    world = World(
        fixed={v: tex.fixed(v, t1) for v in tex.voices if v != voice},
        derived=(Derived(voice),),
        end=t1,
        ranks=dict(rank),
        history=tex.history(voice, t0),
        prev_pitch={voice: prev} if prev is not None else {},
    )
    wide = _wide(budget)
    relaxed = replace(world, crossing_cost=6.0)
    attempts = (
        (_beats_rhythm(t1 - t0, tpb), budget.limits.beam_width, world),
        (_beats_rhythm(t1 - t0, tpb), wide, world),
        (_beats_rhythm(t1 - t0, 2 * tpb), wide, world),
        (_beats_rhythm(t1 - t0, tpb), wide, relaxed),
    )
    failures: list[str] = []
    for durs, lim, wld in attempts:
        problem = LineProblem(
            t0=t0,
            durations=tuple(durs),
            ticks_per_beat=tpb,
            domain=_domain(lo, hi, lambda _t: key, "harmonic", rests=True),
            worlds=(wld,),
            prev_pitch=prev,
            forbidden_steps=_aug2(key),
            seed=seed,
            max_rests=len(durs) // 4,
        )
        try:
            pitches, stats = search_line(problem, budget, beam_width=lim)
        except SearchFailed as e:
            failures.append(str(e))
            continue
        tex.place_pitches(voice, t0, durs, pitches, "free")
        search.append(
            {
                "line": label,
                "attempt": len(failures) + 1,
                "rest_notes": sum(1 for x in pitches if x is None),
                **stats.to_dict(),
            }
        )
        return True
    search.append({"line": label, "failed": failures})
    return False


# ------------------------------------------------------------------------ canon
@dataclass(frozen=True)
class CanonResult:
    ir: MusicIR
    report: dict[str, Any]
    leader: Line
    voices: tuple[str, ...]
    search: dict[str, Any]

    @property
    def passed(self) -> bool:
        return bool(self.report["passed"])


def _canon_transform(k: Key, steps: int, inversion: bool, axis: int | None) -> Callable[[int], int]:
    def f(p: int) -> int:
        q = _invert(p, axis, k, "natural") if inversion and axis is not None else p
        return _shift(q, steps, k, "natural")

    return f


def _canon_setup(
    key: str,
    n_voices: int,
    interval_steps: int,
    lag_beats: object,
    augmentation: int,
    voice_names: Sequence[str] | None,
    tpb: int,
) -> tuple[Key, tuple[str, ...], int]:
    k = _key(key)
    _int("voices", n_voices, 2, 4)
    _int("augmentation", augmentation, 1, 4)
    _int("interval_steps", interval_steps, -14, 14)
    names = tuple(voice_names) if voice_names is not None else None
    if names is not None and not all(isinstance(v, str) and v for v in names):
        raise TheoryError("voice_names must be non-empty strings")
    if names is None:
        names = SATB[:n_voices] if interval_steps <= 0 else tuple(reversed(SATB[-n_voices:]))
    if len(names) != n_voices or len(set(names)) != n_voices:
        raise TheoryError("voice_names must give one distinct name per voice")
    lag = _ticks(as_beats(lag_beats), tpb)
    if lag <= 0:
        raise TheoryError("lag_beats must be positive")
    return k, names, lag


def canon(
    key: str,
    *,
    beats: int = 16,
    voices: int = 2,
    interval_steps: int = -4,
    lag_beats: object = 2,
    inversion: bool = False,
    augmentation: int = 1,
    rhythm: Sequence[object] = (1,),
    voice_names: Sequence[str] | None = None,
    bpm: float = 72.0,
    seed: int = 0,
    limits: SearchLimits | None = None,
    style: object = "baroque",
    tuning: str = "edo12",
    title: str = "canon",
) -> CanonResult:
    """Search a leader whose strict imitations satisfy the hard constraints.

    Follower `i` (1-based) enters `i * lag_beats` after the leader, `i * interval_steps` scale
    degrees away (diatonic, natural minor in minor keys; -4 = a fifth below), optionally in
    diatonic inversion around the leader's first note and in augmentation by an integer factor.
    The leader starts on the tonic and ends on a tonic-triad note.
    """
    check_scope(style, tuning)
    bpm = _bpm(bpm)
    _int("seed", seed, -(2**63), 2**63 - 1)
    _int("beats", beats, 1, 128)
    if not isinstance(inversion, bool):
        raise TheoryError("inversion must be True or False")
    budget = SearchBudget(limits or SearchLimits())
    rhy = [as_beats(r) for r in rhythm]
    if not rhy or any(r <= 0 for r in rhy):
        raise TheoryError("rhythm needs positive durations")
    tpb = 2
    for r in rhy:
        tpb = tpb * r.denominator // math.gcd(tpb, r.denominator)
    if tpb > MAX_TICKS_PER_BEAT:
        raise TheoryError(f"rhythm needs a grid finer than 1/{MAX_TICKS_PER_BEAT} beat")
    k, names, lag = _canon_setup(
        key, voices, interval_steps, lag_beats, augmentation, voice_names, tpb
    )
    durs: list[int] = []
    total = beats * tpb
    i = 0
    while sum(durs) < total:
        durs.append(min(_ticks(rhy[i % len(rhy)], tpb), total - sum(durs)))
        i += 1
    leader_v = names[0]
    lo, hi = VOICE_RANGES.get(leader_v, (55, 79))
    tonic_pitches = [p for p in range(lo, hi + 1) if p % 12 == k.tonic]
    if not tonic_pitches:
        raise TheoryError(f"no tonic within the range of {leader_v!r}")
    first = min(tonic_pitches, key=lambda p: abs(p - (lo + hi) / 2))
    triad = {(k.tonic + d) % 12 for d in (0, 3 if k.mode == "minor" else 4, 7)}
    base_dom = _domain(lo, hi, lambda _t: k, "natural")

    def dom(idx: int, start: int) -> list[int | None]:
        if idx == 0:
            return [first]
        ps = base_dom(idx, start)
        if idx == len(durs) - 1:
            return [p for p in ps if p is not None and p % 12 in triad]
        return ps

    derived = [Derived(leader_v)]
    ends = [total]
    ranges: dict[str, tuple[int, int]] = {}
    for f in range(1, voices):
        tr = _canon_transform(k, f * interval_steps, inversion, first)
        derived.append(Derived(names[f], tr, f * lag, augmentation))
        ends.append(f * lag + augmentation * total)
        if names[f] in VOICE_RANGES:
            ranges[names[f]] = VOICE_RANGES[names[f]]
    ranks = None if interval_steps == 0 else {v: i for i, v in enumerate(names)}
    world = World(fixed={}, derived=tuple(derived), end=max(ends), ranks=ranks, ranges=ranges)
    problem = LineProblem(
        t0=0,
        durations=tuple(durs),
        ticks_per_beat=tpb,
        domain=dom,
        worlds=(world,),
        forbidden_steps=frozenset(),
        seed=seed,
    )
    pitches, stats = _search_wide(problem, budget)
    leader = tuple(Tone(p, Fraction(d, tpb)) for p, d in zip(pitches, durs, strict=True))
    ir, report = _canon_ir(
        leader,
        k,
        names,
        interval_steps,
        lag,
        tpb,
        inversion,
        augmentation,
        bpm,
        seed,
        style,
        title,
    )
    return CanonResult(ir, report, leader, names, stats.to_dict())


def canon_from_leader(
    leader: Line | Sequence[tuple[int | str | None, object]],
    key: str,
    *,
    voices: int = 2,
    interval_steps: int = -4,
    lag_beats: object = 2,
    inversion: bool = False,
    augmentation: int = 1,
    voice_names: Sequence[str] | None = None,
    bpm: float = 72.0,
    style: object = "baroque",
    tuning: str = "edo12",
    title: str = "canon",
) -> CanonResult:
    """Build the strict canon of a given leader (no search) and validate it.

    Leader notes outside the canon's scale (natural minor in minor keys) keep their chromatic
    alteration in the followers (e.g. a raised 6th/7th stays raised)."""
    check_scope(style, tuning)
    bpm = _bpm(bpm)
    if not isinstance(inversion, bool):
        raise TheoryError("inversion must be True or False")
    lead = _as_line(leader)
    tpb = _ticks_per_beat(lead)
    k, names, lag = _canon_setup(
        key, voices, interval_steps, lag_beats, augmentation, voice_names, tpb
    )
    ir, report = _canon_ir(
        lead, k, names, interval_steps, lag, tpb, inversion, augmentation, bpm, 0, style, title
    )
    return CanonResult(ir, report, lead, names, {})


def _canon_ir(
    leader: Line,
    k: Key,
    names: tuple[str, ...],
    interval_steps: int,
    lag: int,
    tpb: int,
    inversion: bool,
    augmentation: int,
    bpm: float,
    seed: int,
    style: object,
    title: str,
) -> tuple[MusicIR, dict[str, Any]]:
    total = _ticks(line_beats(leader), tpb)
    n = len(names)
    tex = _Texture(names, (n - 1) * lag + augmentation * total, tpb)
    tex.place(names[0], 0, leader, "leader")
    axis = next((t.pitch for t in leader if t.pitch is not None), None)
    for f in range(1, n):
        tr = _canon_transform(k, f * interval_steps, inversion, axis)
        follower = tuple(
            Tone(None if t.pitch is None else tr(t.pitch), t.beats * augmentation) for t in leader
        )
        bad = [t.pitch for t in follower if t.pitch is not None and not 0 <= t.pitch <= 127]
        if bad:
            raise TheoryError(f"follower {f} leaves the MIDI range 0-127 (pitch {bad[0]})")
        tex.place(names[f], f * lag, follower, f"follower {f}")
    ir = tex.to_ir(
        title,
        bpm,
        k,
        {
            **_style_meta(style),
            "generator": "theory.fugue.canon",
            "canon_interval_steps": float(interval_steps),
            "canon_lag_beats": lag / tpb,
            "canon_inversion": "yes" if inversion else "no",
            "canon_augmentation": float(augmentation),
        },
        seed,
    )
    return ir, validate(ir, VALIDATION_RULESET)
