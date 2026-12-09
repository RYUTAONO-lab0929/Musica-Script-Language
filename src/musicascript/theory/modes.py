"""Scales and modes in any EDO or ratio tuning (12-EDO is one case, not the assumption).

A `Scale` is a set of degrees inside one period (normally the 2/1 octave) given in one of
three exact-enough representations:

- `Scale.edo(n, steps)`: integer steps of n-EDO (exact).
- `Scale.from_ratios(ratios)`: frequency ratios as `Fraction`s (exact; period 2/1 unless
  given).
- `Scale.from_cents(cents)`: cents values (float; compared with a tolerance).

`mode(k)` is the k-th rotation: the scale re-read starting on degree k, re-zeroed (for
ratios: divided by the new tonic ratio and period-reduced). `modes()` lists all rotations.

**Diatonic mode names.** `diatonic_mode_name` names a 7-note scale whose step pattern has
exactly two sizes, five large (L) and two small (s) arranged as a rotation of `LLsLLLs`:
Ionian `LLsLLLs`, Dorian `LsLLLsL`, Phrygian `sLLLsLL`, Lydian `LLLsLLs`, Mixolydian
`LLsLLsL`, Aeolian `LsLLsLL`, Locrian `sLLsLLL`. In 12-EDO this is the usual 2/1 semitone
pattern; the same names are given to the diatonic scales of e.g. 19-EDO (3/2), 31-EDO (5/3)
or Pythagorean tuning (9/8, 256/243). These names are the modern rotation names of the
diatonic scale, not a claim about medieval church-mode practice (final, ambitus, reciting
tone are not modelled).

Membership (`contains`) is exact for EDO steps and ratios, and uses `tolerance_cents`
(default 0.5 cents) for cents scales; nothing is silently snapped to a 12-EDO grid.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from musicascript.echo import shorten
from musicascript.ir.models import Tuning
from musicascript.theory.core import TheoryError
from musicascript.theory.pcset import as_pc
from musicascript.tuning.intervals import as_fraction, ratio_to_cents

Kind = Literal["edo", "ratios", "cents"]

DIATONIC_MODES: tuple[tuple[str, str], ...] = (
    ("ionian", "LLsLLLs"),
    ("dorian", "LsLLLsL"),
    ("phrygian", "sLLLsLL"),
    ("lydian", "LLLsLLs"),
    ("mixolydian", "LLsLLsL"),
    ("aeolian", "LsLLsLL"),
    ("locrian", "sLLsLLL"),
)
DEFAULT_TOLERANCE_CENTS = 0.5


@dataclass(frozen=True)
class Scale:
    """Sorted degrees within one period, the first being 0 (or 1/1)."""

    kind: Kind
    degrees: tuple[int | Fraction | float, ...]
    period: int | Fraction | float  # n (EDO), period ratio, or period in cents

    # ------------------------------------------------------------------ constructors

    @staticmethod
    def edo(divisions: int, steps: Iterable[object]) -> Scale:
        if isinstance(divisions, bool) or not isinstance(divisions, int) or divisions < 1:
            raise TheoryError(f"EDO divisions must be a positive integer, got {divisions!r}")
        degs = sorted({as_pc(s, divisions) for s in steps})
        if not degs:
            raise TheoryError("a scale needs at least one degree")
        root = degs[0]
        return Scale("edo", tuple(sorted((d - root) % divisions for d in degs)), divisions)

    @staticmethod
    def from_ratios(ratios: Iterable[object], period: object = 2) -> Scale:
        p = as_fraction(period)
        if p <= 1:
            raise TheoryError(f"period ratio must be > 1, got {p}")
        reduced = sorted({_reduce_fraction(as_fraction(r), p) for r in ratios})
        if not reduced:
            raise TheoryError("a scale needs at least one degree")
        root = reduced[0]
        return Scale("ratios", tuple(sorted(_reduce_fraction(r / root, p) for r in reduced)), p)

    @staticmethod
    def from_cents(cents: Iterable[float], period: float = 1200.0) -> Scale:
        if period <= 0:
            raise TheoryError("period in cents must be positive")
        vals = sorted({float(c) % period for c in cents})
        if not vals:
            raise TheoryError("a scale needs at least one degree")
        root = vals[0]
        return Scale("cents", tuple(sorted((c - root) % period for c in vals)), float(period))

    @staticmethod
    def from_tuning(t: Tuning) -> Scale:
        """The step set of an IR tuning: all n steps of an EDO, its ratio steps as exact
        Fractions (each IR float converted through its decimal repr, e.g. 1.25 -> 5/4), or its
        cents steps."""
        if t.kind == "edo":
            n = t.divisions or 12
            return Scale.edo(n, range(n))
        if t.kind == "ratios":
            return Scale.from_ratios(t.steps)
        return Scale.from_cents(t.steps)

    # ------------------------------------------------------------------ queries

    def __len__(self) -> int:
        return len(self.degrees)

    def cents(self) -> tuple[float, ...]:
        """Degrees in cents above the first degree."""
        if self.kind == "edo":
            n = int(self.period)
            return tuple(1200.0 * int(d) / n for d in self.degrees)
        if self.kind == "ratios":
            return tuple(ratio_to_cents(d) for d in self.degrees)
        return tuple(float(d) for d in self.degrees)

    def steps(self) -> tuple[int, ...] | tuple[Fraction, ...] | tuple[float, ...]:
        """Successive intervals between degrees, the last one wrapping to the period
        (EDO: step counts; ratios: Fractions; cents: cents)."""
        d = list(self.degrees)
        if self.kind == "edo":
            n = int(self.period)
            ints = [int(x) for x in d] + [n]
            return tuple(b - a for a, b in zip(ints, ints[1:], strict=False))
        if self.kind == "ratios":
            fr = [Fraction(x) for x in d] + [Fraction(self.period)]
            return tuple(b / a for a, b in zip(fr, fr[1:], strict=False))
        fl = [float(x) for x in d] + [float(self.period)]
        return tuple(b - a for a, b in zip(fl, fl[1:], strict=False))

    def mode(self, k: int) -> Scale:
        """Rotation starting on degree `k` (0-based; any integer, taken modulo the size)."""
        n = len(self.degrees)
        k %= n
        if self.kind == "edo":
            m = int(self.period)
            ints = [int(x) for x in self.degrees]
            return Scale("edo", tuple(sorted((x - ints[k]) % m for x in ints)), m)
        if self.kind == "ratios":
            p = Fraction(self.period)
            fr = [Fraction(x) for x in self.degrees]
            return Scale("ratios", tuple(sorted(_reduce_fraction(x / fr[k], p) for x in fr)), p)
        per = float(self.period)
        fl = [float(x) for x in self.degrees]
        return Scale("cents", tuple(sorted((x - fl[k]) % per for x in fl)), per)

    def modes(self) -> list[Scale]:
        return [self.mode(k) for k in range(len(self.degrees))]

    def contains(
        self,
        pitch: object,
        tonic: object | None = None,
        tolerance_cents: float = DEFAULT_TOLERANCE_CENTS,
    ) -> bool:
        """Is `pitch` a degree of this scale built on `tonic`?

        EDO: `pitch`/`tonic` are integer steps (non-integers raise `OffGridError`).
        Ratios: `pitch`/`tonic` are ratios (exact, period-reduced).
        Cents: `pitch`/`tonic` are cents, matched within `tolerance_cents`.
        `tonic` defaults to 0 (EDO, cents) or 1/1 (ratios).
        """
        if self.kind == "edo":
            m = int(self.period)
            return (as_pc(pitch, m) - as_pc(tonic or 0, m)) % m in self.degrees
        if self.kind == "ratios":
            p = Fraction(self.period)
            rel = _reduce_fraction(
                as_fraction(pitch) / as_fraction(tonic if tonic is not None else 1), p
            )
            return rel in self.degrees
        per = float(self.period)
        relc = (float(pitch) - float(tonic or 0)) % per  # type: ignore[arg-type]
        return any(
            min(abs(relc - float(d)), per - abs(relc - float(d))) <= tolerance_cents
            for d in self.degrees
        )


def _reduce_fraction(r: Fraction, period: Fraction) -> Fraction:
    if r <= 0:
        raise TheoryError(f"ratio must be positive, got {r}")
    while r >= period:
        r /= period
    while r < 1:
        r *= period
    return r


def step_pattern(
    steps: Sequence[object], tolerance_cents: float = DEFAULT_TOLERANCE_CENTS
) -> str | None:
    """`L`/`s` string if the steps have exactly two distinct sizes, else None."""
    sizes = [_step_cents(s) for s in steps]
    distinct: list[float] = []
    for s in sorted(sizes):
        if not distinct or s - distinct[-1] > tolerance_cents:
            distinct.append(s)
    if len(distinct) != 2:
        return None
    small = distinct[0]
    return "".join("s" if abs(s - small) <= tolerance_cents else "L" for s in sizes)


def _step_cents(step: object) -> float:
    if isinstance(step, Fraction):
        return ratio_to_cents(step)
    return float(step)  # type: ignore[arg-type]


def diatonic_mode_name(scale: Scale) -> str | None:
    """Name of a diatonic (5L 2s) rotation, else None. See module docstring."""
    if len(scale) != 7:
        return None
    steps = scale.steps()
    if scale.kind == "edo":
        n = int(scale.period)
        sizes: list[object] = [1200.0 * int(s) / n for s in steps]
    else:
        sizes = list(steps)
    pat = step_pattern(sizes)
    if pat is None:
        return None
    for name, p in DIATONIC_MODES:
        if p == pat:
            return name
    return None


def diatonic_mode(name: str, edo: int = 12, large: int = 2, small: int = 1) -> Scale:
    """The named diatonic mode in `edo` with the given large/small step sizes
    (12-EDO: 2/1; 19-EDO: 3/2; 31-EDO: 5/3; 17-EDO: 3/1). 5*large + 2*small must equal edo."""
    if 5 * large + 2 * small != edo or not 0 < small < large:
        raise TheoryError(
            f"5*large + 2*small must equal {edo} with 0 < small < large "
            f"(got large={large}, small={small})"
        )
    for n, pat in DIATONIC_MODES:
        if n == name.strip().lower():
            acc, degs = 0, []
            for c in pat:
                degs.append(acc)
                acc += large if c == "L" else small
            return Scale.edo(edo, degs)
    raise TheoryError(
        f"unknown diatonic mode {shorten(repr(name))}; one of {[m for m, _ in DIATONIC_MODES]}"
    )
