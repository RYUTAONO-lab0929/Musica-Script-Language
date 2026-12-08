"""Aggregate statistics for four-part chorales, computed with MusicaScript's own theory tools.

Input is a corpus-neutral list of `CorpusPiece`s (four voices of `CorpusNote`s with onsets and
durations in quarter notes, 12-EDO MIDI numbers and fermata flags), so the computation can be
tested on a synthetic fixture without any external corpus. The corpus adapter (music21) lives
in `scripts/knowledge/derive_bach_chorale_stats.py`; only the aggregate numbers it produces are
committed (docs/DATA_PROVENANCE.md, ADR-0007).

Each piece is turned into a Music IR (12-EDO, A4 = 440 Hz, one quarter note = 1 s, style
"baroque", the given key) and then measured with:

- `theory.validate(ir, "common_practice.chorale")` — rule violation counts (parallels,
  crossing, spacing, overlap, leading tone, ranges);
- `theory.analyze_harmony` — chord qualities and roman numerals per onset slice, and cadence
  types at soprano fermatas;
- plain counting — voice ranges and melodic intervals.

Method limits (also stated in the output): one global key per piece (no modulation
tracking), harmony labels per onset slice without non-chord-tone filtering, cadences only at
soprano fermatas and classified from the last two distinct labels in that global key.
"""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from musicascript.ir.models import DeviceDef, MusicIR, NoteEvent, Provenance, TempoSegment, Track
from musicascript.ir.models import Tuning as IRTuning
from musicascript.theory import analyze_harmony, get_ruleset, validate
from musicascript.theory.view import midi_name

STATS_FORMAT = "musicascript.chorale-stats/0.1.0"
VOICES: tuple[str, ...] = ("soprano", "alto", "tenor", "bass")
CHORALE_RULESET = "common_practice.chorale"
TOP_ROMANS = 30
MAX_INTERVAL_BIN = 12
_ROUND = 6


@dataclass(frozen=True)
class CorpusNote:
    onset: float  # quarter notes from the start of the piece
    dur: float  # quarter notes, > 0
    midi: int  # 12-EDO step, MIDI numbering (C4 = 60)
    fermata: bool = False


@dataclass(frozen=True)
class CorpusPiece:
    id: str
    key: str  # e.g. "G major", "F# minor"
    voices: tuple[tuple[CorpusNote, ...], ...]  # soprano, alto, tenor, bass

    def __post_init__(self) -> None:
        if len(self.voices) != len(VOICES):
            raise ValueError(f"{self.id}: expected {len(VOICES)} voices, got {len(self.voices)}")
        for v in self.voices:
            if not v:
                raise ValueError(f"{self.id}: empty voice")
            for n in v:
                if n.dur <= 0 or n.onset < 0:
                    raise ValueError(f"{self.id}: bad note {n}")


def piece_from_dict(d: Mapping[str, Any]) -> CorpusPiece:
    return CorpusPiece(
        id=str(d["id"]),
        key=str(d["key"]),
        voices=tuple(
            tuple(
                CorpusNote(
                    float(n["onset"]), float(n["dur"]), int(n["midi"]), bool(n.get("fermata"))
                )
                for n in voice
            )
            for voice in d["voices"]
        ),
    )


def piece_to_dict(p: CorpusPiece) -> dict[str, Any]:
    return {
        "id": p.id,
        "key": p.key,
        "voices": [
            [{"onset": n.onset, "dur": n.dur, "midi": n.midi, "fermata": n.fermata} for n in voice]
            for voice in p.voices
        ],
    }


def _freq(midi: int) -> float:
    return float(440.0 * 2.0 ** ((midi - 69) / 12.0))


def piece_to_ir(p: CorpusPiece) -> MusicIR:
    """Music IR of a chorale: 12-EDO, tempo 60 (1 quarter = 1 s), style baroque, its key."""
    tracks = [
        Track(
            id=name,
            instrument="voice",
            events=[NoteEvent(start=n.onset, dur=n.dur, freq=_freq(n.midi)) for n in voice],
        )
        for name, voice in zip(VOICES, p.voices, strict=True)
    ]
    end = max(n.onset + n.dur for v in p.voices for n in v)
    return MusicIR(
        title=p.id,
        duration=end + 1.0,
        meter=None,
        tempo=[TempoSegment(start_beat=0.0, start_time=0.0, bpm=60.0, bpm_end=60.0)],
        tuning=IRTuning(kind="edo", reference_hz=440.0, divisions=12),
        instruments=[DeviceDef(id="voice", kind="synth.sine")],
        tracks=tracks,
        meta={"style": "baroque", "key": p.key},
        provenance=Provenance(compiler="musicascript.knowledge.chorale_stats", source_sha256=""),
    )


# ------------------------------------------------------------------------ cadences
def roman_base(roman: str) -> str:
    """Numeral without inversion/seventh figures: "V65" -> "V", "vii°7" -> "vii°"."""
    return roman.rstrip("0123456789")


def classify_cadence(prev: str | None, last: str | None) -> str:
    """Cadence type from the last two distinct roman numerals (global key)."""
    if last is None or "/" in last:
        return "other"
    end = roman_base(last)
    before = None if prev is None or "/" in prev else roman_base(prev)
    if end in ("I", "i"):
        if before in ("V", "vii°", "viiø"):  # dominant function: V, vii°(7), viiø7
            return "authentic"
        if before in ("IV", "iv"):
            return "plagal"
        return "other"
    if end == "V":
        return "half"
    if end in ("vi", "VI") and before == "V":
        return "deceptive"
    return "other"


def _cadences(labels: Sequence[dict[str, Any]], soprano: Iterable[CorpusNote]) -> list[str]:
    by_time = {round(float(lab["time"]), _ROUND): i for i, lab in enumerate(labels)}
    out: list[str] = []
    for n in soprano:
        if not n.fermata:
            continue
        i = by_time.get(round(n.onset, _ROUND))
        if i is None:
            out.append("other")
            continue
        last = labels[i]["roman"]
        prev = None
        for j in range(i - 1, -1, -1):
            r = labels[j]["roman"]
            if r is not None and r != last:
                prev = r
                break
        out.append(classify_cadence(prev, last))
    return out


# ------------------------------------------------------------------------ statistics
def _interval_bin(semitones: int) -> str:
    return str(semitones) if semitones <= MAX_INTERVAL_BIN else f">{MAX_INTERVAL_BIN}"


def _interval_summary(hist: Counter[str]) -> dict[str, Any]:
    total = sum(hist.values())
    bins = [str(i) for i in range(MAX_INTERVAL_BIN + 1)] + [f">{MAX_INTERVAL_BIN}"]
    steps = hist["1"] + hist["2"]
    repeats = hist["0"]
    return {
        "histogram_abs_semitones": {b: hist[b] for b in bins},
        "total": total,
        "share_repeated": _share(repeats, total),
        "share_steps_1_2": _share(steps, total),
        "share_leaps_3_plus": _share(total - steps - repeats, total),
    }


def _share(n: int, total: int) -> float | None:
    return None if total == 0 else round(n / total, 4)


def _per_1000(n: int, total: int) -> float | None:
    return None if total == 0 else round(1000.0 * n / total, 3)


def compute_stats(pieces: Sequence[CorpusPiece]) -> dict[str, Any]:
    """Deterministic aggregate statistics (JSON-serialisable) over `pieces`."""
    pitches: dict[str, list[int]] = {v: [] for v in VOICES}
    piece_extremes: dict[str, list[tuple[str, int, int]]] = {v: [] for v in VOICES}
    intervals: dict[str, Counter[str]] = {v: Counter() for v in VOICES}
    qualities: Counter[str] = Counter()
    romans: Counter[str] = Counter()
    cadences: Counter[str] = Counter()
    rule_counts: Counter[str] = Counter()
    rule_pieces: Counter[str] = Counter()
    slices = transitions = unlabelled = 0
    rule_ids = [r.id for r in get_ruleset(CHORALE_RULESET).rules]

    for p in pieces:
        for name, voice in zip(VOICES, p.voices, strict=True):
            ordered = sorted(voice, key=lambda n: (n.onset, -n.midi))
            pitches[name] += [n.midi for n in ordered]
            midis = [n.midi for n in voice]
            piece_extremes[name].append((p.id, min(midis), max(midis)))
            for a, b in zip(ordered, ordered[1:], strict=False):
                intervals[name][_interval_bin(abs(b.midi - a.midi))] += 1
        ir = piece_to_ir(p)
        labels = analyze_harmony(ir)
        slices += len(labels)
        transitions += max(len(labels) - 1, 0)
        for lab in labels:
            if lab["quality"] is None:
                unlabelled += 1
            else:
                qualities[lab["quality"]] += 1
                romans[lab["roman"]] += 1
        cadences.update(_cadences(labels, p.voices[0]))
        rep = validate(ir, CHORALE_RULESET)
        found = Counter(v["rule"] for v in rep["violations"])
        rule_counts.update(found)
        rule_pieces.update(found.keys())

    labelled = sum(qualities.values())
    top = sorted(romans.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_ROMANS]
    all_intervals: Counter[str] = Counter()
    for h in intervals.values():
        all_intervals.update(h)
    return {
        "format": STATS_FORMAT,
        "corpus": {
            "pieces": len(pieces),
            "notes": sum(len(v) for v in pitches.values()),
            "onset_slices": slices,
            "slice_transitions": transitions,
        },
        "voice_ranges": {
            v: (
                {
                    "lowest": midi_name(min(ps)),
                    "highest": midi_name(max(ps)),
                    "lowest_midi": min(ps),
                    "highest_midi": max(ps),
                    "median_midi": statistics.median_low(ps),
                    "pieces_at_lowest": sorted(
                        pid for pid, lo, _ in piece_extremes[v] if lo == min(ps)
                    ),
                    "pieces_at_highest": sorted(
                        pid for pid, _, hi in piece_extremes[v] if hi == max(ps)
                    ),
                }
                if ps
                else None
            )
            for v, ps in pitches.items()
        },
        "melodic_intervals": {
            **{v: _interval_summary(h) for v, h in intervals.items()},
            "all_voices": _interval_summary(all_intervals),
        },
        "harmony": {
            "labelled_slices": labelled,
            "unlabelled_slices": unlabelled,
            "quality_counts": dict(sorted(qualities.items())),
            "quality_shares": {q: _share(n, labelled) for q, n in sorted(qualities.items())},
            "distinct_roman_numerals": len(romans),
            f"top_{TOP_ROMANS}_roman_numerals": [
                {"roman": r, "count": n, "share": _share(n, labelled)} for r, n in top
            ],
        },
        "cadences_at_soprano_fermatas": {
            "total": sum(cadences.values()),
            "counts": {
                k: cadences[k] for k in ("authentic", "plagal", "half", "deceptive", "other")
            },
        },
        "chorale_ruleset": {
            "ruleset": CHORALE_RULESET,
            "violations": {r: rule_counts[r] for r in rule_ids},
            "pieces_with_violation": {r: rule_pieces[r] for r in rule_ids},
            "violations_per_1000_slice_transitions": {
                r: _per_1000(rule_counts[r], transitions) for r in rule_ids
            },
        },
        "method": {
            "key": "one global key per piece (no modulation tracking)",
            "harmony": "theory.analyze_harmony per onset slice; non-chord tones not filtered",
            "cadences": "soprano fermatas; last two distinct roman numerals in the global key",
            "intervals": "consecutive notes per voice, rests ignored, absolute semitones",
            "ir": "12-EDO, A4 = 440 Hz, 1 quarter note = 1 s, meta.style = baroque",
        },
    }
