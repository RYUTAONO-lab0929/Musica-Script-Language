"""Anti-copy check (#157): how much of a generated piece's melodic and rhythmic material also
occurs in the reference pieces of its dossier.

Pure and deterministic: Music IR (or note lines) and reference note lines in, a JSON-ready
report out. Nothing here reads files, calls an LLM or looks at a clock. Where reference note
data comes from is `musicascript.references.notes`.

What is compared (docs/REFERENCES.md, "Anti-copy check"):

- **Melodic lines.** Each IR track's `note` events, reduced to a top line (the highest
  frequency at each onset). Pitch is measured in fractional semitones (`12 * log2(f / 440) +
  69`) purely as a measuring scale; intervals are quantised to the nearest half semitone, so
  transposition does not matter and no tuning system is assumed beyond that resolution.
- **Melodic interval n-gram containment.** The share of the distinct interval n-grams of one
  generated line that also occur in the reference (`MELODIC_N` intervals, i.e. 6 notes).
  N-grams made only of repeated notes are ignored.
- **Rhythm (IOI-ratio) n-gram containment.** Ratios of consecutive inter-onset intervals,
  quantised to quarter-octave steps of log2(ratio), compared as `RHYTHM_N`-grams. Ratios are
  tempo-invariant. Purely isochronous n-grams are ignored. Only references with onset data
  (MIDI user files) have a rhythm metric; for the others it is reported as not available.
- **Longest common interval run.** The longest contiguous run of intervals that the
  generated music and the reference share (a contiguous common subsequence; a
  non-contiguous one grows with length for any two melodies over a small interval alphabet,
  so it says little about copying). Runs made only of repeated notes are ignored.
- **Short lines.** A line too short for the containment metric is *not measured* and is
  never reported as passed. For lines of 5 to 12 intervals a shared run covering at least
  `SHORT_RUN_SHARE` of the line is reported as a notice only: scales, arpeggios and other
  common figures match many references, so such a match says little about copying.
- **Truncation.** Lines longer than `MAX_LINE_NOTES`, reference lines beyond
  `MAX_REF_LINES` and reference notes beyond `MAX_REF_NOTES` are cut; the report lists what
  was cut and its status becomes `partial`.

The thresholds are engineering choices for asking the agent to revise, **not legal
guarantees**: passing does not mean a piece is free of infringement, and a flag does not
mean it infringes.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from musicascript.ir.models import MusicIR, NoteEvent

METHOD = "anti-copy-v1"

MELODIC_N = 5  # intervals per melodic n-gram (6 notes)
RHYTHM_N = 6  # IOI ratios per rhythm n-gram (8 onsets)
MIN_NGRAMS = 4  # a line with fewer distinct counted n-grams is too short to measure
MELODIC_FLAG = 0.5  # containment at or above this flags the piece
RUN_FLAG = 10  # longest common interval run (intervals, i.e. 11 notes) that flags
COMBINED_RHYTHM = 0.6  # rhythm containment that, together with ...
COMBINED_MELODIC = 0.3  # ... this melodic containment on the same line, flags
RHYTHM_NOTICE = 0.6  # rhythm containment reported as a notice (never a flag on its own)
SHORT_LINE_MIN = 5  # a line needs at least this many intervals (not all repeats) ...
SHORT_LINE_MAX = 12  # ... and at most this many for the length-relative run rule
SHORT_RUN_SHARE = 0.8  # a shared run covering this share of a short line: notice only

MAX_LINE_NOTES = 5000  # notes per line (generated or reference); longer lines are cut
MAX_REF_LINES = 64  # lines per reference piece
MAX_REF_NOTES = 20_000  # notes per reference piece, all lines together
ONSET_DECIMALS = 4  # onsets closer than 0.1 ms count as one onset
MAX_GEN_LINES = 16  # generated tracks compared; further tracks are reported as not checked
MAX_WORK = 600_000  # sum over compared pieces of (generated + reference notes)

THRESHOLDS: dict[str, Any] = {
    "melodic_ngram_n": MELODIC_N,
    "rhythm_ngram_n": RHYTHM_N,
    "min_distinct_ngrams": MIN_NGRAMS,
    "melodic_ngram_containment_flag": MELODIC_FLAG,
    "longest_common_interval_run_flag": RUN_FLAG,
    "combined_rhythm_containment": COMBINED_RHYTHM,
    "combined_melodic_containment": COMBINED_MELODIC,
    "rhythm_only_notice": RHYTHM_NOTICE,
    "short_line_intervals": [SHORT_LINE_MIN, SHORT_LINE_MAX],
    "short_line_run_share_notice": SHORT_RUN_SHARE,
    "interval_quantum_semitones": 0.5,
    "ioi_ratio_quantum_log2": 0.25,
    "note": "engineering choices for requesting a revision, not legal guarantees",
}


@dataclass(frozen=True)
class NoteLine:
    """One monophonic line: pitches in (fractional) semitones, optional onsets in any unit."""

    pitches: tuple[float, ...]
    onsets: tuple[float, ...] | None = None

    def __post_init__(self) -> None:
        if self.onsets is not None and len(self.onsets) != len(self.pitches):
            raise ValueError("onsets and pitches differ in length")


@dataclass(frozen=True)
class ReferencePiece:
    """Note data of one dossier item. `item_id` is the only identifier ever reported."""

    item_id: str
    lines: tuple[NoteLine, ...]


# ---------------------------------------------------------------------- extraction
def freq_to_semitones(freq: float) -> float:
    return 12.0 * math.log2(freq / 440.0) + 69.0


def lines_from_ir(ir: MusicIR) -> list[tuple[str, NoteLine]]:
    """The top line of each track that has note events, in track order."""
    out: list[tuple[str, NoteLine]] = []
    for t in ir.tracks:
        top: dict[float, float] = {}
        for e in t.events:
            if isinstance(e, NoteEvent):
                k = round(e.start, ONSET_DECIMALS)
                top[k] = max(top.get(k, -math.inf), e.freq)
        if len(top) < 2:
            continue
        onsets = sorted(top)  # cut (and reported) in check_lines
        pitches = tuple(freq_to_semitones(top[o]) for o in onsets)
        out.append((t.id, NoteLine(pitches, tuple(onsets))))
    return out


def intervals(line: NoteLine) -> list[int]:
    """Intervals in half-semitone units (transposition-invariant)."""
    p = line.pitches[:MAX_LINE_NOTES]
    return [max(-96, min(96, round((b - a) * 2))) for a, b in zip(p, p[1:], strict=False)]


def ioi_ratios(line: NoteLine) -> list[int] | None:
    """Quantised log2 ratios of consecutive inter-onset intervals, or None without onsets."""
    if line.onsets is None:
        return None
    on = line.onsets[:MAX_LINE_NOTES]
    iois = [b - a for a, b in zip(on, on[1:], strict=False)]
    out: list[int] = []
    for a, b in zip(iois, iois[1:], strict=False):
        if a <= 0 or b <= 0:
            continue
        out.append(max(-16, min(16, round(math.log2(b / a) * 4))))
    return out


def _ngrams(seq: Sequence[int], n: int) -> set[tuple[int, ...]]:
    """Distinct n-grams, without the degenerate all-zero ones (repeats / isochrony)."""
    out: set[tuple[int, ...]] = set()
    for i in range(len(seq) - n + 1):
        g = tuple(seq[i : i + n])
        if any(g):
            out.add(g)
    return out


def containment(gen: set[tuple[int, ...]], ref: set[tuple[int, ...]]) -> float | None:
    if len(gen) < MIN_NGRAMS:
        return None
    return len(gen & ref) / len(gen)


# --------------------------------------------------------------------- longest run
_MOD = (1 << 61) - 1
_BASE = 1_000_003
_SEP = None  # separates lines inside one concatenated sequence


def _concat(seqs: Iterable[Sequence[int]]) -> list[int | None]:
    out: list[int | None] = []
    for s in seqs:
        if out:
            out.append(_SEP)
        out.extend(s)
    return out


class _Rolling:
    """Polynomial prefix hashes of a sequence with separators (matches are verified)."""

    def __init__(self, seq: list[int | None]) -> None:
        self.seq = seq
        n = len(seq)
        self.h = [0] * (n + 1)
        self.pw = [1] * (n + 1)
        self.sep = [0] * (n + 1)  # prefix count of separators
        self.nz = [0] * (n + 1)  # prefix count of non-zero intervals
        for i, v in enumerate(seq):
            x = 0 if v is None else (v + 200)
            self.h[i + 1] = (self.h[i] * _BASE + x) % _MOD
            self.pw[i + 1] = (self.pw[i] * _BASE) % _MOD
            self.sep[i + 1] = self.sep[i] + (v is None)
            self.nz[i + 1] = self.nz[i] + (v is not None and v != 0)

    def windows(self, length: int) -> dict[int, int]:
        """hash -> first start of each valid window (no separator, not all zero)."""
        out: dict[int, int] = {}
        for i in range(len(self.seq) - length + 1):
            j = i + length
            if self.sep[j] - self.sep[i] or not self.nz[j] - self.nz[i]:
                continue
            hv = (self.h[j] - self.h[i] * self.pw[length]) % _MOD
            out.setdefault(hv, i)
        return out

    def has_common(self, other: _Rolling, length: int) -> bool:
        mine = self.windows(length)
        if not mine:
            return False
        for hv, i in other.windows(length).items():
            k = mine.get(hv)
            if k is not None and self.seq[k : k + length] == other.seq[i : i + length]:
                return True
        return False


def longest_common_run(a: Sequence[Sequence[int]], b: Sequence[Sequence[int]]) -> int:
    """Length of the longest contiguous interval run shared by any line of `a` and any line
    of `b` (runs of only zeros do not count). Binary search over the length; monotone
    because every valid run contains a valid run one shorter."""
    ra, rb = _Rolling(_concat(a)), _Rolling(_concat(b))
    lo, hi = 0, min(max((len(s) for s in a), default=0), max((len(s) for s in b), default=0))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if ra.has_common(rb, mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


# --------------------------------------------------------------------------- check
def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def _compare(gen: list[tuple[str, NoteLine]], ref: ReferencePiece) -> dict[str, Any]:
    budget, kept = MAX_REF_NOTES, []
    dropped_lines = dropped_notes = 0
    for i, ln in enumerate(ref.lines):
        n = len(ln.pitches)
        take = 0 if i >= MAX_REF_LINES else min(n, budget, MAX_LINE_NOTES)
        if take < 2:  # a single note has no interval
            dropped_lines += 1
            dropped_notes += n
            continue
        dropped_notes += n - take
        kept.append(NoteLine(ln.pitches[:take], None if ln.onsets is None else ln.onsets[:take]))
        budget -= take
    ref_iv = [intervals(ln) for ln in kept]
    ref_rh = [r for ln in kept if (r := ioi_ratios(ln)) is not None]
    rhythm_available = bool(ref_rh)
    ref_mel_set = set().union(*(_ngrams(s, MELODIC_N) for s in ref_iv)) if ref_iv else set()
    ref_rh_set = set().union(*(_ngrams(s, RHYTHM_N) for s in ref_rh)) if ref_rh else set()

    per_line: list[dict[str, Any]] = []
    flags: list[str] = []
    notices: list[str] = []
    gen_iv = []
    for track, line in gen:
        iv = intervals(line)
        gen_iv.append(iv)
        mel = containment(_ngrams(iv, MELODIC_N), ref_mel_set)
        rh: float | None = None
        if rhythm_available:
            g_rh = ioi_ratios(line)
            rh = containment(_ngrams(g_rh, RHYTHM_N), ref_rh_set) if g_rh is not None else None
        d: dict[str, Any] = {
            "track": track,
            "intervals": len(iv),
            "melodic_ngram_containment": _round(mel),
            "rhythm_ngram_containment": _round(rh),
        }
        d["measured"] = mel is not None
        if mel is None:
            d["not_measured"] = (
                f"too short: fewer than {MIN_NGRAMS} distinct {MELODIC_N}-interval n-grams "
                "that are not all repeated notes"
            )
            if SHORT_LINE_MIN <= len(iv) <= SHORT_LINE_MAX and any(iv):
                # notice only: common figures (scales, arpeggios) share long runs
                srun = longest_common_run([iv], ref_iv)
                d["short_line_run"] = srun
                if srun >= math.ceil(SHORT_RUN_SHARE * len(iv)):
                    notices.append(f"short_line_run:{track}")
        per_line.append(d)
        if mel is not None and mel >= MELODIC_FLAG:
            flags.append(f"melodic_ngram:{track}")
        elif (
            mel is not None and rh is not None and mel >= COMBINED_MELODIC and rh >= COMBINED_RHYTHM
        ):
            flags.append(f"melody_and_rhythm:{track}")
        elif rh is not None and rh >= RHYTHM_NOTICE:
            notices.append(f"rhythm_only:{track}")
    run = longest_common_run(gen_iv, ref_iv)
    if run >= RUN_FLAG:
        flags.append("longest_common_interval_run")

    def best(key: str) -> float | None:
        vals = [d[key] for d in per_line if d[key] is not None]
        return max(vals) if vals else None

    measured = [d["track"] for d in per_line if d["measured"]]
    return {
        "item_id": ref.item_id,
        # "not_measured": no generated track could be measured (a run flag may still apply)
        "status": "checked" if measured else "not_measured",
        "reference_lines": len(kept),
        "truncated": (
            {"lines_dropped": dropped_lines, "notes_dropped": dropped_notes}
            if dropped_notes
            else None
        ),
        "reference_notes": sum(len(ln.pitches) for ln in kept),
        "rhythm_available": rhythm_available,
        "melodic_ngram_containment": best("melodic_ngram_containment"),
        "rhythm_ngram_containment": best("rhythm_ngram_containment") if rhythm_available else None,
        "longest_common_interval_run": run,
        "per_track": per_line,
        "flags": flags,
        "notices": notices,
        "flagged": bool(flags),
    }


def check_lines(
    gen: list[tuple[str, NoteLine]],
    references: Sequence[ReferencePiece],
    not_checked: Sequence[dict[str, str]] = (),
) -> dict[str, Any]:
    """Compare generated lines against each reference piece. `not_checked` lists dossier
    items that are pieces but had no note data (carried into the report unchanged).

    Status: `checked` only when every reference with notes was compared and every generated
    track was measured; `partial` when something was left out (pieces without notes, the
    work cap, unmeasurable tracks); `not_measured` when no generated track could be
    measured; `not_checked` when nothing could be compared at all."""
    refs = sorted(references, key=lambda r: r.item_id)
    lines: list[tuple[str, NoteLine]] = []
    gen_truncated: list[dict[str, Any]] = []
    for track, ln in gen[:MAX_GEN_LINES]:
        n = len(ln.pitches)
        if n > MAX_LINE_NOTES:
            gen_truncated.append({"track": track, "notes_dropped": n - MAX_LINE_NOTES})
            on = None if ln.onsets is None else ln.onsets[:MAX_LINE_NOTES]
            ln = NoteLine(ln.pitches[:MAX_LINE_NOTES], on)
        lines.append((track, ln))
    gen_notes = sum(len(line.pitches) for _, line in lines)
    results: list[dict[str, Any]] = []
    skipped = [{"item_id": d["item_id"], "reason": d["reason"]} for d in not_checked]
    work = 0
    for r in refs:
        if not r.lines:
            skipped.append({"item_id": r.item_id, "reason": "no note lines in the reference"})
            continue
        if not lines:
            continue
        cost = gen_notes + min(MAX_REF_NOTES, sum(len(ln.pitches) for ln in r.lines))
        if work + cost > MAX_WORK:
            skipped.append(
                {"item_id": r.item_id, "reason": f"too large: work cap of {MAX_WORK} notes reached"}
            )
            continue
        work += cost
        results.append(_compare(lines, r))
    skipped.sort(key=lambda d: d["item_id"])
    unmeasured = sorted({d["track"] for r in results for d in r["per_track"] if not d["measured"]})
    truncated = gen_truncated + [
        {"item_id": r["item_id"], **r["truncated"]} for r in results if r["truncated"]
    ]
    flagged = [r["item_id"] for r in results if r["flagged"]]
    reason: str | None = None
    if not lines:
        status = "not_checked"
        reason = "the generated piece has no melodic line (fewer than 2 note onsets)"
    elif not results:
        status, reason = "not_checked", "no reference note data available"
    elif len(unmeasured) == len(lines):
        status = "not_measured"
        reason = "every generated line is too short to measure"
    elif skipped or unmeasured or truncated or len(gen) > len(lines):
        status = "partial"
    else:
        status = "checked"
    report: dict[str, Any] = {
        "method": METHOD,
        "status": status,
        "flagged": bool(flagged),
        "flagged_items": flagged,
        "thresholds": THRESHOLDS,
        "generated": {
            "lines": len(lines),
            "notes": gen_notes,
            "lines_not_checked": [t for t, _ in gen[MAX_GEN_LINES:]],
            "lines_not_measured": unmeasured if results else [],
        },
        "references": results,
        "not_checked": skipped,
        "truncated": truncated,
    }
    if reason is not None:
        report["reason"] = reason
    return report


def check(
    ir: MusicIR,
    references: Sequence[ReferencePiece],
    not_checked: Sequence[dict[str, str]] = (),
) -> dict[str, Any]:
    """The anti-copy report of a compiled piece (IR in, report out)."""
    return check_lines(lines_from_ir(ir), references, not_checked)


def warnings(report: dict[str, Any]) -> list[str]:
    """Short, human-readable lines for a result's `warnings`."""
    out: list[str] = []
    for r in report.get("references", []):
        if r["flagged"]:
            out.append(f"anti-copy: overlap with {r['item_id']} above threshold: {overlap_text(r)}")
        for n in r.get("notices", []):
            out.append(
                f"anti-copy: {r['item_id']}: {n.replace(':', ' on track ', 1)} (notice only)"
            )
    status = report.get("status")
    if status == "not_checked":
        out.append(f"anti-copy: not checked ({report.get('reason', 'no reference note data')})")
    elif status == "not_measured":
        out.append(f"anti-copy: not measured ({report.get('reason')}); not a pass")
    if status in ("partial", "not_measured"):
        for d in report.get("not_checked", []):
            out.append(f"anti-copy: {d['item_id']} not checked ({d['reason']})")
    gen = report.get("generated", {})
    if status == "partial" and gen.get("lines_not_measured"):
        out.append(
            "anti-copy: track(s) too short to measure, not a pass: "
            + ", ".join(gen["lines_not_measured"])
        )
    if report.get("truncated"):
        parts = [
            f"{t.get('item_id') or 'track ' + str(t['track'])}: {t['notes_dropped']} notes"
            + (f", {t['lines_dropped']} lines" if t.get("lines_dropped") else "")
            for t in report["truncated"]
        ]
        out.append("anti-copy: data cut at the size caps, not fully checked: " + "; ".join(parts))
    if gen.get("lines_not_checked"):
        out.append(
            f"anti-copy: only the first {MAX_GEN_LINES} tracks were checked; not checked: "
            + ", ".join(gen["lines_not_checked"])
        )
    return out


def overlap_text(r: dict[str, Any]) -> str:
    """The measured overlap of one reference result, as stated to the agent and the user."""
    parts = [
        f"melodic {MELODIC_N}-gram containment {r['melodic_ngram_containment']} "
        f"(flag at {MELODIC_FLAG})",
        f"longest common interval run {r['longest_common_interval_run']} (flag at {RUN_FLAG})",
    ]
    if r["rhythm_ngram_containment"] is not None:
        parts.append(f"rhythm {RHYTHM_N}-gram containment {r['rhythm_ngram_containment']}")
    if r["flags"]:
        parts.append("flags: " + ", ".join(r["flags"]))
    return "; ".join(parts)
