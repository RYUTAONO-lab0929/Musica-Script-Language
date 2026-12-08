"""`generic.ranges`: tuning- and style-neutral range checks (any tuning, any style).

- hard `generic.ranges.out_of_range`: every note frequency lies inside the instrument range.
  The range comes from IR meta `range_<track id>: [low, high]` (Hz), else `range: [low, high]`,
  else the default audible band 20 Hz - 20 kHz.
- soft `generic.ranges.extreme_leap`: consecutive notes of one track's melodic line (highest
  note per onset) more than two octaves apart. Measured as a frequency ratio > 4, so it is
  independent of the tuning system.
"""

from __future__ import annotations

from musicascript.ir.models import ParamValue
from musicascript.theory.core import Rule, Ruleset, TheoryError, Violation
from musicascript.theory.view import ScoreView

NAME = "generic.ranges"
DEFAULT_RANGE = (20.0, 20000.0)
MAX_LEAP_OCTAVES = 2.0


def _range(meta: dict[str, ParamValue], track: str) -> tuple[float, float, str]:
    for key in (f"range_{track}", "range"):
        if key in meta:
            v = meta[key]
            if not (isinstance(v, list) and len(v) == 2 and 0 < v[0] < v[1]):
                raise TheoryError(f"meta {key} must be [low, high] in Hz with 0 < low < high")
            return float(v[0]), float(v[1]), f"meta {key}"
    return DEFAULT_RANGE[0], DEFAULT_RANGE[1], "default audible band"


def _check_range(view: ScoreView) -> list[Violation]:
    out: list[Violation] = []
    for t in view.tracks:
        lo, hi, src = _range(view.meta, t.id)
        for n in t.notes:
            if lo <= n.freq <= hi:
                continue
            side = "below" if n.freq < lo else "above"
            out.append(
                Violation(
                    rule=f"{NAME}.out_of_range",
                    kind="hard",
                    location=n.location(),
                    reason=(
                        f"{n.freq:.2f} Hz in track '{t.id}' is {side} the range "
                        f"{lo:g}-{hi:g} Hz ({src})"
                    ),
                    fix_candidates=(
                        "transpose the note by octaves into the range",
                        f"move the passage to an instrument whose range covers {n.freq:.0f} Hz",
                        f"widen `range_{t.id}` in meta if the instrument really reaches it",
                    ),
                )
            )
    return out


def _check_leaps(view: ScoreView) -> list[Violation]:
    out: list[Violation] = []
    for t in view.tracks:
        line = t.melodic_line()
        for a, b in zip(line, line[1:], strict=False):
            octs = a.octaves_to(b)
            if abs(octs) > MAX_LEAP_OCTAVES:
                out.append(
                    Violation(
                        rule=f"{NAME}.extreme_leap",
                        kind="soft",
                        location=b.location(),
                        related=(a.location(),),
                        reason=(
                            f"leap of {abs(octs):.2f} octaves in track '{t.id}' "
                            f"({a.freq:.2f} Hz -> {b.freq:.2f} Hz) exceeds {MAX_LEAP_OCTAVES:g}"
                        ),
                        fix_candidates=(
                            "transpose the second note by an octave toward the first",
                            "insert an intermediate note to break up the leap",
                        ),
                    )
                )
    return out


RULESET = Ruleset(
    name=NAME,
    description="Instrument range (hard) and extreme melodic leaps (soft); any tuning/style.",
    tunings=None,
    styles=None,
    rules=(
        Rule(
            id=f"{NAME}.out_of_range",
            ruleset=NAME,
            kind="hard",
            description="note frequency must lie within the instrument range",
            check=_check_range,
        ),
        Rule(
            id=f"{NAME}.extreme_leap",
            ruleset=NAME,
            kind="soft",
            description="melodic leaps larger than two octaves within one track",
            check=_check_leaps,
        ),
    ),
)
