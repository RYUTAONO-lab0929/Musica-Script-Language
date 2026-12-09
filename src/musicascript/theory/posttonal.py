"""Music-IR entry points for the post-tonal and medieval tools, with explicit scope gates.

- `pitch_classes(ir, track)`: the 12-EDO pitch classes of a track's notes. Refused
  (`RulesetScopeError`) on non-12-EDO tunings; raises `OffGridError` if any note is more
  than 10 cents off 12-EDO (never rounded). Style-neutral: set-class analysis is applicable
  to any 12-EDO music, so it does not gate on `meta.style`.
- `isorhythm_from_track(ir, track)`: talea/color analysis of a track's melodic line. Works
  in any tuning (pitches are compared as cents above the tuning reference, to 0.01 cent), but
  is scoped to medieval styles: refused if the piece declares a `meta.style` outside
  `MEDIEVAL_STYLES`.

Durations come from IR seconds (floats); each is converted to the closest fraction with
denominator <= 10**6 (`Fraction.limit_denominator`), which recovers simple ratios such as
1/3 s exactly despite float noise. Consequence: durations within roughly 10**-7 s of a simple
ratio are treated as that ratio, so differences that small are not distinguished. Gaps
between consecutive notes become rests. Tempo changes inside the passage change durations
in seconds and therefore hide a talea that is constant in beats (limitation).
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from musicascript.echo import shorten
from musicascript.ir.models import MusicIR
from musicascript.theory.core import RulesetScopeError, style_in_scope, style_scope_hint
from musicascript.theory.pcset import pc_of_note
from musicascript.theory.rhythm import IsoEvent, IsorhythmAnalysis, detect_isorhythm
from musicascript.theory.view import ScoreView, tuning_key
from musicascript.tuning import log2_ratio

SERIAL_STYLES = frozenset(
    {"serial", "twelve_tone", "dodecaphonic", "second_viennese_school", "integral_serialism"}
)
MEDIEVAL_STYLES = frozenset({"medieval", "ars_antiqua", "ars_nova", "ars_subtilior", "isorhythmic"})
_GAP_EPS = 1e-6


def check_style_scope(ir: MusicIR, styles: frozenset[str], what: str) -> None:
    """Refuse a piece whose declared `meta.style` is outside `styles`.

    A piece that declares no `meta.style` is accepted (the caller chose the tool).
    """
    style = ir.meta.get("style")
    if not style_in_scope(style, styles):
        raise RulesetScopeError(
            f"{what} is scoped to styles {sorted(styles)}, but the piece declares style "
            f"{shorten(repr(style))}{style_scope_hint(style)}"
        )


def pitch_classes(ir: MusicIR, track: str) -> list[int]:
    """Pitch classes of `track`'s notes in onset order (chord notes low to high)."""
    tk = tuning_key(ir.tuning)
    if tk != "edo12":
        raise RulesetScopeError(
            f"12-tone pitch classes need a 12-EDO piece; this piece uses {tk}. "
            "Use pcset functions with modulus=<n> on integer steps of the piece's own EDO."
        )
    view = ScoreView(ir)
    view.require_reference()
    return [pc_of_note(n) for n in view.track(track).notes]


def isorhythm_from_track(ir: MusicIR, track: str, *, scaled: bool = True) -> dict[str, Any]:
    """Detect color and talea periods in `track` (see module docstring)."""
    check_style_scope(ir, MEDIEVAL_STYLES, "isorhythm analysis")
    view = ScoreView(ir)
    ref = ir.tuning.reference_hz
    line = view.track(track).melodic_line()
    events: list[IsoEvent] = []
    for i, n in enumerate(line):
        if i > 0:
            prev = line[i - 1]
            gap = n.start - prev.end
            if gap > _GAP_EPS:
                events.append(IsoEvent(None, Fraction(gap).limit_denominator(10**6)))
        pitch = round(1200.0 * log2_ratio(n.freq, ref), 2)
        dur = min(n.dur, line[i + 1].start - n.start) if i + 1 < len(line) else n.dur
        events.append(IsoEvent(pitch, Fraction(dur).limit_denominator(10**6)))
    result: IsorhythmAnalysis = detect_isorhythm(events, scaled=scaled)
    out = result.to_dict()
    out["track"] = track
    out["pitch_unit"] = "cents above tuning reference"
    out["duration_unit"] = "seconds"
    return out
