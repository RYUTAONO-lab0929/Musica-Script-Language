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
    then the checker resynchronises at the next complete statement (starting on any note),
    so one omitted or wrong note gives one violation, not a cascade. The notes between the
    deviation and that statement are not checked (a second deviation there is not reported
    separately), so the violation's reason says how many there were ("N later note(s)
    unchecked until the next complete statement at T s", with the statement's first note
    in `related` unless it is the deviating note itself), or that the track never
    resynchronised ("not resynchronised before the end of the track: N later note(s)
    unchecked"). N counts row notes only: repeated pitch classes and off-grid notes, which
    are never checked against the row, are not counted. A final incomplete statement does
    not resynchronise (after a deviation it cannot be told apart from more non-row notes),
    so its notes are counted as unchecked.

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
from dataclasses import dataclass

from musicascript.echo import shorten
from musicascript.theory.core import Location, Rule, Ruleset, TheoryError, Violation
from musicascript.theory.posttonal import SERIAL_STYLES
from musicascript.theory.serial import RowError, row_forms, validate_row
from musicascript.theory.view import NoteView, ScoreView

NAME = "serial.twelve_tone"
_PC_TOKENS = {"t": 10, "a": 10, "e": 11, "b": 11}


def parse_row(value: object) -> tuple[int, ...]:
    """Row from `meta.row` (list of numbers or whitespace/comma separated string). The string
    items of a list (`["0", "t", "e"]`, IR 0.6.0) are read like the tokens of a string row
    (#130), so a bad one is reported with the `meta.row:` prefix."""
    items: list[object]
    if isinstance(value, list):
        items = [_pc_token(x) if isinstance(x, str) else x for x in value]
    elif isinstance(value, str):
        items = [_pc_token(tok) for tok in value.replace(",", " ").split()]
    else:
        raise TheoryError("serial rules need meta.row: a list of 12 pitch classes")
    try:
        return validate_row(items)
    except RowError as e:
        raise TheoryError(f"meta.row: {e}") from None


def _pc_token(tok: str) -> int:
    """One pitch-class token: an integer, or t/a (10) and e/b (11), case-insensitive;
    surrounding whitespace is ignored, but a bad token is echoed as written."""
    low = tok.strip().lower()
    if low in _PC_TOKENS:
        return _PC_TOKENS[low]
    try:
        return int(low)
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
    pos = {n.index: i for i, n in enumerate(notes)}  # position in the melodic line
    # positions of the notes the row is checked against: grid notes that are not repeats
    # (off-grid notes and repeated pitch classes are skipped anyway, so never "unchecked")
    row_notes: list[int] = []
    hyps: dict[tuple[str, int], _Hyp] = {}
    # after a deviation: the deviation, waiting for the next complete statement (resync)
    pending: _Deviation | None = None
    prev: NoteView | None = None  # previous note if on the grid (for elision)
    last_grid: NoteView | None = None  # previous grid note, across off-grid notes (repeats)
    # a statement could begin at the last off-grid note(s); if they were extra notes, it can
    # still begin at the next grid note
    begin_ok = False
    for n in notes:
        lost = pending is not None
        if not n.on_12edo_grid:
            begin_ok = begin_ok or _may_begin(hyps, lost)
            hyps = _unknown_member(hyps, forms, n, lost)
            prev = None  # its pitch class is unknown: no elision through it
            continue
        x = n.midi % 12
        if last_grid is not None and last_grid.midi % 12 == x:
            continue  # repeated pitch class (also a restated pivot between statements)
        row_notes.append(pos[n.index])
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
        if pending is not None:
            done = {key: h for key, h in nxt.items() if h[1] == 12}
            if done:
                resync = min((h[2] for h in done.values()), key=lambda s: pos[s.index])
                skipped = _count_between(row_notes, pos[pending.note.index], pos[resync.index])
                out.append(_violation(track, pending, skipped, resync))
                pending, nxt = None, done
        elif not nxt:
            pending = _Deviation(n, x, hyps)
            for lab, f in forms.items():
                if f[0] == x:
                    nxt.setdefault((lab, 1), (lab, 1, n))
        hyps, prev, last_grid, begin_ok = nxt, n, n, False
    if pending is not None:  # never resynchronised: everything after the deviation unchecked
        skipped = _count_between(row_notes, pos[pending.note.index], len(notes))
        out.append(_violation(track, pending, skipped, None))
    return out


def _count_between(positions: list[int], after: int, before: int) -> int:
    return sum(1 for q in positions if after < q < before)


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


@dataclass(frozen=True)
class _Deviation:
    note: NoteView  # the note that leaves every candidate form
    pc: int
    hyps: dict[tuple[str, int], _Hyp]  # the candidate forms just before it


def _violation(
    track: str,
    dev: _Deviation,
    unchecked: int,
    resync: NoteView | None,
) -> Violation:
    """One violation per deviation. `resync` is the first note of the complete statement
    the checker resynchronised at (None: not before the end of the track); `unchecked`
    counts the row notes in between (grid notes that are not repeated pitch classes), which
    were not checked, and the reason says how many there were."""
    best = max(k for _, k, _ in dev.hyps.values())
    best_hyps = [h for h in dev.hyps.values() if h[1] == best]
    labels = sorted({h[0] for h in best_hyps})
    start = best_hyps[0][2]
    following = ", ".join(labels[:4]) + (" ..." if len(labels) > 4 else "")
    related: tuple[Location, ...] = (start.location(),)
    if resync is None:
        tail = (
            f"; not resynchronised before the end of the track: {unchecked} later note(s) unchecked"
            if unchecked
            else ""
        )
    else:
        tail = (
            f"; {unchecked} later note(s) unchecked until the next complete statement at "
            f"{resync.start:.3f} s"
            if unchecked
            else ""
        )
        if resync.index != dev.note.index:  # not the deviating note itself (= location)
            related += (resync.location(),)
    return Violation(
        rule=f"{NAME}.row_adherence",
        kind="soft",
        location=dev.note.location(),
        related=related,
        reason=(
            f"track '{track}': row statement starting at {start.start:.3f} s follows "
            f"{following} for {best} note(s), then has pitch class {dev.pc} where no row "
            f"form continues that way{tail}"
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
