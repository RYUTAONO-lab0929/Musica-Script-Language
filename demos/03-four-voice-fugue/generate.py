"""Demo 03 - four-voice fugue in D minor with subject development, built with theory.fugue.

    python demos/03-four-voice-fugue/generate.py -o /tmp/fugue.ir.json

MusicaScript has no construct for a counterpoint *search* (countersubject, free voices), so this
work is a Python generator that calls `musicascript.theory.fugue` (issue #15) and emits Music IR,
as the language spec allows for generated material. Plan (our own; see README.md):

- A (exposition): the subject (original, written for this demo) in alto, soprano, tenor, bass;
  tonal answer; an invertible countersubject; then a sequential episode built on the subject's
  opening (three repetitions, each a step lower).
- B (development): the subject in diatonic inversion (mirrored around D4 in D harmonic minor),
  entering tenor, alto, soprano, bass, again with a sequential episode.
- C (return): the subject in its original form entering from the bottom up, then a final
  D-major (Picardy) chord.

Each section is a separate `exposition()` call (fixed seeds, node-bounded search with a time
limit far above the measured run time, so the result does not depend on machine speed); the
sections are placed end to end and the whole piece is validated again with
`common_practice.chorale` (also across the section joins) by demos/build.py.
"""

from __future__ import annotations

import argparse
import itertools
import math
from collections.abc import Sequence
from typing import Any

from musicascript.ir.models import (
    Bus,
    ControlCurve,
    DeviceDef,
    MusicIR,
    NoteEvent,
    Provenance,
    SectionSpan,
    SourceRef,
    TempoSegment,
    Track,
    Tuning,
)
from musicascript.theory.counterpoint import SearchLimits
from musicascript.theory.fugue import Tone, diatonic_invert, exposition, make_line
from musicascript.theory.view import midi_name

KEY = "D minor"
BPM = 100.0
SUBJECT = make_line(
    [
        ("D4", 1),
        ("A4", 1),
        ("F4", 0.5),
        ("E4", 0.5),
        ("D4", 0.5),
        ("C#4", 0.5),
        ("D4", 1),
        ("G4", 1),
        ("F4", 0.5),
        ("E4", 0.5),
        ("D4", 1),
    ]
)
INVERSION = tuple(
    Tone(diatonic_invert(t.pitch, 62, KEY), t.beats) for t in SUBJECT if t.pitch is not None
)
# node budget decides the result; max_seconds is only a safety net (runs take ~0.1 s)
LIMITS = SearchLimits(max_seconds=300.0)
SECTIONS: Sequence[tuple[str, Any, dict[str, Any]]] = (
    ("A exposition", SUBJECT, {"episode_repeats": 3, "seed": 0}),
    (
        "B inversion",
        INVERSION,
        {"entry_order": ("tenor", "alto", "soprano", "bass"), "episode_repeats": 3, "seed": 1},
    ),
    ("C return", SUBJECT, {"entry_order": ("bass", "tenor", "alto", "soprano"), "seed": 0}),
)
FINAL_PCS = (2, 6, 9)  # D major: the Picardy third is our choice for the ending
FINAL_BEATS = 4.0
PAN = {"soprano": 0.3, "alto": -0.1, "tenor": 0.1, "bass": -0.3}


def _midi(e: NoteEvent) -> int:
    return round(69 + 12 * math.log2(e.freq / 440.0))


def final_chord(last: dict[str, NoteEvent]) -> dict[str, int]:
    """Closest complete D-major chord (bass on D) without parallel fifths/octaves from the
    last notes, voices in order and upper voices within an octave of each other."""
    prev = [_midi(last[v]) for v in PAN]
    options = [
        [p for p in range(q - 7, q + 8) if p % 12 in FINAL_PCS and (i < 3 or p % 12 == 2)]
        for i, q in enumerate(prev)
    ]
    best: tuple[int, tuple[int, ...]] | None = None
    for cand in itertools.product(*options):
        if not cand[0] > cand[1] > cand[2] > cand[3] or {c % 12 for c in cand} != set(FINAL_PCS):
            continue
        if cand[0] - cand[1] > 12 or cand[1] - cand[2] > 12:
            continue
        par = any(
            (prev[i] - prev[j]) % 12 == (cand[i] - cand[j]) % 12 in (0, 7)
            and prev[i] != cand[i]
            and prev[j] != cand[j]
            for i, j in itertools.combinations(range(4), 2)
        )
        if par:
            continue
        cost = sum(abs(c - q) for c, q in zip(cand, prev, strict=True))
        if best is None or cost < best[0]:
            best = (cost, cand)
    if best is None:
        raise RuntimeError("no final chord fits")
    return dict(zip(PAN, best[1], strict=True))


def build_ir() -> MusicIR:
    spb = 60.0 / BPM
    events: dict[str, list[NoteEvent]] = {v: [] for v in PAN}
    form: list[SectionSpan] = []
    summaries = []
    t0 = 0.0
    for name, subject, kw in SECTIONS:
        res = exposition(subject, KEY, bpm=BPM, limits=LIMITS, title=name, **kw)
        if not res.passed:
            raise RuntimeError(f"{name}: exposition failed its chorale check")
        end = res.ir.duration - 1.0  # exposition() adds 1 s of tail
        for tr in res.ir.tracks:
            for e in tr.events:
                assert isinstance(e, NoteEvent)
                beat = (e.source.beat or 0.0) if e.source else 0.0
                events[tr.id].append(
                    e.model_copy(
                        update={
                            "start": t0 + e.start,
                            "params": {**e.params, "section": name},
                            "source": SourceRef(beat=t0 / spb + beat),
                        }
                    )
                )
        form.append(SectionSpan(name=name, start=t0, end=t0 + end))
        summaries.append(f"{name}: answer {res.answer.kind}, rests {list(res.rests) or 'none'}")
        t0 += end
    for v, p in final_chord({v: events[v][-1] for v in PAN}).items():
        events[v].append(
            NoteEvent(
                start=t0,
                dur=FINAL_BEATS * spb,
                freq=440.0 * 2.0 ** ((p - 69) / 12.0),
                label=midi_name(p),
                velocity=0.75,
                params={"role": "final", "section": "C return"},
                source=SourceRef(beat=t0 / spb),
            )
        )
    form[-1] = SectionSpan(name=form[-1].name, start=form[-1].start, end=t0 + FINAL_BEATS * spb)
    total = t0 + FINAL_BEATS * spb
    return MusicIR(
        title="Fugue in D minor with inversion (demo 03)",
        seed=0,
        duration=round(total + 3.0, 6),
        meter=(4, 4),
        tempo=[TempoSegment(start_beat=0, start_time=0, bpm=BPM, bpm_end=BPM)],
        tuning=Tuning(kind="edo", reference_hz=440.0, divisions=12),
        instruments=[
            DeviceDef(
                id="harpsichord",
                kind="synth.pluck",
                params={"decay": 1.6, "brightness": 0.45, "release": 0.15},
            ),
            DeviceDef(
                id="pedal",
                kind="synth.additive",
                params={"partials": [1.0, 0.5, 0.3, 0.15], "attack": 0.03, "release": 0.2},
            ),
        ],
        buses=[
            Bus(
                id="room",
                effects=[
                    DeviceDef(id="room.0", kind="fx.reverb", params={"size": 0.6, "mix": 0.2}),
                    DeviceDef(id="room.1", kind="fx.gain", params={"level": -3.0}),
                ],
            )
        ],
        tracks=[
            Track(
                id=v,
                instrument="pedal" if v == "bass" else "harpsichord",
                bus="room",
                events=list(events[v]),
                controls=[ControlCurve(target="pan", points=[(0.0, PAN[v])])],
            )
            for v in PAN
        ],
        form=form,
        meta={"key": KEY, "style": "baroque", "profile": "composer.bach.fugue", "seed": 0},
        provenance=Provenance(
            compiler="demos/03-four-voice-fugue/generate.py (musicascript.theory.fugue)",
            source_sha256="",
            profile="composer.bach.fugue",
            notes=summaries,
        ),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--out", required=True, help="where to write the Music IR JSON")
    a = ap.parse_args(argv)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(build_ir().to_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
