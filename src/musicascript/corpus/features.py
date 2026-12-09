"""Derived per-piece features (second pass): numbers only, no notes or excerpts.

- `intervals`: histogram of melodic intervals between consecutive notes of each voice. Chords
  are reduced to their top note (MuseScore, DCML) or first note (MusicXML, kern); tied
  continuations are skipped. Values are in semitones as encoded by the source, which for
  MuseScore/MIDI-numbered data means 12-EDO steps; fractional alters (e.g. SymbTr quarter
  tones in MusicXML) are kept, rounded to the nearest half step. Clipped at +/-24.
- `harmony`: from DCML harmony TSVs, RomanText or kern `**harm` spines, when present: label
  counts, label-bigram counts (top `TOP_N`), cadence counts (DCML only), number of key areas.
  Labels are relative to the local key, so bigrams compare across keys.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from musicascript.corpus.discover import safe_file
from musicascript.corpus.formats import FormatError, Harmony, harmony, melodic_lines

FEATURES_VERSION = 1
TOP_N = 40
CLIP = 24


def _bin(semitones: float) -> str:
    v = max(-CLIP, min(CLIP, round(semitones * 2) / 2))
    return str(int(v)) if v == int(v) else f"{v:.1f}"


def interval_histogram(lines: Mapping[str, Sequence[float]]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    for seq in lines.values():
        for a, b in zip(seq, seq[1:], strict=False):
            counts[_bin(b - a)] += 1
    total = sum(counts.values())
    hist = dict(sorted(counts.items(), key=lambda kv: float(kv[0])))
    steps = sum(n for k, n in counts.items() if 0 < abs(float(k)) <= 2)
    return {
        "n": total,
        "voices": len(lines),
        "semitones": hist,
        "share_repeat": round(counts.get("0", 0) / total, 4) if total else None,
        "share_step": round(steps / total, 4) if total else None,
        "share_leap": round((total - steps - counts.get("0", 0)) / total, 4) if total else None,
    }


def harmony_summary(h: Harmony) -> dict[str, Any]:
    labels = Counter(h.labels)
    bigrams = Counter(f"{a}->{b}" for a, b in zip(h.labels, h.labels[1:], strict=False) if a != b)
    return {
        "source": h.source,
        "n_labels": len(h.labels),
        "labels": dict(labels.most_common(TOP_N)),
        "bigrams": dict(bigrams.most_common(TOP_N)),
        "cadences": dict(Counter(h.cadences).most_common()) if h.cadences else {},
        "n_key_areas": len(h.keys),
    }


def compute(ds_dir: Path, files: Sequence[Mapping[str, str]], fragment: str) -> dict[str, Any]:
    """Features of one piece from its file list (as stored in `pieces.files`)."""
    out: dict[str, Any] = {"version": FEATURES_VERSION}
    if fragment:  # a tune inside a multi-tune ABC file: no note-level reader
        return out
    by_role: dict[str, list[Mapping[str, str]]] = {}
    for f in files:
        if not safe_file(ds_dir, f["path"]):
            raise FormatError(f"unsafe or missing file: {f['path']}")
        by_role.setdefault(f["role"], []).append(f)
    note_sources = by_role.get("notes", []) + by_role.get("score", []) + by_role.get("alt", [])
    for f in note_sources:
        lines = melodic_lines(ds_dir / f["path"], f["format"])
        if lines is not None:
            out["intervals"] = {"from": f["format"], **interval_histogram(lines)}
            break
    for f in by_role.get("harmony", []) + by_role.get("score", []):
        h = harmony(ds_dir / f["path"], f["format"])
        if h is not None and h.labels:
            out["harmony"] = harmony_summary(h)
            break
    return out
