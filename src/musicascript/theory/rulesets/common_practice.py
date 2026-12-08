"""`common_practice.basic`: a minimal common-practice (tonal, 12-EDO) voice-leading check.

Scope: 12-EDO only; styles tagged common-practice/tonal. Each track is one voice; a track
with simultaneous notes is reduced to its highest sounding note in each vertical slice. Only
notes within 10 cents of the 12-EDO grid are analysed (`ScoreView.grid_slices`); others are
listed by the engine as "not analysed".

Voice order is decided per pair of voices from the slices where *both* sound: the voice that
is higher on average there is the upper one (ties: declared track order). This avoids
false crossings from passages where one voice rests.

- hard `common_practice.basic.parallel_fifths` / `.parallel_octaves`: two voices a perfect
  fifth (or octave/unison, compound intervals included) apart move in the same direction to
  the same perfect interval at their next common sonority. The comparison is with the last
  slice where both voices sounded, so parallels *across a rest* in one or both voices are
  flagged too. A voice sounding an off-grid (microtonal) note breaks that chain: no motion
  is compared across a note the 12-EDO rules cannot analyse.
- soft `common_practice.basic.voice_crossing`: in a slice, a voice sounds below a voice it is
  normally above. Checked between voices adjacent among those *currently sounding*, so a
  resting middle voice does not hide a crossing of the outer voices.

Full species counterpoint is out of scope here (issue #13).
"""

from __future__ import annotations

from functools import cmp_to_key
from itertools import combinations

from musicascript.theory.core import Rule, Ruleset, Violation
from musicascript.theory.harmony import COMMON_PRACTICE_STYLES
from musicascript.theory.view import NoteView, ScoreView, Slice, midi_name

NAME = "common_practice.basic"
STYLES = COMMON_PRACTICE_STYLES


class VoiceOrder:
    """Pairwise upper/lower relation from co-sounding slices."""

    def __init__(self, view: ScoreView, slices: list[Slice]) -> None:
        self._rank = {t.id: i for i, t in enumerate(view.tracks)}  # declared order
        self._diff: dict[tuple[str, str], int] = {}
        for s in slices:
            for a, b in combinations(sorted(s.notes, key=self._rank.__getitem__), 2):
                key = (a, b)
                self._diff[key] = self._diff.get(key, 0) + s.notes[a].midi - s.notes[b].midi

    def above(self, a: str, b: str) -> bool:
        """True if voice `a` is normally above voice `b`."""
        if a == b:
            return False
        if self._rank[a] < self._rank[b]:
            d = self._diff.get((a, b), 0)
            return d >= 0
        return not self.above(b, a)

    def sort(self, voices: list[str]) -> list[str]:
        """Highest first (pairwise relation; declared order resolves inconsistencies)."""
        ordered = sorted(voices, key=self._rank.__getitem__)
        return sorted(ordered, key=cmp_to_key(self._cmp))

    def _cmp(self, a: str, b: str) -> int:
        if a == b:
            return 0
        return -1 if self.above(a, b) else 1


def split_off_grid(
    s: Slice, last: dict[tuple[str, str], tuple[NoteView, NoteView]]
) -> dict[str, NoteView]:
    """On-grid notes of an all-notes slice. A voice sounding an off-grid note breaks the
    "last common sonority" chain of every pair it belongs to, so motion is never compared
    across a note that 12-EDO rules cannot analyse."""
    off = {t for t, n in s.notes.items() if not n.on_12edo_grid}
    if off:
        for pair in [p for p in last if p[0] in off or p[1] in off]:
            del last[pair]
    return {t: n for t, n in s.notes.items() if t not in off}


def parallels(
    view: ScoreView,
    pc_interval: int,
    label: str,
    rule_id: str,
    *,
    contrary: bool = False,
) -> list[Violation]:
    """Two voices form the same perfect interval (mod octave) at consecutive common sonorities.

    `contrary=False`: both voices move in the same direction (hard "parallels").
    `contrary=True`: both voices move in opposite directions ("by contrary motion", soft).
    """
    order = VoiceOrder(view, view.grid_slices)
    out: list[Violation] = []
    last: dict[tuple[str, str], tuple[NoteView, NoteView]] = {}
    for s in view.slices:
        notes = split_off_grid(s, last)
        for a, b in combinations(sorted(notes), 2):
            upper, lower = (a, b) if order.above(a, b) else (b, a)
            u2, l2 = notes[upper], notes[lower]
            prev = last.get((upper, lower))
            last[(upper, lower)] = (u2, l2)
            if prev is None:
                continue
            u1, l1 = prev
            du, dl = u2.midi - u1.midi, l2.midi - l1.midi
            if du == 0 or dl == 0:
                continue  # oblique or static motion
            if ((du > 0) == (dl > 0)) == contrary:
                continue  # wrong kind of motion for this check
            if abs(u1.midi - l1.midi) % 12 != pc_interval:
                continue
            if abs(u2.midi - l2.midi) % 12 != pc_interval:
                continue
            out.append(
                _parallel_violation(rule_id, label, upper, lower, (u1, l1, u2, l2), contrary)
            )
    return out


def _parallel_violation(
    rule_id: str,
    label: str,
    upper: str,
    lower: str,
    notes: tuple[NoteView, ...],
    contrary: bool = False,
) -> Violation:
    u1, l1, u2, l2 = notes
    motion = " by contrary motion" if contrary else ""
    fixes = (
        (
            f"keep one of '{upper}' / '{lower}' on a common tone (oblique motion)",
            f"change the second sonority so the voices form a third or sixth instead of {label}",
        )
        if contrary
        else (
            f"move '{upper}' or '{lower}' in contrary or oblique motion",
            f"change the second sonority so the voices form a third or sixth instead of {label}",
        )
    )
    return Violation(
        rule=rule_id,
        kind="soft" if contrary else "hard",
        location=u2.location(),
        related=(l2.location(), u1.location(), l1.location()),
        reason=(
            f"parallel {label}{motion} between '{upper}' and '{lower}': "
            f"{midi_name(l1.midi)}/{midi_name(u1.midi)} -> "
            f"{midi_name(l2.midi)}/{midi_name(u2.midi)} "
            f"at {u1.start:g}s -> {u2.start:g}s"
        ),
        fix_candidates=(*fixes, f'if intentional, add the rule id to meta: allow: "{rule_id}"'),
    )


def _check_fifths(view: ScoreView) -> list[Violation]:
    return parallels(view, 7, "fifths", f"{NAME}.parallel_fifths")


def _check_octaves(view: ScoreView) -> list[Violation]:
    return parallels(view, 0, "octaves/unisons", f"{NAME}.parallel_octaves")


def _check_crossing(view: ScoreView) -> list[Violation]:
    return crossing(view, f"{NAME}.voice_crossing")


def crossing(view: ScoreView, rule_id: str) -> list[Violation]:
    """Adjacent currently-sounding voices (by `VoiceOrder`) whose pitches are inverted."""
    slices = view.grid_slices
    order = VoiceOrder(view, slices)
    out: list[Violation] = []
    seen: set[tuple[str, int, str, int]] = set()
    for s in slices:
        sounding = order.sort(list(s.notes))
        for upper, lower in zip(sounding, sounding[1:], strict=False):
            u, lo = s.notes[upper], s.notes[lower]
            if u.midi >= lo.midi:
                continue
            key = (upper, u.index, lower, lo.index)
            if key in seen:
                continue  # this pair of notes is already reported
            seen.add(key)
            out.append(
                Violation(
                    rule=rule_id,
                    kind="soft",
                    location=u.location(),
                    related=(lo.location(),),
                    reason=(
                        f"voice crossing at {s.time:g}s: '{upper}' ({midi_name(u.midi)}) is "
                        f"below '{lower}' ({midi_name(lo.midi)})"
                    ),
                    fix_candidates=(
                        f"move '{upper}' up or '{lower}' down so they do not cross",
                        "exchange the two notes between the voices",
                    ),
                )
            )
    return out


RULESET = Ruleset(
    name=NAME,
    description="Parallel perfect fifths/octaves (hard) and voice crossing (soft); 12-EDO tonal.",
    tunings=frozenset({"edo12"}),
    styles=STYLES,
    uses_12edo=True,
    rules=(
        Rule(
            id=f"{NAME}.parallel_fifths",
            ruleset=NAME,
            kind="hard",
            description="no parallel perfect fifths between any two voices",
            check=_check_fifths,
        ),
        Rule(
            id=f"{NAME}.parallel_octaves",
            ruleset=NAME,
            kind="hard",
            description="no parallel octaves or unisons between any two voices",
            check=_check_octaves,
        ),
        Rule(
            id=f"{NAME}.voice_crossing",
            ruleset=NAME,
            kind="soft",
            description="adjacent voices (ordered by mean pitch) should not cross",
            check=_check_crossing,
        ),
    ),
)
