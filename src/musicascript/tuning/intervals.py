"""Interval arithmetic for EDO and ratio tunings (pure, deterministic).

- `ratio_to_cents` / `cents_to_ratio` (float, 1200 cents = 2/1).
- `nearest_edo_step(interval, n)`: nearest step of n-EDO and the error in cents
  (step cents minus interval cents; positive = the EDO step is sharp).
- `octave_reduce(ratio, period=2)`: into [1, period).
- `as_fraction`, `reduce_ratio(num, den)`: exact ratios (`Fraction` is always in lowest terms).
- `prime_limit(ratio)`: largest prime factor of numerator and denominator ("n-limit");
  `odd_limit(ratio)`: largest odd part of numerator/denominator after octave removal.
- `stack(ratios, *, reduce=False, period=2)`: product of intervals; `reduce=True`
  period-reduces it (e.g. four 3/2 reduced → 81/64, the Pythagorean major third).

Ratios are exact (`Fraction`); floats are accepted where noted and converted through their
decimal representation (`0.75` → 3/4), never by approximation.
"""

from __future__ import annotations

import math
import numbers
from collections.abc import Iterable
from fractions import Fraction


def as_fraction(value: object) -> Fraction:
    """Exact positive ratio from a Fraction, int, `"3/2"` string, or float (via its repr)."""
    if isinstance(value, bool):
        raise ValueError(f"not a ratio: {value!r}")
    if isinstance(value, Fraction):
        r = value
    elif isinstance(value, numbers.Integral):
        r = Fraction(int(value))
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"not a ratio: {value!r}")
        r = Fraction(repr(value))
    elif isinstance(value, str):
        r = Fraction(value.strip())
    elif isinstance(value, numbers.Rational):
        r = Fraction(int(value.numerator), int(value.denominator))
    else:
        raise ValueError(f"not a ratio: {value!r}")
    if r <= 0:
        raise ValueError(f"ratio must be positive, got {r}")
    return r


def reduce_ratio(numerator: int, denominator: int) -> Fraction:
    """`num/den` in lowest terms (e.g. 6/4 → 3/2)."""
    if denominator == 0:
        raise ValueError("denominator must not be 0")
    return as_fraction(Fraction(numerator, denominator))


def ratio_to_cents(ratio: object) -> float:
    r = ratio if isinstance(ratio, float) else as_fraction(ratio)
    if r <= 0:
        raise ValueError(f"ratio must be positive, got {ratio!r}")
    return 1200.0 * math.log2(r)


def cents_to_ratio(cents: float) -> float:
    return float(2.0 ** (cents / 1200.0))


def octave_reduce(ratio: object, period: object = 2) -> Fraction:
    """Reduce a ratio into [1, period) by multiplying/dividing by the period."""
    r, p = as_fraction(ratio), as_fraction(period)
    if p <= 1:
        raise ValueError(f"period must be > 1, got {p}")
    while r >= p:
        r /= p
    while r < 1:
        r *= p
    return r


def nearest_edo_step(interval: object, divisions: int, *, cents: bool = False) -> tuple[int, float]:
    """Nearest step of `divisions`-EDO to `interval` (a ratio, or cents if `cents=True`).

    Returns `(step, error_cents)` where error = step's cents − interval's cents. Exact ties
    (an interval exactly between two steps) go to the lower step.
    """
    if isinstance(divisions, bool) or not isinstance(divisions, int) or divisions < 1:
        raise ValueError(f"divisions must be a positive integer, got {divisions!r}")
    c = float(interval) if cents else ratio_to_cents(interval)  # type: ignore[arg-type]
    exact = c * divisions / 1200.0
    step = math.floor(exact)
    if exact - step > 0.5:
        step += 1
    return step, step * 1200.0 / divisions - c


def _largest_prime_factor(n: int) -> int:
    largest, p = 1, 2
    while p * p <= n:
        while n % p == 0:
            largest, n = p, n // p
        p += 1
    return max(largest, n) if n > 1 else largest


def prime_limit(ratio: object) -> int:
    """Largest prime in numerator or denominator (1/1 → 1; 5/4 → 5; 7/4 → 7; 9/8 → 3)."""
    r = as_fraction(ratio)
    return max(_largest_prime_factor(r.numerator), _largest_prime_factor(r.denominator))


def _odd_part(n: int) -> int:
    while n % 2 == 0:
        n //= 2
    return n


def odd_limit(ratio: object) -> int:
    """Largest odd part of numerator/denominator (octave-equivalent: 5/4 → 5, 9/8 → 9)."""
    r = as_fraction(ratio)
    return max(_odd_part(r.numerator), _odd_part(r.denominator))


def stack(ratios: Iterable[object], *, reduce: bool = False, period: object = 2) -> Fraction:
    """Product of the intervals; `reduce=True` period-reduces the result."""
    out = Fraction(1)
    for r in ratios:
        out *= as_fraction(r)
    return octave_reduce(out, period) if reduce else out
