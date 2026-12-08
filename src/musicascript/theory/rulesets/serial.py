"""`serial.twelve_tone`: row adherence for twelve-tone pieces (12-EDO, serial styles only).

Scope: tuning `edo12`; styles `SERIAL_STYLES` (serial, twelve_tone, dodecaphonic, ...). The
rule also carries these tags in `Rule.scope`, so it never fires on a piece declared
common-practice (the engine refuses the ruleset first), and common-practice rulesets refuse
pieces declared serial.

The row comes from `meta.row` (a list of 12 pitch classes, e.g. `row: [0, 11, 7, 8, ...]`,
or a string `"0 e 7 8 3 1 2 t 6 5 4 9"` with t/e or a/b for 10/11). Without it the ruleset
raises `TheoryError`.

- soft `serial.twelve_tone.row_adherence`: each track's melodic line (highest note per
  onset), with immediate pitch-class repetitions collapsed, must be a succession of complete
  row forms (any P/I/R/RI); a final incomplete statement must be the beginning of a form.
  Each deviating 12-note segment is reported once, at the first note that leaves every form
  matching the segment so far, with the forms it was following.

Simplifications (documented, not hidden): one track = one row stream (rows distributed
between voices, chords, and hexachordal combinatoriality are not modelled); soft because
serial practice routinely admits freedoms (repeated segments, omitted notes). Off-grid
notes (> 10 cents from 12-EDO) are skipped, never rounded, and listed by the engine under
`not_analysed`.
"""

from __future__ import annotations

from musicascript.theory.core import Rule, Ruleset, TheoryError, Violation
from musicascript.theory.posttonal import SERIAL_STYLES
from musicascript.theory.serial import RowError, matching_prefix, row_forms, validate_row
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
        raise TheoryError(f"meta.row: bad pitch-class token {tok!r}") from None


def _check_rows(view: ScoreView) -> list[Violation]:
    row = parse_row(view.meta.get("row"))
    forms = row_forms(row)
    out: list[Violation] = []
    for t in view.tracks:
        stream: list[NoteView] = []
        for n in t.melodic_line():
            if not n.on_12edo_grid:
                continue
            if stream and stream[-1].midi % 12 == n.midi % 12:
                continue  # immediate repetition of a pitch class
            stream.append(n)
        for start in range(0, len(stream), 12):
            seg = stream[start : start + 12]
            pcs = [n.midi % 12 for n in seg]
            k, labels = matching_prefix(pcs, forms)
            if k == len(pcs):
                continue
            bad = seg[k]
            following = ", ".join(labels[:4]) + (" ..." if len(labels) > 4 else "")
            out.append(
                Violation(
                    rule=f"{NAME}.row_adherence",
                    kind="soft",
                    location=bad.location(),
                    related=(seg[0].location(),),
                    reason=(
                        f"track '{t.id}': row statement starting at {seg[0].start:.3f} s "
                        f"follows {following} for {k} note(s), then has pitch class "
                        f"{pcs[k]} where no row form continues that way"
                    ),
                    fix_candidates=(
                        f"replace the note with the next pitch class of {labels[0]}"
                        if k > 0
                        else "start the statement on the first pitch class of a row form",
                        "if the deviation is intended, add the rule id to meta allow",
                    ),
                )
            )
    return out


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
