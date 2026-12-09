"""`serial.twelve_tone`: row adherence for twelve-tone pieces (12-EDO, serial styles only).

Scope: tuning `edo12`; styles `SERIAL_STYLES` (serial, twelve_tone, dodecaphonic, ...). The
rule also carries these tags in `Rule.scope`, so it never fires on a piece declared
common-practice (the engine refuses the ruleset first), and common-practice rulesets refuse
pieces declared serial.

The row comes from `meta.row` (a list of 12 pitch classes, e.g. `row: [0, 11, 7, 8, ...]`,
or a string `"0 e 7 8 3 1 2 t 6 5 4 9"` with t/e or a/b for 10/11). Without it the ruleset
raises `TheoryError`.

- soft `serial.twelve_tone.row_adherence`: each track's melodic line (highest note per
  onset) must be a succession of complete row forms (any P/I/R/RI). It is followed
  statement by statement, keeping every form consistent with the notes so far:
  - immediate repetitions of a pitch class are ignored (repeated notes, a restated pivot);
  - after a complete statement the next one may begin on the following note, or share the
    last note as its first one (elision, e.g. P4 ending on Bb followed by R4 from that Bb);
  - a final incomplete statement must be the beginning of a form;
  - at a deviation, one violation is reported at the note that leaves every candidate form;
    then the checker resynchronises silently at the next complete statement (starting on
    any note), so one omitted or wrong note gives one violation, not a cascade.

Simplifications (documented, not hidden): one track = one row stream (rows distributed
between voices, chords, and hexachordal combinatoriality are not modelled); soft because
serial practice routinely admits freedoms (repeated segments, omitted notes).

Off-grid notes (> 10 cents from 12-EDO) are never rounded to a pitch class and are listed by
the engine under `not_analysed`. In the row stream such a note is an *unknown* pitch class:
it may be a microtonally inflected row member (a quarter-tone-sharp Ab standing for the Ab of
the row) or an extra note outside the row. Both readings are kept: every candidate form may
either skip it or consume it as its next member, but only if that member is one of the two
12-EDO pitch classes the note lies between (Ab4+45c may stand for Ab or A, never for C). So
an off-grid note never causes a violation by itself, and the grid notes on either side are
not forced to be consecutive row members. Repeated pitch classes are still recognised across
it (G4, G4+30c, G4 is one repeated G); elision is not, since the shared note's class is
unknown.
"""

from __future__ import annotations

import math

from musicascript.echo import shorten
from musicascript.theory.core import Rule, Ruleset, TheoryError, Violation
from musicascript.theory.posttonal import SERIAL_STYLES
from musicascript.theory.serial import RowError, row_forms, validate_row
from musicascript.theory.view import NoteView, ScoreView

NAME = "serial.twelve_tone"
_PC_TOKENS = {"t": 10, "a": 10, "e": 11, "b": 11}


def parse_row(value: object) -> tuple[int, ...]:
    """Row from `meta.row` (list of numbers or whitespace/comma separated string)."""
    items: list[object]
    if isinstance(value, list):
        items = list(value)
    elif isinstance(value, str):
        items = []
        for tok in value.replace(",", " ").split():
            low = tok.lower()
            items.append(_PC_TOKENS[low] if low in _PC_TOKENS else _int_token(tok))
    else:
        raise TheoryError("serial rules need meta.row: a list of 12 pitch classes")
    try:
        return validate_row(items)
    except RowError as e:
        raise TheoryError(f"meta.row: {e}") from None


def _int_token(tok: str) -> int:
    try:
        return int(tok)
    except ValueError:
        raise TheoryError(f"meta.row: bad pitch-class token {shorten(repr(tok))}") from None


# A hypothesis: (form label, notes of that form matched so far, first note of the statement).
_Hyp = tuple[str, int, NoteView]


def _check_rows(view: ScoreView) -> list[Violation]:
    row = parse_row(view.meta.get("row"))
    forms = row_forms(row)
    out: list[Violation] = []
    for t in view.tracks:
        out.extend(_track_violations(t.id, t.melodic_line(), forms))
    return out


def _track_violations(
    track: str, notes: list[NoteView], forms: dict[str, tuple[int, ...]]
) -> list[Violation]:
    """Follow the track statement by statement (see module docstring)."""
    out: list[Violation] = []
    hyps: dict[tuple[str, int], _Hyp] = {}
    lost = False  # after a deviation: silently look for the next complete statement
    prev: NoteView | None = None  # previous note if on the grid (for elision)
    last_grid: NoteView | None = None  # previous grid note, across off-grid notes (repeats)
    # a statement could begin at the last off-grid note(s); if they were extra notes, it can
    # still begin at the next grid note
    begin_ok = False
    for n in notes:
        if not n.on_12edo_grid:
            begin_ok = begin_ok or _may_begin(hyps, lost)
            hyps = _unknown_member(hyps, forms, n, lost)
            prev = None  # its pitch class is unknown: no elision through it
            continue
        x = n.midi % 12
        if last_grid is not None and last_grid.midi % 12 == x:
            continue  # repeated pitch class (also a restated pivot between statements)
        completed = any(k == 12 for _, k, _ in hyps.values())
        nxt: dict[tuple[str, int], _Hyp] = {}

        for lab, k, start in hyps.values():
            if k < 12 and forms[lab][k] == x:
                nxt.setdefault((lab, k + 1), (lab, k + 1, start))
        if completed and prev is not None:  # elision: the last note begins the next form
            p = prev.midi % 12
            for lab, f in forms.items():
                if f[0] == p and f[1] == x:
                    nxt.setdefault((lab, 2), (lab, 2, prev))
        if completed or not hyps or lost or begin_ok:  # a new statement may begin here
            for lab, f in forms.items():
                if f[0] == x:
                    nxt.setdefault((lab, 1), (lab, 1, n))
        if lost:
            done = {key: h for key, h in nxt.items() if h[1] == 12}
            if done:
                lost, nxt = False, done
        elif not nxt:
            out.append(_violation(track, n, x, hyps))
            lost = True
            for lab, f in forms.items():
                if f[0] == x:
                    nxt.setdefault((lab, 1), (lab, 1, n))
        hyps, prev, last_grid, begin_ok = nxt, n, n, False
    return out


def _may_begin(hyps: dict[tuple[str, int], _Hyp], lost: bool) -> bool:
    return lost or not hyps or any(k == 12 for _, k, _ in hyps.values())


def _unknown_member(
    hyps: dict[tuple[str, int], _Hyp],
    forms: dict[str, tuple[int, ...]],
    n: NoteView,
    lost: bool,
) -> dict[tuple[str, int], _Hyp]:
    """Hypotheses after an off-grid note: each form skips it, or takes it as its next member
    if that member is one of the two 12-EDO pitch classes the note lies between."""
    fractional = n.midi + n.cents / 100.0
    near = {math.floor(fractional) % 12, math.ceil(fractional) % 12}
    nxt: dict[tuple[str, int], _Hyp] = dict(hyps)  # reading 1: an extra note, skipped
    for lab, k, start in hyps.values():  # reading 2: an inflected row member
        if k < 12 and forms[lab][k] in near:
            nxt.setdefault((lab, k + 1), (lab, k + 1, start))
    if _may_begin(hyps, lost):
        for lab, f in forms.items():  # it may begin the next statement
            if f[0] in near:
                nxt.setdefault((lab, 1), (lab, 1, n))
    return nxt


def _violation(track: str, bad: NoteView, pc: int, hyps: dict[tuple[str, int], _Hyp]) -> Violation:
    best = max(k for _, k, _ in hyps.values())
    best_hyps = [h for h in hyps.values() if h[1] == best]
    labels = sorted({h[0] for h in best_hyps})
    start = best_hyps[0][2]
    following = ", ".join(labels[:4]) + (" ..." if len(labels) > 4 else "")
    return Violation(
        rule=f"{NAME}.row_adherence",
        kind="soft",
        location=bad.location(),
        related=(start.location(),),
        reason=(
            f"track '{track}': row statement starting at {start.start:.3f} s follows "
            f"{following} for {best} note(s), then has pitch class {pc} where no row "
            "form continues that way"
        ),
        fix_candidates=(
            f"replace the note with the next pitch class of {labels[0]}",
            "if the deviation is intended, add the rule id to meta allow",
        ),
    )


RULESET = Ruleset(
    name=NAME,
    description="Twelve-tone row adherence per track (soft); 12-EDO, serial styles only.",
    tunings=frozenset({"edo12"}),
    styles=SERIAL_STYLES,
    uses_12edo=True,
    rules=(
        Rule(
            id=f"{NAME}.row_adherence",
            ruleset=NAME,
            kind="soft",
            description="each track states complete forms of meta.row (P/I/R/RI)",
            check=_check_rows,
            scope=SERIAL_STYLES,
        ),
    ),
)
