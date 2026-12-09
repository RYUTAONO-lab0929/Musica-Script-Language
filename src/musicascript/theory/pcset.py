"""Pitch-class set analysis: normal form, prime form, interval-class vector, Forte numbers.

Pitch classes are integers modulo `modulus` (default 12). The set algorithms (normal form,
prime form, interval-class vector) work in any modulus, so a 19-EDO step set can be
analysed with `modulus=19`. Forte numbers exist only for 12 pitch classes.

**No silent rounding.** Every function here takes integer pitch classes. A non-integer value
(e.g. `60.5`, a quarter tone above middle C) raises `OffGridError`; so does a `NoteView`
that is more than `GRID_TOLERANCE_CENTS` away from 12-EDO (see `pc_of_note`). Microtonal
material must be analysed with an explicit `modulus` on integer steps of its own EDO.

**Two prime-form algorithms.** Normal form chooses, among the rotations of the sorted set,
the one with the smallest span (first to last). Ties are broken differently:

- `"forte"` (Allen Forte, *The Structure of Atonal Music*, Yale University Press, 1973):
  smallest interval first-to-second, then first-to-third, ... ("packed to the left").
- `"rahn"` (John Rahn, *Basic Atonal Theory*, Longman, 1980): smallest interval
  first-to-penultimate, then first-to-antepenultimate, ... ("packed from the right").

The prime form is the better (by the same criterion) of the transposed-to-0 normal forms of
the set and of its inversion. The two algorithms give different prime forms for exactly six
12-pc set classes: 5-20, 6-Z29, 6-31, 7-Z18, 7-20 and 8-26 (checked exhaustively in the
tests). The default here is `"forte"`, because the Forte table below is keyed by it.

**Forte table.** `FORTE_PRIME_FORMS` lists, for cardinalities 3-6, the set classes in Forte's
numbering (Forte 1973, list of prime forms) with their Forte prime forms. Cardinalities 7-9 are not
typed in: they are *derived* from Forte's complement rule (`n-k` is the complement class of
`(12-n)-k`, Z-labels included), which is how his list is organised. Cardinalities 1-2 and
10-12 (`1-1`, `2-1`..`2-6` by interval class, `10-k`, `11-1`, `12-1`) follow the same
conventions as commonly extended in later literature; Forte's list covers 3-9.
The tests check that the table is a partition of all 12-pc set classes, that every typed
prime form is the Forte prime form of its class, that the Z-labels are exactly the classes
sharing an interval-class vector with another class, and many individual textbook values.
"""

from __future__ import annotations

import numbers
from collections.abc import Iterable, Sequence
from itertools import combinations
from typing import Literal

from musicascript.echo import shorten
from musicascript.theory.core import TheoryError
from musicascript.theory.view import GRID_TOLERANCE_CENTS, NoteView

PrimeAlgorithm = Literal["forte", "rahn"]
PCSet = tuple[int, ...]


class OffGridError(TheoryError):
    """A pitch is not an integer pitch class of the requested modulus (no silent rounding)."""


# --------------------------------------------------------------------------- input checks


def as_pc(value: object, modulus: int = 12) -> int:
    """Validate one pitch class / step number and reduce it modulo `modulus`.

    Integers (and integral floats such as `7.0`, e.g. from IR meta) are accepted; anything
    else (fractional values, bools, strings) raises `OffGridError` / `TheoryError`.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise TheoryError(f"pitch class must be a number, got {shorten(repr(value))}")
    if isinstance(value, numbers.Integral):
        return int(value) % modulus
    f = float(value)
    if not f.is_integer():
        raise OffGridError(
            f"{shorten(repr(value))} is not an integer step of {modulus}-EDO; off-grid "
            "pitches are not rounded. Analyse microtonal material with an explicit modulus "
            "on integer steps."
        )
    return int(f) % modulus


def _check_modulus(modulus: int) -> None:
    if isinstance(modulus, bool) or not isinstance(modulus, int) or modulus < 1:
        raise TheoryError(f"modulus must be a positive integer, got {modulus!r}")


def pc_set(pcs: Iterable[object], modulus: int = 12) -> PCSet:
    """Sorted distinct pitch classes (validated, reduced modulo `modulus`)."""
    _check_modulus(modulus)
    return tuple(sorted({as_pc(p, modulus) for p in pcs}))


def pc_of_note(note: NoteView) -> int:
    """12-EDO pitch class of a note in a 12-EDO piece; refuses off-grid notes.

    The caller must make sure the piece is in 12-EDO (`ScoreView.tuning_key == "edo12"`);
    `NoteView.midi` is only a 12-EDO step there.
    """
    if not note.on_12edo_grid:
        raise OffGridError(
            f"note at {note.start:.3f} s in track '{note.track}' ({note.freq:.2f} Hz) is "
            f"{note.cents:+.1f} cents from 12-EDO (tolerance {GRID_TOLERANCE_CENTS:g}); "
            "it is not rounded to a pitch class"
        )
    return note.midi % 12


# --------------------------------------------------------------------------- transforms


def transpose(pcs: Iterable[object], n: object, modulus: int = 12) -> PCSet:
    """T_n: add `n` to every pitch class (order kept, duplicates kept)."""
    _check_modulus(modulus)
    t = as_pc(n, modulus)
    return tuple((as_pc(p, modulus) + t) % modulus for p in pcs)


def invert(pcs: Iterable[object], n: object = 0, modulus: int = 12) -> PCSet:
    """T_n I: invert around 0, then transpose by `n` (order kept)."""
    _check_modulus(modulus)
    t = as_pc(n, modulus)
    return tuple((t - as_pc(p, modulus)) % modulus for p in pcs)


# --------------------------------------------------------------------------- normal / prime


def _offsets(rot: Sequence[int], modulus: int) -> tuple[int, ...]:
    return tuple((p - rot[0]) % modulus for p in rot)


def _packing_key(offs: tuple[int, ...], algorithm: PrimeAlgorithm) -> tuple[int, ...]:
    if len(offs) < 2:
        return offs
    if algorithm == "forte":
        return (offs[-1],) + offs[1:-1]
    if algorithm == "rahn":
        return (offs[-1],) + tuple(reversed(offs[1:-1]))
    raise TheoryError(f"unknown prime-form algorithm {algorithm!r}; use 'forte' or 'rahn'")


def normal_form(
    pcs: Iterable[object], modulus: int = 12, algorithm: PrimeAlgorithm = "forte"
) -> PCSet:
    """Most compact rotation of the set (see module docstring for the tie-breaks).

    A full tie (a transpositionally symmetric set) is resolved by the lowest first pitch
    class. The empty set's normal form is `()`.
    """
    s = pc_set(pcs, modulus)
    if not s:
        return ()
    rotations = [s[i:] + s[:i] for i in range(len(s))]
    return min(rotations, key=lambda r: (_packing_key(_offsets(r, modulus), algorithm), r[0]))


def prime_form(
    pcs: Iterable[object], modulus: int = 12, algorithm: PrimeAlgorithm = "forte"
) -> PCSet:
    """Prime form (set-class representative starting on 0) under T_n/T_nI equivalence."""
    s = pc_set(pcs, modulus)
    if not s:
        return ()
    a = _offsets(normal_form(s, modulus, algorithm), modulus)
    b = _offsets(normal_form(invert(s, 0, modulus), modulus, algorithm), modulus)
    return min(a, b, key=lambda o: (_packing_key(o, algorithm), o))


def interval_class_vector(pcs: Iterable[object], modulus: int = 12) -> tuple[int, ...]:
    """Counts of interval classes 1..modulus//2 between all pairs of distinct pcs."""
    s = pc_set(pcs, modulus)
    vec = [0] * (modulus // 2)
    for a, b in combinations(s, 2):
        d = (b - a) % modulus
        ic = min(d, modulus - d)
        vec[ic - 1] += 1
    return tuple(vec)


def icv_string(vector: Sequence[int]) -> str:
    """`<001110>`-style rendering (each count is a single digit for 12-pc sets)."""
    return "<" + "".join(str(v) for v in vector) + ">"


def complement(pcs: Iterable[object], modulus: int = 12) -> PCSet:
    s = set(pc_set(pcs, modulus))
    return tuple(p for p in range(modulus) if p not in s)


# --------------------------------------------------------------------------- Forte table


def _pcs(text: str) -> PCSet:
    return tuple(int(c, 16) if c not in "TE" else (10 if c == "T" else 11) for c in text)


# Forte 1973: name -> Forte prime form (digits; T = 10). Cardinalities 3-6.
_FORTE_TYPED: dict[str, str] = {
    # trichords
    "3-1": "012", "3-2": "013", "3-3": "014", "3-4": "015", "3-5": "016", "3-6": "024",
    "3-7": "025", "3-8": "026", "3-9": "027", "3-10": "036", "3-11": "037", "3-12": "048",
    # tetrachords
    "4-1": "0123", "4-2": "0124", "4-3": "0134", "4-4": "0125", "4-5": "0126",
    "4-6": "0127", "4-7": "0145", "4-8": "0156", "4-9": "0167", "4-10": "0235",
    "4-11": "0135", "4-12": "0236", "4-13": "0136", "4-14": "0237", "4-Z15": "0146",
    "4-16": "0157", "4-17": "0347", "4-18": "0147", "4-19": "0148", "4-20": "0158",
    "4-21": "0246", "4-22": "0247", "4-23": "0257", "4-24": "0248", "4-25": "0268",
    "4-26": "0358", "4-27": "0258", "4-28": "0369", "4-Z29": "0137",
    # pentachords
    "5-1": "01234", "5-2": "01235", "5-3": "01245", "5-4": "01236", "5-5": "01237",
    "5-6": "01256", "5-7": "01267", "5-8": "02346", "5-9": "01246", "5-10": "01346",
    "5-11": "02347", "5-Z12": "01356", "5-13": "01248", "5-14": "01257", "5-15": "01268",
    "5-16": "01347", "5-Z17": "01348", "5-Z18": "01457", "5-19": "01367", "5-20": "01378",
    "5-21": "01458", "5-22": "01478", "5-23": "02357", "5-24": "01357", "5-25": "02358",
    "5-26": "02458", "5-27": "01358", "5-28": "02368", "5-29": "01368", "5-30": "01468",
    "5-31": "01369", "5-32": "01469", "5-33": "02468", "5-34": "02469", "5-35": "02479",
    "5-Z36": "01247", "5-Z37": "03458", "5-Z38": "01258",
    # hexachords
    "6-1": "012345", "6-2": "012346", "6-Z3": "012356", "6-Z4": "012456",
    "6-5": "012367", "6-Z6": "012567", "6-7": "012678", "6-8": "023457",
    "6-9": "012357", "6-Z10": "013457", "6-Z11": "012457", "6-Z12": "012467",
    "6-Z13": "013467", "6-14": "013458", "6-15": "012458", "6-16": "014568",
    "6-Z17": "012478", "6-18": "012578", "6-Z19": "013478", "6-20": "014589",
    "6-21": "023468", "6-22": "012468", "6-Z23": "023568", "6-Z24": "013468",
    "6-Z25": "013568", "6-Z26": "013578", "6-27": "013469", "6-Z28": "013569",
    "6-Z29": "013689", "6-30": "013679", "6-31": "013589", "6-32": "024579",
    "6-33": "023579", "6-34": "013579", "6-35": "02468T", "6-Z36": "012347",
    "6-Z37": "012348", "6-Z38": "012378", "6-Z39": "023458", "6-Z40": "012358",
    "6-Z41": "012368", "6-Z42": "012369", "6-Z43": "012568", "6-Z44": "012569",
    "6-Z45": "023469", "6-Z46": "012469", "6-Z47": "012479", "6-Z48": "012579",
    "6-Z49": "013479", "6-Z50": "014679",
}  # fmt: skip


def _split_name(name: str) -> tuple[int, bool, int]:
    card, rest = name.split("-")
    z = rest.startswith("Z")
    return int(card), z, int(rest[1:] if z else rest)


def _build_forte_table() -> dict[str, PCSet]:
    table: dict[str, PCSet] = {"0-1": (), "1-1": (0,)}
    for ic in range(1, 7):
        table[f"2-{ic}"] = (0, ic)
    for name, digits in _FORTE_TYPED.items():
        table[name] = _pcs(digits)
    # Complement rule: (12-n)-k is the complement class of n-k, with the same Z label.
    for name in [n for n in table if 0 <= _split_name(n)[0] <= 5]:
        card, z, k = _split_name(name)
        comp = f"{12 - card}-{'Z' if z else ''}{k}"
        table[comp] = prime_form(complement(table[name]))
    return dict(
        sorted(table.items(), key=lambda kv: (_split_name(kv[0])[0], _split_name(kv[0])[2]))
    )


FORTE_PRIME_FORMS: dict[str, PCSet] = _build_forte_table()
_BY_PRIME: dict[PCSet, str] = {pf: name for name, pf in FORTE_PRIME_FORMS.items()}


def forte_number(pcs: Iterable[object]) -> str:
    """Forte name (e.g. `"4-Z15"`) of a 12-pc set (any transposition/inversion/order)."""
    return _BY_PRIME[prime_form(pcs, 12, "forte")]


def forte_prime_form(name: str) -> PCSet:
    """Forte prime form of a Forte name. The `Z` may be omitted (`"4-15"` == `"4-Z15"`)."""
    key = name.strip().upper()
    if key in FORTE_PRIME_FORMS:
        return FORTE_PRIME_FORMS[key]
    for n, pf in FORTE_PRIME_FORMS.items():
        if n.replace("Z", "") == key.replace("Z", ""):
            return pf
    raise TheoryError(f"unknown Forte set-class name {shorten(repr(name))}")


def z_partner(pcs: Iterable[object]) -> str | None:
    """Forte name of the Z-related class (same ICV, different class), if any."""
    pf = prime_form(pcs)
    vec = interval_class_vector(pf)
    for name, other in FORTE_PRIME_FORMS.items():
        if len(other) == len(pf) and other != pf and interval_class_vector(other) == vec:
            return name
    return None
