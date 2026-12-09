"""Frequency -> export pitch conventions (MIDI key + bend, written spelling).

The IR stores pitch as frequency in Hz. Export formats need a 12-semitone reference grid; we
use the MIDI / MusicXML convention A4 = MIDI 69 = 440 Hz and keep everything else as a
deviation from that grid (never rounded away silently). This is a property of the target
formats, not an assumption about the music: a piece in `edo(12, a4: 415hz)` is exported as
notes about -1 semitone (-100 cents) from the 440 Hz grid, and a just-intonation piece keeps
its exact cents deviations.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

A4_HZ = 440.0
A4_MIDI = 69
# |deviation| at or below this many cents counts as "on the 12-semitone grid".
GRID_TOLERANCE_CENTS = 0.5

_LETTER = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_ACC = {"": 0, "#": 1, "b": -1, "x": 2, "bb": -2}
_LABEL_RE = re.compile(r"^([A-G])(bb|x|#|b)?(-?\d)")
# default spelling (sharps) for pitch classes 0..11
_SHARP_SPELLING = [
    ("C", 0),
    ("C", 1),
    ("D", 0),
    ("D", 1),
    ("E", 0),
    ("F", 0),
    ("F", 1),
    ("G", 0),
    ("G", 1),
    ("A", 0),
    ("A", 1),
    ("B", 0),
]


def midi_float(freq: float) -> float:
    """Fractional MIDI note number of `freq` (A4 = 69 = 440 Hz).

    Defined for every positive finite `freq` the IR allows (`gt=0`), denormals included: for
    the smallest subnormals `freq / 440` underflows to 0.0, so the logarithm is then taken of
    `freq` itself (#146). Every other frequency keeps the exact original expression, so the
    exports of ordinary pieces are unchanged."""
    ratio = freq / A4_HZ
    if ratio > 0.0:
        return A4_MIDI + 12.0 * math.log2(ratio)
    return A4_MIDI + 12.0 * (math.log2(freq) - math.log2(A4_HZ))


def freq_of_midi(m: float) -> float:
    return float(A4_HZ * 2.0 ** ((m - A4_MIDI) / 12.0))


def nearest_key(freq: float) -> tuple[int, float]:
    """(nearest MIDI key, deviation in cents from it, in [-50, 50])."""
    m = midi_float(freq)
    key = math.floor(m + 0.5)
    return key, (m - key) * 100.0


def is_on_grid(freq: float) -> bool:
    return abs(nearest_key(freq)[1]) <= GRID_TOLERANCE_CENTS


@dataclass(frozen=True)
class Spelling:
    """Written pitch: letter step, alteration in semitones (may be fractional), octave."""

    step: str
    alter: float  # semitones, rounded to 0.01 (1 cent)
    octave: int

    @property
    def microtonal(self) -> bool:
        return abs(self.alter - round(self.alter)) > GRID_TOLERANCE_CENTS / 100.0


def spell(freq: float, label: str | None = None) -> Spelling:
    """Spell `freq`, using the letter/octave of `label` (e.g. `Eb4`, `A4+50c`) when the label is
    within a semitone of the sounding pitch; otherwise default sharp spelling of the nearest
    key. The alteration carries the exact deviation (to 1 cent)."""
    m = midi_float(freq)
    if label:
        lm = _LABEL_RE.match(label)
        if lm:
            letter, acc, octv = lm.group(1), lm.group(2) or "", int(lm.group(3))
            natural = (octv + 1) * 12 + _LETTER[letter]
            if abs(m - (natural + _ACC[acc])) <= 1.0:
                return Spelling(letter, round(m - natural, 2), octv)
    key = math.floor(m + 0.5)
    step = _SHARP_SPELLING[key % 12][0]
    octave = key // 12 - 1
    natural = (octave + 1) * 12 + _LETTER[step]
    return Spelling(step, round(m - natural, 2), octave)
