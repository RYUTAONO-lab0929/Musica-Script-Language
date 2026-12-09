"""Twelve-tone (and n-tone) rows: validation, P/I/R/RI forms, the row matrix, identification.

**Label convention (chosen here, used everywhere in this module).** Forms are labelled by
pitch class, not relative to the given row:

- `P<n>`: the prime form that *begins* on pitch class n.
- `I<n>`: the inversion that *begins* on pitch class n.
- `R<n>`: the retrograde of `P<n>` (so it *ends* on n).
- `RI<n>`: the retrograde of `I<n>` (so it *ends* on n).

So a row given as `[3, ...]` is `P3`, not `P0`. (The other widespread convention calls the
given row P0 whatever its first pitch class; convert with `relative_label`.)

The matrix (`row_matrix`) has the given row as its top line and its inversion on the same
first pitch class down the left column; line i is `P<matrix[i][0]>`, read right-to-left it is
the matching `R`; column j read downward is `I<matrix[0][j]>`, upward the matching `RI`.

Rows are integer pitch classes; any modulus works (`modulus=12` default) as long as the row
contains every pitch class of the modulus exactly once. Non-integer input raises
`OffGridError` (no rounding).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from musicascript.echo import shorten
from musicascript.theory.core import TheoryError
from musicascript.theory.pcset import PCSet, as_pc


class RowError(TheoryError):
    """The sequence is not a row (each pitch class of the modulus exactly once)."""


def validate_row(row: Iterable[object], modulus: int = 12) -> PCSet:
    """Return the row as a tuple of pcs, or raise `RowError` naming duplicates / missing pcs."""
    pcs = tuple(as_pc(p, modulus) for p in row)
    counts = Counter(pcs)
    dup = sorted(p for p, c in counts.items() if c > 1)
    missing = sorted(set(range(modulus)) - set(pcs))
    if dup or missing or len(pcs) != modulus:
        raise RowError(
            f"not a {modulus}-tone row (length {len(pcs)}): "
            f"repeated {dup or 'none'}, missing {missing or 'none'}"
        )
    return pcs


def _p(row: PCSet, n: int, modulus: int) -> PCSet:
    return tuple((p - row[0] + n) % modulus for p in row)


def _i(row: PCSet, n: int, modulus: int) -> PCSet:
    return tuple((row[0] - p + n) % modulus for p in row)


def row_form(row: Iterable[object], label: str, modulus: int = 12) -> PCSet:
    """The form named `label` (`"P0"`, `"I7"`, `"R11"`, `"RI4"`) of `row`."""
    r = validate_row(row, modulus)
    lab = label.strip().upper()
    for prefix in ("RI", "P", "I", "R"):
        if lab.startswith(prefix) and lab[len(prefix) :].isdigit():
            n = int(lab[len(prefix) :])
            if not 0 <= n < modulus:
                break
            if prefix == "P":
                return _p(r, n, modulus)
            if prefix == "I":
                return _i(r, n, modulus)
            if prefix == "R":
                return _p(r, n, modulus)[::-1]
            return _i(r, n, modulus)[::-1]
    raise TheoryError(
        f"bad row-form label {shorten(repr(label))}; expected P<n>, I<n>, R<n> or RI<n>"
    )


def row_forms(row: Iterable[object], modulus: int = 12) -> dict[str, PCSet]:
    """All 4 x modulus labelled forms (labels may name equal forms for symmetric rows)."""
    r = validate_row(row, modulus)
    out: dict[str, PCSet] = {}
    for kind in ("P", "I", "R", "RI"):
        for n in range(modulus):
            out[f"{kind}{n}"] = row_form(r, f"{kind}{n}", modulus)
    return out


def row_matrix(row: Iterable[object], modulus: int = 12) -> tuple[PCSet, ...]:
    """The modulus x modulus row matrix (see module docstring for how to read it)."""
    r = validate_row(row, modulus)
    left = _i(r, r[0], modulus)
    return tuple(_p(r, n, modulus) for n in left)


def identify_row_form(seq: Iterable[object], row: Iterable[object], modulus: int = 12) -> list[str]:
    """Labels of every form of `row` equal to `seq` (empty if none). Order: P, I, R, RI."""
    s = tuple(as_pc(p, modulus) for p in seq)
    return [lab for lab, form in row_forms(row, modulus).items() if form == s]


def matching_prefix(seq: Sequence[int], forms: dict[str, PCSet]) -> tuple[int, list[str]]:
    """Longest prefix of `seq` that begins some form; returns (length, labels achieving it)."""
    best = 0
    labels: list[str] = []
    for lab, form in forms.items():
        k = 0
        while k < len(seq) and k < len(form) and seq[k] == form[k]:
            k += 1
        if k > best:
            best, labels = k, [lab]
        elif k == best:
            labels.append(lab)
    return best, labels


def relative_label(label: str, row: Iterable[object], modulus: int = 12) -> str:
    """Convert a pitch-class label to the 'given row = P0' convention (`P3` of a row that
    starts on 3 becomes `P0`; `I3` becomes `I0`; R/RI likewise)."""
    r = validate_row(row, modulus)
    row_form(r, label, modulus)  # validates the label (raises TheoryError)
    lab = label.strip().upper()
    prefix = "RI" if lab.startswith("RI") else lab[0]
    n = int(lab[len(prefix) :])
    return f"{prefix}{(n - r[0]) % modulus}"
