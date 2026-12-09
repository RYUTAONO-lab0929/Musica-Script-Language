"""Analysis view of a Music IR for rule checking.

`ScoreView` exposes, per track, the note events sorted by onset time, and the *vertical
slices* (onset-synchronous sonorities) across tracks.

Pitch is kept as frequency (Hz), which is tuning-neutral. Each note also carries a *derived*
nearest 12-EDO step number (MIDI numbering, computed relative to the piece's own reference
pitch *and its label*: `edo(12, a4: 415hz)` still names A4 as 69, and an IR whose tuning says
`reference_label: "C4"` names its `reference_hz` as 60) and its deviation in cents. These
derivations are only meaningful for rulesets whose scope declares 12-EDO
(`Ruleset.uses_12edo`); the engine refuses such rulesets on any other tuning. Even inside a
12-EDO piece, notes more than `GRID_TOLERANCE_CENTS` away from the grid (e.g. `C5+49c`,
`530hz`) are *not* rounded into 12-EDO: they are excluded from `grid_slices` and reported as
"not analysed" by the engine.
"""

from __future__ import annotations

import heapq
from collections.abc import Callable
from dataclasses import dataclass

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR, NoteEvent, Tuning
from musicascript.theory.core import Location, TheoryError
from musicascript.tuning import log2_ratio, parse_note

_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
_TIME_DECIMALS = 9  # onsets closer than 1 ns are treated as simultaneous
_EPS = 10.0**-_TIME_DECIMALS
# Why 10 cents: far above floating-point noise and small reference-pitch rounding, but below
# the smallest common just/historical deviation from 12-EDO that must not be read as a
# 12-EDO pitch (the 5-limit major third 5/4 is 13.7 cents flat of 400 cents; a quarter tone
# is 50). Notes inside it count as 12-EDO steps; anything further is "off grid".
GRID_TOLERANCE_CENTS = 10.0


def tuning_key(t: Tuning) -> str:
    """Stable key for scope checks: `edo<n>`, `ratios<k>` or `cents<k>`."""
    if t.kind == "edo":
        return f"edo{t.divisions or 12}"
    return f"{t.kind}{len(t.steps)}"


def parse_reference_label(label: str) -> int | None:
    """12-EDO step number (MIDI numbering) named by a reference label, or None if the label
    is not a note name. The letter may be lower case (`a4`, as the language writes it in
    `edo(12, a4: 415hz)`); `A4`, `C4`, `Bb3`, `F#5` are all accepted."""
    text = label.strip()
    try:
        pc, octave = parse_note(text[:1].upper() + text[1:])
    except ValueError:
        return None
    return 12 * (octave + 1) + pc


def reference_midi(t: Tuning) -> int:
    """12-EDO step number of `t.reference_hz`, read from `t.reference_label` on any tuning
    (only 12-EDO rulesets use the derived steps). An unparsable label falls back to A4 = 69;
    `ScoreView.reference_problem` then says so for 12-EDO pieces."""
    midi = parse_reference_label(t.reference_label)
    return 69 if midi is None else midi


def midi_name(midi: int) -> str:
    """Spelling-neutral name of a 12-EDO step number (sharps/flats chosen arbitrarily)."""
    return f"{_NAMES[midi % 12]}{midi // 12 - 1}"


@dataclass(frozen=True)
class NoteView:
    track: str
    index: int  # index into the IR track's events list
    start: float
    dur: float
    freq: float
    midi: int  # nearest 12-EDO step, MIDI numbering, relative to the tuning reference (derived)
    cents: float  # deviation of freq from `midi` in cents (derived)
    beat: float | None
    line: int | None

    @property
    def end(self) -> float:
        return self.start + self.dur

    @property
    def on_12edo_grid(self) -> bool:
        return abs(self.cents) <= GRID_TOLERANCE_CENTS

    def location(self) -> Location:
        return Location(self.track, self.index, self.start, self.beat, self.line)

    def octaves_to(self, other: NoteView) -> float:
        return log2_ratio(other.freq, self.freq)


@dataclass(frozen=True)
class Slice:
    """Sounding notes at one onset time. Each track contributes at most its highest note."""

    time: float
    notes: dict[str, NoteView]


@dataclass(frozen=True)
class TrackView:
    id: str
    notes: tuple[NoteView, ...]  # sorted by (start, freq)

    def melodic_line(self) -> list[NoteView]:
        """Highest note per onset: a monophonic reduction of the track."""
        by_onset: dict[float, NoteView] = {}
        for n in self.notes:
            k = round(n.start, _TIME_DECIMALS)
            if k not in by_onset or n.freq > by_onset[k].freq:
                by_onset[k] = n
        return [by_onset[k] for k in sorted(by_onset)]


class ScoreView:
    def __init__(self, ir: MusicIR) -> None:
        self.ir = ir
        self.tuning_key = tuning_key(ir.tuning)
        self.meta = ir.meta
        ref = ir.tuning.reference_hz
        ref_midi = reference_midi(ir.tuning)
        # Set when a 12-EDO piece's reference label is not a note name: the derived step
        # numbers then assume reference_hz is A4. Rulesets still run (interval rules do not
        # depend on the label); the engine reports it, pitch-class APIs refuse.
        self.reference_problem: str | None = None
        if self.tuning_key == "edo12" and parse_reference_label(ir.tuning.reference_label) is None:
            self.reference_problem = (
                f"tuning.reference_label {shorten(repr(ir.tuning.reference_label))} "
                "is not a note name "
                "(expected e.g. 'A4', 'C4', 'Bb3'); 12-EDO note names and pitch classes "
                f"assume reference_hz ({ir.tuning.reference_hz:g} Hz) is A4"
            )
        tracks: list[TrackView] = []
        for t in ir.tracks:
            notes = [
                _note_view(t.id, i, e, ref, ref_midi)
                for i, e in enumerate(t.events)
                if isinstance(e, NoteEvent)
            ]
            notes.sort(key=lambda n: (n.start, n.freq, n.index))
            tracks.append(TrackView(t.id, tuple(notes)))
        self.tracks: tuple[TrackView, ...] = tuple(tracks)
        self._slices: list[Slice] | None = None
        self._grid_slices: list[Slice] | None = None

    def require_reference(self) -> None:
        """Raise `TheoryError` if pitch classes cannot be placed (see `reference_problem`)."""
        if self.reference_problem is not None:
            raise TheoryError(self.reference_problem)

    def track(self, track_id: str) -> TrackView:
        for t in self.tracks:
            if t.id == track_id:
                return t
        raise KeyError(track_id)

    @property
    def slices(self) -> list[Slice]:
        """Vertical slices over all notes."""
        if self._slices is None:
            self._slices = self._build_slices(lambda n: True)
        return self._slices

    @property
    def grid_slices(self) -> list[Slice]:
        """Vertical slices over notes within `GRID_TOLERANCE_CENTS` of 12-EDO only."""
        if self._grid_slices is None:
            self._grid_slices = self._build_slices(lambda n: n.on_12edo_grid)
        return self._grid_slices

    def off_grid_notes(self) -> list[NoteView]:
        return [n for t in self.tracks for n in t.notes if not n.on_12edo_grid]

    def _build_slices(self, keep: Callable[[NoteView], bool]) -> list[Slice]:
        """Single sweep over sorted onsets: per-track pointer + max-heap of active notes.

        O(N log N). Expired notes are dropped lazily from the heap top; since time only
        increases, an expired note never becomes active again.
        """
        tracks = [(t.id, [n for n in t.notes if keep(n)]) for t in self.tracks]
        onsets = sorted({round(n.start, _TIME_DECIMALS) for _, ns in tracks for n in ns})
        ptr = [0] * len(tracks)
        heaps: list[list[tuple[float, int, NoteView]]] = [[] for _ in tracks]
        out: list[Slice] = []
        for time in onsets:
            sounding: dict[str, NoteView] = {}
            for k, (tid, ns) in enumerate(tracks):
                heap = heaps[k]
                while ptr[k] < len(ns) and ns[ptr[k]].start <= time + _EPS:
                    n = ns[ptr[k]]
                    heapq.heappush(heap, (-n.freq, ptr[k], n))
                    ptr[k] += 1
                while heap and heap[0][2].end <= time + _EPS:
                    heapq.heappop(heap)
                if heap:
                    sounding[tid] = heap[0][2]
            out.append(Slice(time, sounding))
        return out


def _note_view(
    track: str, index: int, e: NoteEvent, reference_hz: float, reference_midi: int
) -> NoteView:
    m = reference_midi + 12 * log2_ratio(e.freq, reference_hz)  # denormal-safe (#159)
    midi = round(m)
    return NoteView(
        track=track,
        index=index,
        start=e.start,
        dur=e.dur,
        freq=e.freq,
        midi=midi,
        cents=(m - midi) * 100,
        beat=e.source.beat,
        line=e.source.line or None,
    )
