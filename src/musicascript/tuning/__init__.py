"""Tuning systems. Every pitch name -> frequency conversion goes through here.

12-EDO is *one* option, not an assumption: `edo(n)`, `ratios([...])` (just intonation or any
ratio set) and `cents([...])` are first-class.
"""

from __future__ import annotations

import math
import re

from musicascript.ir.models import Tuning

_LETTER = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_ACC = {"": 0, "#": 1, "b": -1, "x": 2, "bb": -2}
_NOTE_RE = re.compile(r"^([A-G])(bb|x|#|b)?(-?\d)$")


def parse_note(name: str) -> tuple[int, int]:
    """Return (pitch-class index in 12-name spelling, octave). Spelling only, not tuning."""
    m = _NOTE_RE.match(name)
    if not m:
        raise ValueError(f"invalid note name {name!r}")
    letter, acc, octv = m.group(1), m.group(2) or "", int(m.group(3))
    return _LETTER[letter] + _ACC[acc], octv


def frequency(name: str, cents: float, tuning: Tuning) -> float:
    """Frequency of a spelled note under `tuning`.

    - edo(n): the 12 spelled names are mapped to the nearest step of n-EDO (n=12 is exact;
      a name exactly between two steps takes the upper one, so octaves stay exact).
      Microtones are written with cents offsets or Hz directly.
    - ratios/cents: `steps` define one octave starting at C (step 0 = 1/1). Spelled names
      require a 12-step scale; the reference frequency is the pitch of A4 (step 9).
      Other scale sizes (e.g. 22 shruti) are addressed with degree pitches `^n`.
    """
    pc, octv = parse_note(name)
    semis_from_a4 = (octv - 4) * 12 + (pc - 9)
    if tuning.kind == "edo":
        n = tuning.divisions or 12
        # Ties (e.g. D#4 in 19-EDO, B4 in 15-EDO) round half *up*: Python's round() is
        # half-to-even, which for odd n maps the same spelling to different steps in
        # different octaves (D#5 would not be an octave above D#4).
        steps = math.floor(semis_from_a4 * n / 12 + 0.5)
        f = tuning.reference_hz * 2 ** (steps / n)
    else:
        scale = _scale_ratios(tuning)
        if len(scale) != 12:
            raise ValueError(
                f"note names need a 12-step scale, this tuning has {len(scale)} steps; "
                "use degree pitches (^n) or Hz"
            )
        c4 = tuning.reference_hz / scale[9]
        oct_carry, deg = divmod(pc, 12)
        f = c4 * scale[deg] * 2 ** (octv - 4 + oct_carry)
    return f * 2 ** (cents / 1200)


def _scale_ratios(t: Tuning) -> list[float]:
    if t.kind == "ratios":
        return list(t.steps)
    return [2 ** (c / 1200) for c in t.steps]


def degree_frequency(degree: int, tuning: Tuning, base_hz: float) -> float:
    """Frequency of scale degree `degree` (0-based, may exceed one octave) above base_hz."""
    if tuning.kind == "edo":
        n = tuning.divisions or 12
        return base_hz * 2 ** (degree / n)
    scale = _scale_ratios(tuning)
    octv, d = divmod(degree, len(scale))
    return float(base_hz * scale[d] * 2**octv)


def hz_to_midi(freq: float) -> float:
    return 69 + 12 * math.log2(freq / 440.0)
