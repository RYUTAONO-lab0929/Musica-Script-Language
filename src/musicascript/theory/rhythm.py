"""Rhythmic transforms and medieval isorhythm (talea x color).

Durations are exact `Fraction`s (ints, Fractions, `"3/8"` strings; floats via their decimal
repr, e.g. `0.75` → 3/4). Units are whatever the caller uses (beats, breves, ...).

Transforms
----------
- `augment(durs, f)` / `diminish(durs, f)`: multiply / divide every duration by f > 0.
- `retrograde(seq)`, `rotate(seq, k)`: reverse; rotate left by k (any sequence).
- `is_nonretrogradable(durs)`: the duration sequence reads the same backwards (a palindrome),
  Messiaen's "non-retrogradable rhythm" (Olivier Messiaen, *Technique de mon langage
  musical*, Paris: Leduc, 1944).
- `added_value(durs, index, value, how)`: Messiaen's "added value" (same source): a short
  value added to a rhythm, either as an extra note/rest inserted after `durs[index]`
  (`how="insert"`) or by lengthening `durs[index]` (`how="extend"`, like adding a dot).
  The returned list only carries durations: whether an inserted value is a note or a rest
  is left to the caller.

Isorhythm
---------
A *talea* is a repeating duration pattern, a *color* a repeating pitch pattern; in an
isorhythmic tenor they are laid against each other and need not have equal lengths.
`isorhythm(color, talea, ...)` generates the events; `rests` marks talea positions that are
rests (they consume a duration but no color pitch); `talea_factors` gives a duration
multiplier per talea statement (e.g. `[1, 1, Fraction(1, 2), Fraction(1, 2)]` for a
diminution section).

`detect_isorhythm(events)` finds the smallest color period (over the pitched events) and the
smallest talea period (over durations and rest flags) and reports it with per-statement
factors. To avoid calling ordinary rhythms "isorhythmic", a talea must be non-trivial:

- at least 2 events per statement, with at least 2 distinct (duration, rest) values
  (so `[1]*8` or value pairs like `[2, 2, 1, 1, 1, 1, 2, 2]` are not taleae);
- stated at least twice (period <= length / 2); a trailing incomplete statement must agree
  with the start of the pattern;
- with `scaled=True`, a statement may be a uniformly scaled copy of the first only for the
  simple factors in `TALEA_FACTORS` (1/3, 1/2, 2/3, 3/2, 2, 3), the factor may change only
  between *sections* of at least two complete statements, and there are at most
  `MAX_TALEA_SECTIONS` (4) sections (e.g. factors 1, 1, 1/2, 1/2, or four sections with
  factors 1, 2/3, 1/3, 1/2, the proportions 6:4:2:3). Periods are first searched with
  at most 3 sections (the earlier limit) and only then with 4, so a smaller period with 4
  sections never replaces a larger one with at most 3 (a two-section block stated twice
  stays one talea with two sections).

These thresholds are heuristics of this implementation, not historical rules.

Pitches are compared exactly as given (use integer steps, `Fraction`s or rounded cents — see
`musicascript.theory.isorhythm_from_track`); nothing is snapped to 12-EDO.
"""

from __future__ import annotations

import numbers
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from math import lcm
from typing import Any, Literal, TypeVar

from musicascript.echo import shorten
from musicascript.theory.core import TheoryError

T = TypeVar("T")

TALEA_FACTORS = frozenset(
    {Fraction(1, 3), Fraction(1, 2), Fraction(2, 3), Fraction(3, 2), Fraction(2), Fraction(3)}
)
MAX_TALEA_SECTIONS = 4
_EARLIER_TALEA_SECTIONS = 3  # the limit before #59; searched first (see talea_period)


def as_duration(value: object) -> Fraction:
    if isinstance(value, bool):
        raise TheoryError(f"not a duration: {shorten(repr(value))}")
    if isinstance(value, Fraction):
        d = value
    elif isinstance(value, numbers.Integral):
        d = Fraction(int(value))
    elif isinstance(value, float):
        d = Fraction(repr(value))
    elif isinstance(value, str):
        d = Fraction(value.strip())
    else:
        raise TheoryError(f"not a duration: {shorten(repr(value))}")
    if d <= 0:
        raise TheoryError(f"durations must be positive, got {d}")
    return d


def durations(values: Iterable[object]) -> list[Fraction]:
    return [as_duration(v) for v in values]


def augment(durs: Iterable[object], factor: object = 2) -> list[Fraction]:
    f = as_duration(factor)
    return [d * f for d in durations(durs)]


def diminish(durs: Iterable[object], factor: object = 2) -> list[Fraction]:
    f = as_duration(factor)
    return [d / f for d in durations(durs)]


def retrograde(seq: Sequence[T]) -> list[T]:
    return list(reversed(seq))


def rotate(seq: Sequence[T], k: int) -> list[T]:
    """Rotate left by k (`rotate([a, b, c], 1) == [b, c, a]`); negative k rotates right."""
    if not seq:
        return []
    k %= len(seq)
    return list(seq[k:]) + list(seq[:k])


def is_nonretrogradable(durs: Iterable[object]) -> bool:
    d = durations(durs)
    return d == d[::-1]


def added_value(
    durs: Iterable[object],
    index: int,
    value: object | None = None,
    how: Literal["insert", "extend"] = "insert",
) -> list[Fraction]:
    """Add a short value at `index` (default value: the smallest duration in the rhythm)."""
    d = durations(durs)
    if not d:
        raise TheoryError("added value needs a non-empty rhythm")
    if not -len(d) <= index < len(d):
        raise TheoryError(f"index {index} out of range for {len(d)} durations")
    index %= len(d)
    v = as_duration(value) if value is not None else min(d)
    if how == "insert":
        return d[: index + 1] + [v] + d[index + 1 :]
    if how == "extend":
        return d[:index] + [d[index] + v] + d[index + 1 :]
    raise TheoryError(f"how must be 'insert' or 'extend', got {how!r}")


# --------------------------------------------------------------------------- isorhythm


@dataclass(frozen=True)
class IsoEvent:
    pitch: Hashable | None  # None = rest
    dur: Fraction

    @property
    def is_rest(self) -> bool:
        return self.pitch is None


def isorhythm(
    color: Sequence[Hashable],
    talea: Sequence[object],
    *,
    rests: Iterable[int] = (),
    statements: int | None = None,
    talea_factors: Sequence[object] | None = None,
) -> list[IsoEvent]:
    """Lay `color` against `talea`.

    `statements`: number of talea statements; default = until color and talea end together
    (lcm of the color length and the number of pitched talea positions, in pitched events).
    `talea_factors`: per-statement duration multipliers (length = statements, or it sets the
    number of statements when `statements` is None).
    """
    tal = durations(talea)
    if not color or not tal:
        raise TheoryError("color and talea must both be non-empty")
    rest_idx = set(rests)
    if any(not 0 <= i < len(tal) for i in rest_idx):
        raise TheoryError("rest indices must lie inside the talea")
    pitched_per_talea = len(tal) - len(rest_idx)
    if pitched_per_talea == 0:
        raise TheoryError("the talea has no pitched positions")
    if statements is None:
        if talea_factors is not None:
            statements = len(talea_factors)
        else:
            statements = lcm(len(color), pitched_per_talea) // pitched_per_talea
    if statements < 1:
        raise TheoryError("statements must be >= 1")
    factors = [Fraction(1)] * statements
    if talea_factors is not None:
        if len(talea_factors) != statements:
            raise TheoryError("talea_factors must give one factor per talea statement")
        factors = [as_duration(f) for f in talea_factors]
    out: list[IsoEvent] = []
    c = 0
    for s in range(statements):
        for i, d in enumerate(tal):
            if i in rest_idx:
                out.append(IsoEvent(None, d * factors[s]))
            else:
                out.append(IsoEvent(color[c % len(color)], d * factors[s]))
                c += 1
    return out


def smallest_period(seq: Sequence[Any]) -> int | None:
    """Smallest p with seq[i] == seq[i+p] for all i, stated at least twice (p <= len/2)."""
    n = len(seq)
    for p in range(1, n // 2 + 1):
        if all(seq[i] == seq[i + p] for i in range(n - p)):
            return p
    return None


@dataclass(frozen=True)
class TaleaPeriod:
    period: int  # events per talea statement
    factors: tuple[Fraction, ...]  # duration multiplier of each (possibly partial) statement


def talea_period(
    durs: Sequence[object], rest_flags: Sequence[bool] | None = None, *, scaled: bool = True
) -> TaleaPeriod | None:
    """Smallest non-trivial talea period (see module docstring for the constraints); with
    `scaled`, statements may be the first one times a factor from `TALEA_FACTORS`."""
    d = durations(durs)
    flags = list(rest_flags) if rest_flags is not None else [False] * len(d)
    if len(flags) != len(d):
        raise TheoryError("rest_flags must match durations")
    if not scaled:
        return _smallest_talea(d, flags, scaled=False, max_sections=1)
    # Search with the earlier 3-section limit first, so raising the limit to
    # MAX_TALEA_SECTIONS never changes a result that was valid before: e.g. a two-section
    # block (A, A, A/2, A/2) stated twice stays period 4|A| with factors (1, 1), not period
    # |A| with four sections (1, 1, 1/2, 1/2, 1, 1, 1/2, 1/2).
    for limit in sorted({min(_EARLIER_TALEA_SECTIONS, MAX_TALEA_SECTIONS), MAX_TALEA_SECTIONS}):
        found = _smallest_talea(d, flags, scaled=True, max_sections=limit)
        if found is not None:
            return found
    return None


def _smallest_talea(
    d: list[Fraction], flags: list[bool], *, scaled: bool, max_sections: int
) -> TaleaPeriod | None:
    n = len(d)
    for p in range(2, n // 2 + 1):
        if any(flags[i] != flags[i % p] for i in range(n)):
            continue
        if len({(d[i], flags[i]) for i in range(p)}) < 2:
            continue  # a one-value pattern is not a talea
        factors: list[Fraction] = []
        ok = True
        for start in range(0, n, p):
            chunk = d[start : start + p]
            f = chunk[0] / d[0]
            if f != 1 and (not scaled or f not in TALEA_FACTORS):
                ok = False
                break
            if any(chunk[j] != d[j] * f for j in range(len(chunk))):
                ok = False
                break
            factors.append(f)
        if ok and (not scaled or _sections_ok(factors, n % p != 0, max_sections)):
            return TaleaPeriod(p, tuple(factors))
    return None


def _sections_ok(factors: list[Fraction], partial_last: bool, max_sections: int) -> bool:
    complete = factors[:-1] if partial_last else factors
    runs: list[list[Fraction]] = []
    for f in complete:
        if runs and runs[-1][0] == f:
            runs[-1].append(f)
        else:
            runs.append([f])
    if len(runs) > max_sections:
        return False
    if len(runs) > 1 and any(len(r) < 2 for r in runs):
        return False
    return not (partial_last and complete and factors[-1] != complete[-1])


@dataclass(frozen=True)
class IsorhythmAnalysis:
    color_period: int | None  # pitched events per color statement
    talea: TaleaPeriod | None
    color: tuple[Hashable, ...] = field(default=())
    talea_pattern: tuple[Fraction, ...] = field(default=())

    @property
    def is_isorhythmic(self) -> bool:
        return self.talea is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "color_period": self.color_period,
            "color": [str(c) for c in self.color],
            "talea_period": self.talea.period if self.talea else None,
            "talea": [str(t) for t in self.talea_pattern],
            "talea_factors": [str(f) for f in self.talea.factors] if self.talea else [],
            "isorhythmic": self.is_isorhythmic,
        }


def detect_isorhythm(events: Sequence[IsoEvent], *, scaled: bool = True) -> IsorhythmAnalysis:
    pitches = [e.pitch for e in events if not e.is_rest]
    cp = smallest_period(pitches)
    tp = talea_period([e.dur for e in events], [e.is_rest for e in events], scaled=scaled)
    return IsorhythmAnalysis(
        color_period=cp,
        talea=tp,
        color=tuple(pitches[:cp]) if cp else (),
        talea_pattern=tuple(e.dur for e in events[: tp.period]) if tp else (),
    )
