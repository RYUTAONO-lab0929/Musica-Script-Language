"""Analysis view of a Music IR for rule checking.

`ScoreView` exposes, per track, the note events sorted by onset time, and the *vertical
slices* (onset-synchronous sonorities) across tracks.

Pitch is kept as frequency (Hz), which is tuning-neutral. Each note also carries a *derived*
nearest 12-EDO MIDI number and its deviation in cents. These derivations exist only for
rulesets whose scope declares 12-EDO (`Ruleset.uses_12edo`); the engine refuses such rulesets
on any other tuning, so the rounding never silently reinterprets a non-12 pitch system.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from musicascript.ir.models import MusicIR, NoteEvent, Tuning
from musicascript.theory.core import Location
from musicascript.tuning import hz_to_midi

_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
_TIME_DECIMALS = 9  # onsets closer than 1 ns are treated as simultaneous


def tuning_key(t: Tuning) -> str:
    """Stable key for scope checks: `edo<n>`, `ratios<k>` or `cents<k>`."""
    if t.kind == "edo":
        return f"edo{t.divisions or 12}"
    return f"{t.kind}{len(t.steps)}"


def midi_name(midi: int) -> str:
    """Spelling-neutral name of a 12-EDO MIDI number (sharps/flats chosen arbitrarily)."""
    return f"{_NAMES[midi % 12]}{midi // 12 - 1}"


@dataclass(frozen=True)
class NoteView:
    track: str
    index: int  # index into the IR track's events list
    start: float
    dur: float
    freq: float
    midi: int  # nearest 12-EDO MIDI number (derived; 12-EDO rulesets only)
    cents: float  # deviation of freq from `midi` in cents (derived)
    beat: float | None
    line: int | None

    @property
    def end(self) -> float:
        return self.start + self.dur

    def location(self) -> Location:
        return Location(self.track, self.index, self.start, self.beat, self.line)

    def octaves_to(self, other: NoteView) -> float:
        return math.log2(other.freq / self.freq)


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

    def mean_freq_log2(self) -> float | None:
        if not self.notes:
            return None
        return sum(math.log2(n.freq) for n in self.notes) / len(self.notes)


class ScoreView:
    def __init__(self, ir: MusicIR) -> None:
        self.ir = ir
        self.tuning_key = tuning_key(ir.tuning)
        self.meta = ir.meta
        tracks: list[TrackView] = []
        for t in ir.tracks:
            notes = [
                _note_view(t.id, i, e) for i, e in enumerate(t.events) if isinstance(e, NoteEvent)
            ]
            notes.sort(key=lambda n: (n.start, n.freq, n.index))
            tracks.append(TrackView(t.id, tuple(notes)))
        self.tracks: tuple[TrackView, ...] = tuple(tracks)
        self._slices: list[Slice] | None = None

    def track(self, track_id: str) -> TrackView:
        for t in self.tracks:
            if t.id == track_id:
                return t
        raise KeyError(track_id)

    @property
    def slices(self) -> list[Slice]:
        if self._slices is None:
            self._slices = self._build_slices()
        return self._slices

    def _build_slices(self) -> list[Slice]:
        onsets = sorted({round(n.start, _TIME_DECIMALS) for t in self.tracks for n in t.notes})
        out: list[Slice] = []
        for time in onsets:
            sounding: dict[str, NoteView] = {}
            for t in self.tracks:
                best: NoteView | None = None
                for n in t.notes:
                    if n.start > time + 10**-_TIME_DECIMALS:
                        break
                    if n.end > time + 10**-_TIME_DECIMALS and (best is None or n.freq > best.freq):
                        best = n
                if best is not None:
                    sounding[t.id] = best
            out.append(Slice(time, sounding))
        return out


def _note_view(track: str, index: int, e: NoteEvent) -> NoteView:
    m = hz_to_midi(e.freq)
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
