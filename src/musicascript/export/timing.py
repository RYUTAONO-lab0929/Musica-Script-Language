"""Read the IR tempo map back: absolute seconds <-> beats.

The IR stores every event time in seconds and keeps the tempo map (`MusicIR.tempo`) only so
that exporters can recover metric positions. A segment starts at `start_beat` / `start_time`
and runs at `bpm`; if `bpm_end` differs it ramps linearly *in beats* from `bpm` to `bpm_end`
over `[start_beat, end_beat]` (closed form, same as the compiler), then stays at `bpm_end`
until the next segment. A ramp that is defined past the next segment's start keeps its
slope and is cut there (with a warning): the next segment always takes over at its own
`start_beat` / `start_time`. Before the first segment the first `bpm` holds (as the compiler
holds its initial tempo before beat 0). Of segments sharing a `start_beat` only the last in the
list counts. `start_time` must increase with `start_beat`; IR validation rejects a map that
breaks this, and one that bypassed validation is read as is, with a warning. These rules are
the IR's definition of the tempo map (docs/MUSIC_IR_SPEC.md, "Tempo map"); every beat-based
adapter reads the map through this module so that they all agree.

Exporters treat one IR beat as one quarter note (the MIDI tempo unit). The language does not
define a beat's written value; the export report states this assumption.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from musicascript.ir.models import TempoSegment

DEFAULT_BPM = 120.0


@dataclass(frozen=True)
class TempoPiece:
    start_beat: float
    start_time: float
    bpm0: float
    bpm1: float
    ramp: float  # ramp length in beats as defined (0 = constant tempo); sets the slope
    span: float = math.inf  # beats until the next segment takes over (may cut the ramp)

    def seconds_into(self, x: float) -> float:
        """Seconds elapsed `x` beats after the segment start."""
        if self.ramp <= 0:
            return x * 60.0 / self.bpm0
        k = (self.bpm1 - self.bpm0) / self.ramp
        b = min(x, self.ramp)
        t = 60.0 / k * math.log((self.bpm0 + k * b) / self.bpm0)
        if x > self.ramp:
            t += (x - self.ramp) * 60.0 / self.bpm1
        return t

    def beats_into(self, dt: float) -> float:
        """Beats elapsed `dt` seconds after the segment start."""
        if self.ramp <= 0:
            return dt * self.bpm0 / 60.0
        k = (self.bpm1 - self.bpm0) / self.ramp
        t_ramp = self.seconds_into(self.ramp)
        if dt <= t_ramp:
            return (self.bpm0 * math.exp(k * dt / 60.0) - self.bpm0) / k
        return self.ramp + (dt - t_ramp) * self.bpm1 / 60.0


class TempoReader:
    """Piecewise tempo map built from `MusicIR.tempo`."""

    def __init__(self, segments: list[TempoSegment]) -> None:
        self.warnings: list[str] = []
        # stable sort, then keep the last of each run of equal start_beat: a segment that
        # starts where a later one in the list starts governs zero beats and is ignored
        ordered = sorted(segments, key=lambda s: s.start_beat)
        segs = [
            s
            for i, s in enumerate(ordered)
            if i + 1 == len(ordered) or ordered[i + 1].start_beat != s.start_beat
        ]
        if not segs:
            self.warnings.append(f"the IR has no tempo map; {DEFAULT_BPM:g} bpm assumed")
            segs = [TempoSegment(start_beat=0, start_time=0, bpm=DEFAULT_BPM, bpm_end=DEFAULT_BPM)]
        for a, b in zip(segs, segs[1:], strict=False):
            if b.start_time <= a.start_time:
                self.warnings.append(
                    f"tempo segment at beat {b.start_beat:g} starts at {b.start_time:g} s, not "
                    f"after the segment at beat {a.start_beat:g} ({a.start_time:g} s); start_time "
                    "must increase with start_beat, so beat and time positions near it disagree"
                )
        self.pieces: list[TempoPiece] = []
        for i, s in enumerate(segs):
            nxt = segs[i + 1].start_beat if i + 1 < len(segs) else None
            ramp = 0.0
            bpm1 = s.bpm_end
            if s.bpm_end != s.bpm:
                end = s.end_beat if s.end_beat is not None else nxt
                if end is not None and nxt is not None and end > nxt:
                    self.warnings.append(
                        f"tempo ramp at beat {s.start_beat:g} is defined up to beat {end:g}, "
                        f"but the next segment starts at beat {nxt:g}; the ramp is cut there"
                    )
                if end is None or end <= s.start_beat:
                    self.warnings.append(
                        f"tempo segment at beat {s.start_beat:g} ramps without an end; "
                        f"held at {s.bpm:g} bpm"
                    )
                    bpm1 = s.bpm
                else:
                    ramp = end - s.start_beat
            span = math.inf if nxt is None else nxt - s.start_beat
            self.pieces.append(TempoPiece(s.start_beat, s.start_time, s.bpm, bpm1, ramp, span))
        origin = self.seconds(0.0)
        if abs(origin) > 1e-9:
            self.warnings.append(
                f"the tempo map puts beat 0 at {origin:g} s, not at 0 s; beat-based exports start "
                f"at beat 0, so their onsets are offset from the IR times by {-origin:g} s"
            )

    def _by_beat(self, beat: float) -> TempoPiece:
        seg = self.pieces[0]
        for s in self.pieces:
            if s.start_beat <= beat:
                seg = s
        return seg

    def _by_time(self, t: float) -> TempoPiece:
        seg = self.pieces[0]
        for s in self.pieces:
            if s.start_time <= t:
                seg = s
        return seg

    def seconds(self, beat: float) -> float:
        s = self._by_beat(beat)
        if beat < s.start_beat:  # before the first segment: its first bpm holds
            return s.start_time + (beat - s.start_beat) * 60.0 / s.bpm0
        return s.start_time + s.seconds_into(beat - s.start_beat)

    def beats(self, t: float) -> float:
        s = self._by_time(t)
        if t < s.start_time:  # before the first segment: its first bpm holds
            return s.start_beat + (t - s.start_time) * s.bpm0 / 60.0
        return s.start_beat + s.beats_into(t - s.start_time)
