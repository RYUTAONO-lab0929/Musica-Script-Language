"""Bounded, seeded beam search for one contrapuntal line against fixed and derived voices.

Used by `musicascript.theory.fugue` (countersubject, free counterpoint, canon). Pure Python;
no solver dependency. Everything here works on a 12-EDO step grid (MIDI numbering) and a
tick grid (`ticks_per_beat` ticks per beat); callers gate the scope (12-EDO, common-practice
styles) before using it.

Model
-----
The *leader* is the line being searched: a fixed rhythm (`durations`, in ticks, contiguous
from `t0`) whose pitches are chosen one note at a time. A `World` is one texture the leader
must fit into: fixed voices (per-tick pitch arrays) plus *derived* voices whose pitch is a
function of the leader (`transform`, optionally delayed by `lag` ticks and augmented by an
integer factor `aug`). Several worlds are checked at once; e.g. a countersubject is searched
against the answer (world 1) and, transposed, against the subject (world 2) at the same time,
and a canon's follower is a derived voice of its leader.

Hard constraints (a candidate violating one is discarded):

- parallels: two voices (at least one of them leader/derived) moving in the same direction
  from one perfect interval to the same one (unison/octave or fifth, mod 12; plus the fourth
  against an `invertible_with` partner, because a fourth inverts to a fifth). The comparison
  is between consecutive common sonorities, exactly as the theory engine's
  `common_practice.*.parallel_*` hard rules compare them (also across rests).
- vertical consonance at every onset where such a pair sounds: on a beat (tick multiple of
  `ticks_per_beat`), the pitch-class interval must be a unison/octave, third, sixth or fifth;
  a fourth only if neither note is the lowest sounding note. Off the beat a dissonance is
  allowed only as a passing tone: the note starting there is approached by step and left by
  step in the same direction (for a note of a fixed voice, e.g. the subject, a neighbour
  note, left by step in the other direction, is accepted too). Against an `invertible_with`
  partner, fifths and fourths are treated as dissonances everywhere (invertible counterpoint
  at the octave).
- voice order: with `ranks`, a voice never sounds below a lower-ranked voice (rank 0 = top;
  with `crossing_cost` set, a crossing is allowed at that cost instead: crossing is a soft
  rule of the theory engine);
  against an `invertible_with` partner the distance is at most an octave (so the line can be
  moved by an octave to the other side of the partner).
- melodic: steps, thirds, fourths, fifths, minor sixths and octaves only (no tritone,
  sevenths, compound leaps); in minor keys no augmented second (6th and raised 7th degree).

Soft preferences (beam cost): stepwise motion, recovering leaps, few repeated notes,
imperfect over perfect consonances on beats, adjacent upper voices within an octave, range
of derived voices, no perfect intervals by contrary motion. A seeded jitter breaks ties.

The search is a beam search bounded by `SearchLimits` (beam width, node cap, wall clock);
a `SearchBudget` shares one node cap and one deadline between several searches. Rests are
candidates only if the domain offers `None`, and at most `max_rests` per line.
With the same inputs and seed it is deterministic, unless a limit is hit, in which case it
raises `SearchLimitError` instead of returning a partial result.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from musicascript.theory.core import TheoryError

_PERFECT = frozenset({0, 7})
_CONSONANT = frozenset({0, 3, 4, 7, 8, 9})
_MELODIC_OK = frozenset({0, 1, 2, 3, 4, 5, 7, 8, 12})
MAX_NODES_CAP = 5_000_000
MAX_SECONDS_CAP = 300.0


class SearchLimitError(TheoryError):
    """The node cap or the wall-clock limit was reached before a solution was found."""


class SearchFailed(TheoryError):
    """No candidate satisfies the hard constraints (the beam became empty)."""


@dataclass(frozen=True)
class SearchLimits:
    beam_width: int = 24
    max_nodes: int = 200_000
    max_seconds: float = 20.0

    def __post_init__(self) -> None:
        for name in ("beam_width", "max_nodes"):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int):
                raise TheoryError(f"{name} must be an integer, got {v!r}")
        if isinstance(self.max_seconds, bool) or not isinstance(self.max_seconds, int | float):
            raise TheoryError(f"max_seconds must be a number, got {self.max_seconds!r}")
        if not 1 <= self.beam_width <= 4096:
            raise TheoryError("beam_width must be in [1, 4096]")
        if not 1 <= self.max_nodes <= MAX_NODES_CAP:
            raise TheoryError(f"max_nodes must be in [1, {MAX_NODES_CAP}]")
        if not 0 < self.max_seconds <= MAX_SECONDS_CAP:  # also rejects NaN
            raise TheoryError(f"max_seconds must be in (0, {MAX_SECONDS_CAP}]")


class SearchBudget:
    """One node budget and one wall-clock deadline shared by every search of one call.

    `exposition` and `canon` create one budget from their `SearchLimits`, so `max_nodes` and
    `max_seconds` bound the whole call (all sub-searches and retries), not each search.
    The clock is checked every `CHECK_EVERY` nodes."""

    CHECK_EVERY = 64

    def __init__(self, limits: SearchLimits) -> None:
        self.limits = limits
        self.deadline = time.monotonic() + limits.max_seconds
        self.nodes = 0

    def spend(self, where: str) -> None:
        self.nodes += 1
        if self.nodes > self.limits.max_nodes:
            raise SearchLimitError(f"node cap {self.limits.max_nodes} reached ({where})")
        if self.nodes % self.CHECK_EVERY == 0:
            self.check_time(where)

    def check_time(self, where: str) -> None:
        if time.monotonic() > self.deadline:
            raise SearchLimitError(f"time limit {self.limits.max_seconds:g}s reached ({where})")


@dataclass(frozen=True)
class FixedVoice:
    """A voice that does not change: `pitch[t]` (None = rest) and `onset[t]` per tick."""

    pitch: tuple[int | None, ...]
    onset: tuple[bool, ...]

    def passing(self, t: int) -> bool:
        """The note starting at tick `t` is approached and left by step (a passing or
        neighbour note of the fixed line)."""
        p = self.pitch[t]
        if p is None or t == 0 or self.pitch[t - 1] is None:
            return False
        prev = self.pitch[t - 1]
        e = t + 1
        while e < len(self.pitch) and not self.onset[e] and self.pitch[e] == p:
            e += 1
        if e >= len(self.pitch) or self.pitch[e] is None:
            return False
        nxt = self.pitch[e]
        assert prev is not None and nxt is not None
        a, b = p - prev, nxt - p
        return 1 <= abs(a) <= 2 and 1 <= abs(b) <= 2


@dataclass(frozen=True)
class Derived:
    """A voice computed from the leader: tick t plays `transform(leader at source tick)` with
    source tick = t0 + (t - t0 - lag) // aug."""

    name: str
    transform: Callable[[int], int] = lambda p: p
    lag: int = 0
    aug: int = 1

    def __post_init__(self) -> None:
        if self.lag < 0 or self.aug < 1:
            raise TheoryError("derived voice needs lag >= 0 and an integer aug >= 1")


@dataclass(frozen=True)
class World:
    fixed: dict[str, FixedVoice]
    derived: tuple[Derived, ...]
    end: int  # last tick (exclusive) checked in this world
    ranks: dict[str, int] | None = None  # rank 0 = highest voice; None = no order check
    ranges: dict[str, tuple[int, int]] = field(default_factory=dict)  # soft, derived voices
    invertible_with: frozenset[str] = frozenset()
    history: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)
    prev_pitch: dict[str, int] = field(default_factory=dict)  # derived voice before t0
    crossing_cost: float | None = None  # None: voice order is hard; else cost per crossing


@dataclass(frozen=True)
class LineProblem:
    t0: int
    durations: tuple[int, ...]  # ticks
    ticks_per_beat: int
    # (note index, start tick) -> candidate pitches; None in the domain is a rest
    domain: Callable[[int, int], Sequence[int | None]]
    worlds: tuple[World, ...]
    prev_pitch: int | None = None  # leader's previous pitch (melodic check of note 0)
    forbidden_steps: frozenset[frozenset[int]] = frozenset()  # pitch-class pairs (aug 2nd)
    seed: int = 0
    rest_cost: float = 4.0
    max_rests: int = 0  # rests allowed among the line's notes (when the domain offers None)


@dataclass(frozen=True)
class SearchStats:
    nodes: int
    notes: int
    beam_width: int
    cost: float

    def to_dict(self) -> dict[str, float | int]:
        return {
            "nodes": self.nodes,
            "notes": self.notes,
            "beam_width": self.beam_width,
            "cost": round(self.cost, 4),
        }


@dataclass(frozen=True)
class _State:
    notes: tuple[int | None, ...]
    cost: float
    checked: int  # next tick to check
    joints: tuple[dict[tuple[str, str], tuple[int, int]], ...]
    pending: tuple[tuple[int, int, int, int], ...]  # (world, derived idx, from pitch, dir)


class _Line:
    """Tick <-> note index of the leader template."""

    def __init__(self, t0: int, durations: tuple[int, ...]) -> None:
        if not durations or any(d <= 0 for d in durations):
            raise TheoryError("line durations must be positive tick counts")
        self.t0 = t0
        self.starts: list[int] = []
        self.note_at: list[int] = []
        t = t0
        for i, d in enumerate(durations):
            self.starts.append(t)
            self.note_at.extend([i] * d)
            t += d
        self.t1 = t

    def horizon(self, n: int) -> int:
        return self.starts[n] if n < len(self.starts) else self.t1


def search_line(
    problem: LineProblem,
    limits: SearchLimits | SearchBudget,
    *,
    beam_width: int | None = None,
) -> tuple[list[int | None], SearchStats]:
    """Best pitch sequence for the leader, or raise `SearchFailed` / `SearchLimitError`.

    `limits`: a `SearchBudget` shared with other searches, or `SearchLimits` for a budget of
    this search alone. `beam_width` overrides the limits' beam width."""
    budget = limits if isinstance(limits, SearchBudget) else SearchBudget(limits)
    width = beam_width if beam_width is not None else budget.limits.beam_width
    line = _Line(problem.t0, problem.durations)
    rng = random.Random(problem.seed)
    beam = [_State((), 0.0, problem.t0, tuple(dict(w.history) for w in problem.worlds), ())]
    nodes = 0
    rejects: dict[str, int] = {}
    budget.check_time("before the search")
    for i, start in enumerate(line.starts):
        cands: list[tuple[float, tuple[int, ...], _State]] = []
        for st in beam:
            for p in problem.domain(i, start):
                nodes += 1
                budget.spend(f"at note {i + 1}/{len(line.starts)}")
                new = _extend(problem, line, st, p, rejects)
                if new is None:
                    continue
                jitter = rng.random()
                order = tuple(-1 if x is None else x for x in new.notes)
                cands.append((new.cost + jitter, order, new))
        if not cands:
            worst = ", ".join(f"{k}: {v}" for k, v in sorted(rejects.items(), key=lambda x: -x[1]))
            raise SearchFailed(
                f"no pitch satisfies the hard constraints at note {i + 1}/{len(line.starts)} "
                f"(tick {start}); rejected candidates by reason: {worst or 'empty domain'}"
            )
        cands.sort(key=lambda c: (c[0], c[1]))
        beam = [c[2] for c in cands[:width]]
    best = beam[0]
    return list(best.notes), SearchStats(nodes, len(best.notes), width, best.cost)


# ------------------------------------------------------------------------ extension
def _melodic_cost(
    problem: LineProblem, notes: tuple[int | None, ...], p: int | None
) -> float | None:
    if p is None:
        return problem.rest_cost
    if notes and notes[-1] is None:
        return 0.0  # a new start after a rest
    sung = [x for x in notes if x is not None]
    prev = sung[-1] if sung else problem.prev_pitch
    if prev is None:
        return 0.0
    iv = abs(p - prev)
    if iv not in _MELODIC_OK:
        return None
    if frozenset({prev % 12, p % 12}) in problem.forbidden_steps:
        return None
    cost = {0: 3.0, 1: 0.0, 2: 0.0, 3: 1.0, 4: 1.0, 5: 2.0, 7: 3.0, 8: 4.0, 12: 4.0}[iv]
    before = notes[-2] if len(notes) >= 2 else (problem.prev_pitch if notes else None)
    if before is not None:
        last = prev - before
        if abs(last) >= 5 and not (abs(p - prev) <= 2 and (p - prev) * last < 0):
            cost += 3.0  # a leap of a fourth or more is not recovered by a contrary step
        if abs(last) >= 3 and iv >= 3 and (p - prev) * last > 0:
            cost += 2.0  # two leaps in the same direction
    return cost


def _extend(
    problem: LineProblem, line: _Line, st: _State, p: int | None, rejects: dict[str, int]
) -> _State | None:
    def reject(reason: str) -> None:
        rejects[reason] = rejects.get(reason, 0) + 1

    if p is None and sum(1 for x in st.notes if x is None) >= problem.max_rests:
        reject("too many rests")
        return None
    mcost = _melodic_cost(problem, st.notes, p)
    if mcost is None:
        reject("melodic")
        return None
    notes = (*st.notes, p)
    # pending passing-tone departures from the previous note
    for wi, di, frm, direction in st.pending:
        d = problem.worlds[wi].derived[di]
        if p is None:
            reject("passing tone not left by step")
            return None
        mv = d.transform(p) - frm
        if not (1 <= abs(mv) <= 2 and (mv > 0) == (direction > 0)):
            reject("passing tone not left by step")
            return None
    complete = len(notes) == len(line.starts)
    joints = tuple(dict(j) for j in st.joints)
    pending: list[tuple[int, int, int, int]] = []
    cost = st.cost + mcost
    for wi, w in enumerate(problem.worlds):
        # every derived voice (lag >= 0, aug >= 1) is known up to the leader's horizon
        frontier = w.end if complete else min(line.horizon(len(notes)), w.end)
        res = _check_world(problem, line, wi, w, notes, st.checked, frontier, joints[wi])
        if isinstance(res, str):
            reject(res)
            return None
        c, pend = res
        cost += c
        pending.extend(pend)
    checked = line.horizon(len(notes)) if not complete else max(w.end for w in problem.worlds)
    if complete and pending:
        reject("passing tone at the end")
        return None
    return _State(notes, cost, checked, joints, tuple(pending))


def _derived_at(
    line: _Line, d: Derived, notes: tuple[int | None, ...], t: int
) -> tuple[int, bool, int] | None:
    """(pitch, onset, source note index) of derived voice `d` at tick t, or None (silent)."""
    rel = t - line.t0 - d.lag
    if rel < 0:
        return None
    src = line.t0 + rel // d.aug
    if src >= line.t1:
        return None
    j = line.note_at[src - line.t0]
    if j >= len(notes):
        return None
    p = notes[j]
    if p is None:
        return None
    onset = rel % d.aug == 0 and line.starts[j] == src
    return d.transform(p), onset, j


@dataclass
class _Sound:
    name: str
    pitch: int
    onset: bool
    active: bool  # leader-derived (searched) voice
    di: int = -1  # derived index
    src: int = -1  # leader note index
    fixed: FixedVoice | None = None


def _check_world(
    problem: LineProblem,
    line: _Line,
    wi: int,
    w: World,
    notes: tuple[int | None, ...],
    t_from: int,
    t_to: int,
    joints: dict[tuple[str, str], tuple[int, int]],
) -> tuple[float, list[tuple[int, int, int, int]]] | str:
    cost = 0.0
    pending: list[tuple[int, int, int, int]] = []
    tpb = problem.ticks_per_beat
    for t in range(t_from, t_to):
        sounds: list[_Sound] = []
        any_onset = False
        for name, fv in w.fixed.items():
            if t < len(fv.pitch):
                fp = fv.pitch[t]
                if fp is not None:
                    sounds.append(_Sound(name, fp, fv.onset[t], False, fixed=fv))
                    any_onset |= fv.onset[t]
        for di, d in enumerate(w.derived):
            got = _derived_at(line, d, notes, t)
            if got is None:
                continue
            dp, on, j = got
            sounds.append(_Sound(d.name, dp, on, True, di, j))
            any_onset |= on
            if on and d.name in (w.ranges or {}):
                lo, hi = w.ranges[d.name]
                cost += 3.0 * (max(0, lo - dp) + max(0, dp - hi))
        if not any_onset or not any(s.active for s in sounds):
            continue
        lowest = min(s.pitch for s in sounds)
        strong = t % tpb == 0
        for a_i in range(len(sounds)):
            for b_i in range(a_i + 1, len(sounds)):
                a, b = sounds[a_i], sounds[b_i]
                if not (a.active or b.active):
                    continue
                inv = (a.active and b.name in w.invertible_with) or (
                    b.active and a.name in w.invertible_with
                )
                res = _pair(problem, line, w, wi, notes, t, strong, lowest, a, b, inv, joints)
                if isinstance(res, str):
                    return res
                c, pend = res
                cost += c
                pending.extend(pend)
        if w.ranks is not None:
            cost += _spacing_cost(w.ranks, sounds)
    return cost, pending


def _pair(
    problem: LineProblem,
    line: _Line,
    w: World,
    wi: int,
    notes: tuple[int | None, ...],
    t: int,
    strong: bool,
    lowest: int,
    a: _Sound,
    b: _Sound,
    inv: bool,
    joints: dict[tuple[str, str], tuple[int, int]],
) -> tuple[float, list[tuple[int, int, int, int]]] | str:
    cost = 0.0
    pending: list[tuple[int, int, int, int]] = []
    if a.name > b.name:
        a, b = b, a
    pa, pb = a.pitch, b.pitch
    if w.ranks is not None and a.name in w.ranks and b.name in w.ranks:
        ra, rb = w.ranks[a.name], w.ranks[b.name]
        if ra != rb and ((ra < rb and pa < pb) or (rb < ra and pb < pa)):
            if w.crossing_cost is None:
                return "voice order"
            cost += w.crossing_cost
    if inv and abs(pa - pb) > 12:
        return "invertible distance > octave"
    iv = abs(pa - pb) % 12
    if a.onset or b.onset:
        consonant = iv in _CONSONANT or (iv == 5 and min(pa, pb) != lowest)
        if inv and iv in (5, 7):
            consonant = False
        if not consonant:
            if strong:
                return "dissonance on the beat"
            ok = False
            for s in (a, b):
                if not s.onset:
                    continue
                if s.active:
                    r = _active_passing(line, w, wi, notes, s)
                    if r is not None:
                        ok = True
                        pending.extend(r)
                        break
                elif s.fixed is not None and s.fixed.passing(t):
                    ok = True
                    break
            if not ok:
                return "unprepared dissonance"
            cost += 0.5
        elif strong and iv in _PERFECT:
            cost += 0.75 if iv == 7 else 1.5
    key = (a.name, b.name)
    prev = joints.get(key)
    joints[key] = (pa, pb)
    if prev is not None:
        a1, b1 = prev
        da, db = pa - a1, pb - b1
        if da != 0 and db != 0:
            iv1 = abs(a1 - b1) % 12
            perfect = {0, 7} | ({5} if inv else set())
            if iv1 == iv and iv in perfect:
                if (da > 0) == (db > 0):
                    return "parallel perfect interval"
                cost += 4.0  # same perfect interval by contrary motion (soft rule)
    return cost, pending


def _active_passing(
    line: _Line, w: World, wi: int, notes: tuple[int | None, ...], s: _Sound
) -> list[tuple[int, int, int, int]] | None:
    """None if the active note is not a passing tone, else the pending departure checks."""
    d = w.derived[s.di]
    j = s.src
    if j > 0:
        before = notes[j - 1]
        if before is None:
            return None
        prev = d.transform(before)
    elif d.name in w.prev_pitch:
        prev = w.prev_pitch[d.name]
    else:
        return None
    arrive = s.pitch - prev
    if not 1 <= abs(arrive) <= 2:
        return None
    direction = 1 if arrive > 0 else -1
    if j + 1 < len(notes):
        after = notes[j + 1]
        if after is None:
            return None
        leave = d.transform(after) - s.pitch
        if 1 <= abs(leave) <= 2 and (leave > 0) == (direction > 0):
            return []
        return None
    if j + 1 >= len(line.starts):
        return None  # last note of the line cannot be a passing tone
    return [(wi, s.di, s.pitch, direction)]


def _spacing_cost(ranks: dict[str, int], sounds: list[_Sound]) -> float:
    ordered = sorted((s for s in sounds if s.name in ranks), key=lambda s: ranks[s.name])
    cost = 0.0
    for upper, lower in zip(ordered, ordered[1:-1], strict=False):
        if upper.pitch - lower.pitch > 12 and (upper.active or lower.active):
            cost += 1.5
    return cost
