"""`common_practice.basic`: a minimal common-practice (tonal, 12-EDO) voice-leading check.

Scope: 12-EDO only; styles tagged common-practice/tonal. Each track is one voice; a track
with simultaneous notes is reduced to its highest sounding note in each vertical slice.

- hard `common_practice.basic.parallel_fifths` / `.parallel_octaves`: two voices that are a
  perfect fifth (or octave/unison, compound intervals included) apart in one slice move in the
  same direction to the same perfect interval in the next slice.
- soft `common_practice.basic.voice_crossing`: tracks are ordered by mean pitch; in a slice,
  the nominally lower of two adjacent voices sounds above the higher one.

Full species counterpoint is out of scope here (issue #13).
"""

from __future__ import annotations

from itertools import combinations

from musicascript.theory.core import Rule, Ruleset, Violation
from musicascript.theory.view import NoteView, ScoreView, midi_name

NAME = "common_practice.basic"
STYLES = frozenset({"common_practice", "tonal", "baroque", "classical", "romantic"})


def _voice_order(view: ScoreView) -> list[str]:
    """Track ids ordered from highest to lowest mean pitch (tracks without notes dropped)."""
    means = [(t.mean_freq_log2(), t.id) for t in view.tracks]
    return [tid for m, tid in sorted((m, tid) for m, tid in means if m is not None)][::-1]


def _parallels(view: ScoreView, pc_interval: int, label: str, rule_id: str) -> list[Violation]:
    order = _voice_order(view)
    out: list[Violation] = []
    slices = view.slices
    for s1, s2 in zip(slices, slices[1:], strict=False):
        for upper, lower in combinations(order, 2):
            if not all(v in s.notes for v in (upper, lower) for s in (s1, s2)):
                continue
            u1, l1, u2, l2 = s1.notes[upper], s1.notes[lower], s2.notes[upper], s2.notes[lower]
            du, dl = u2.midi - u1.midi, l2.midi - l1.midi
            if du == 0 or dl == 0 or (du > 0) != (dl > 0):
                continue  # oblique, static or contrary motion
            if abs(u1.midi - l1.midi) % 12 != pc_interval:
                continue
            if abs(u2.midi - l2.midi) % 12 != pc_interval:
                continue
            out.append(_parallel_violation(rule_id, label, upper, lower, (u1, l1, u2, l2)))
    return out


def _parallel_violation(
    rule_id: str, label: str, upper: str, lower: str, notes: tuple[NoteView, ...]
) -> Violation:
    u1, l1, u2, l2 = notes
    return Violation(
        rule=rule_id,
        kind="hard",
        location=u2.location(),
        related=(l2.location(), u1.location(), l1.location()),
        reason=(
            f"parallel {label} between '{upper}' and '{lower}': "
            f"{midi_name(l1.midi)}/{midi_name(u1.midi)} -> "
            f"{midi_name(l2.midi)}/{midi_name(u2.midi)} "
            f"at {u1.start:g}s -> {u2.start:g}s"
        ),
        fix_candidates=(
            f"move '{upper}' or '{lower}' in contrary or oblique motion",
            f"change the second sonority so the voices form a third or sixth instead of {label}",
            f'if intentional, add the rule id to meta: allow: "{rule_id}"',
        ),
    )


def _check_fifths(view: ScoreView) -> list[Violation]:
    return _parallels(view, 7, "fifths", f"{NAME}.parallel_fifths")


def _check_octaves(view: ScoreView) -> list[Violation]:
    return _parallels(view, 0, "octaves/unisons", f"{NAME}.parallel_octaves")


def _check_crossing(view: ScoreView) -> list[Violation]:
    order = _voice_order(view)
    out: list[Violation] = []
    for s in view.slices:
        for upper, lower in zip(order, order[1:], strict=False):
            u, lo = s.notes.get(upper), s.notes.get(lower)
            if u is None or lo is None or u.midi >= lo.midi:
                continue
            if max(u.start, lo.start) < s.time - 1e-9:
                continue  # crossing already reported at the slice where it began
            out.append(
                Violation(
                    rule=f"{NAME}.voice_crossing",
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
