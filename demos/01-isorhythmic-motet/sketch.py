# ruff: noqa: E501  (the embedded MusicaScript lines are kept as they appear in the .msc)
"""Drafting aid for `motet.msc` (demo 01). Prints the MusicaScript source to stdout.

    python demos/01-isorhythmic-motet/sketch.py > demos/01-isorhythmic-motet/motet.msc

The `.msc` file is the source of the piece; this script only documents how its notes were
found, and a test checks that it still prints exactly the committed file. Every rule below
is our own modelling choice for this demo (see README.md), not a rule taken from a source:

- tenor: an invented 10-pitch color laid against a 4-note talea (+1 rest), five statements
  at full values, then five in halved values (diminution);
- motetus and triplum: fixed rhythms repeated with every talea statement (also halved), with
  pitches chosen by a small dynamic programme: notes that are long or start with a tenor note
  are consonant with the voices below (unison, third, fifth, sixth, octave; fourths allowed
  between the two upper voices), the first note of each talea statement makes a perfect
  consonance with the tenor, short notes may be dissonant only as stepwise passing notes, no
  parallel fifths/octaves at consecutive onsets, small melodic steps preferred;
- final cadence fixed by hand: E3 / G#4 / C#5 -> D3 / A4 / D5 (two rising semitones).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]
WHITE = {0, 2, 4, 5, 7, 9, 11}
CONSONANT = {0, 3, 4, 7, 8, 9}
PERFECT = {0, 7}

COLOR = [53, 52, 50, 55, 57, 53, 55, 48, 52, 50]  # F3 E3 D3 G3 A3 F3 G3 C3 E3 D3 (invented)
TALEA = [(3.0, False), (2.0, False), (1.0, False), (3.0, False), (1.0, True)]  # 10 beats
MOTETUS = [(2, False), (1, False), (1, False), (1, True), (2, False), (1, False), (1, False)]
MOTETUS += [(1, False)]
TRIPLUM = [(1, False), (0.5, False), (0.5, False), (1, False), (1, False), (0.5, False)]
TRIPLUM += [(0.5, False), (1, False), (0.5, True), (0.5, False), (1, False), (1, False)]
TRIPLUM += [(1, False)]
FACTORS = [1.0] * 5 + [0.5] * 5  # talea statements: five full, five in diminution
FINAL = [(1.5, False), (1.0, False), (0.5, False), (5.0, False)]  # upper voices, last statement


@dataclass
class Note:
    start: float
    dur: float
    rest: bool
    pitch: int | None = None
    strong: bool = False
    talea_start: bool = False


def name(p: int) -> str:
    return f"{NAMES[p % 12]}{p // 12 - 1}"


def build_tenor() -> list[Note]:
    out: list[Note] = []
    t, c = 0.0, 0
    for f in FACTORS:
        for i, (d, rest) in enumerate(TALEA):
            n = Note(t, d * f, rest, talea_start=i == 0)
            if not rest:
                n.pitch = COLOR[c % len(COLOR)]
                c += 1
            out.append(n)
            t += d * f
    return out


def build_rhythm(pattern: Sequence[tuple[float, bool]], tenor: list[Note]) -> list[Note]:
    onsets = {n.start for n in tenor if not n.rest}
    starts = {n.start for n in tenor if n.talea_start}
    out: list[Note] = []
    t = 0.0
    for k, f in enumerate(FACTORS):
        pat = FINAL if k == len(FACTORS) - 1 else [(d * f, r) for d, r in pattern]
        for d, rest in pat:
            out.append(Note(t, d, rest, strong=d >= f or t in onsets, talea_start=t in starts))
            t += d
    return out


def sounding(voice: list[Note], t: float) -> int | None:
    for n in voice:
        if n.start <= t < n.start + n.dur:
            return n.pitch
    return None


def solve(
    notes: list[Note], lower: list[list[Note]], lo: int, hi: int, forced: dict[int, int]
) -> None:
    """Choose pitches for `notes` (in place) by dynamic programming over (note, pitch)."""
    idx = [i for i, n in enumerate(notes) if not n.rest]
    cand: dict[int, list[int]] = {}
    for i in idx:
        n = notes[i]
        if i in forced:
            cand[i] = [forced[i]]
            continue
        below = [sounding(v, n.start) for v in lower]
        ps = []
        for p in range(lo, hi + 1):
            if p % 12 not in WHITE:
                continue
            ivs = [(p - b) for b in below if b is not None]
            if any(iv <= 0 for iv in ivs[:1]):  # stay above the tenor
                continue
            tenor_iv = ivs[0] % 12 if ivs else None
            if n.talea_start and tenor_iv is not None and tenor_iv not in PERFECT:
                continue
            ok = [iv % 12 in CONSONANT or (j > 0 and iv % 12 == 5) for j, iv in enumerate(ivs)]
            if n.strong and not all(ok):
                continue
            ps.append(p)
        cand[i] = ps

    def diss(i: int, p: int) -> bool:
        below = [sounding(v, notes[i].start) for v in lower]
        return any(
            (p - b) % 12 not in CONSONANT and not (j > 0 and (p - b) % 12 == 5)
            for j, b in enumerate(below)
            if b is not None
        )

    def step_cost(a: int, b: int) -> float | None:
        d = abs(a - b)
        if d == 6 or d > 12 or 7 < d < 12:
            return None
        return {0: 2.0, 1: 0.0, 2: 0.0, 3: 1.0, 4: 1.0, 5: 2.0, 7: 3.0, 12: 4.0}[d]

    def parallel(i0: int, p0: int, i1: int, p1: int) -> bool:
        for v in lower:
            b0, b1 = sounding(v, notes[i0].start), sounding(v, notes[i1].start)
            if b0 is None or b1 is None or p0 == p1 or b0 == b1:
                continue
            if (p0 - b0) % 12 == (p1 - b1) % 12 and (p0 - b0) % 12 in PERFECT:
                return True
        return False

    best: dict[tuple[int, int], tuple[float, int | None]] = {}
    first = idx[0]
    for p in cand[first]:
        best[(first, p)] = (0.0, None)
    for a, b in zip(idx, idx[1:], strict=False):
        for p in cand[b]:
            choice: tuple[float, int | None] | None = None
            for q in cand[a]:
                if (a, q) not in best:
                    continue
                c = step_cost(q, p)
                if c is None or parallel(a, q, b, p):
                    continue
                if diss(a, q) and (abs(q - p) > 2 or abs(q - (best[(a, q)][1] or q)) > 2):
                    continue  # a dissonant passing note must be left (and reached) by step
                weak_perfect = notes[b].strong and not notes[b].talea_start
                c += 0.5 if weak_perfect and not diss(b, p) and _perfect(notes, lower, b, p) else 0
                total = best[(a, q)][0] + c
                if choice is None or total < choice[0]:
                    choice = (total, q)
            if choice is not None:
                best[(b, p)] = choice
    last = idx[-1]
    end = min((best[(last, p)][0], p) for p in cand[last] if (last, p) in best)[1]
    p_cur: int | None = end
    for i in reversed(idx):
        notes[i].pitch = p_cur
        p_cur = best[(i, p_cur)][1] if p_cur is not None else None


def _perfect(notes: list[Note], lower: list[list[Note]], i: int, p: int) -> bool:
    b = sounding(lower[0], notes[i].start)
    return b is not None and (p - b) % 12 in PERFECT


def seq(notes: list[Note]) -> str:
    items = []
    for n in notes:
        d = f"{n.dur:g}b"
        items.append(f"rest:{d}" if n.rest else f"{name(n.pitch or 0)}:{d}")
    return ", ".join(items)


def statements(notes: list[Note], tenor: list[Note]) -> list[list[Note]]:
    bounds = [n.start for n in tenor if n.talea_start] + [1e9]
    return [
        [n for n in notes if a <= n.start < b] for a, b in zip(bounds, bounds[1:], strict=False)
    ]


def main() -> None:
    tenor = build_tenor()
    motetus = build_rhythm(MOTETUS, tenor)
    triplum = build_rhythm(TRIPLUM, tenor)
    solve(motetus, [tenor], 57, 72, {len(motetus) - 2: 68, len(motetus) - 1: 69})
    solve(triplum, [tenor, motetus], 62, 79, {len(triplum) - 2: 73, len(triplum) - 1: 74})
    print(HEADER)
    for label, notes in (("tenor", tenor), ("motetus", motetus), ("triplum", triplum)):
        for k, part in enumerate(statements(notes, tenor), 1):
            print(f"  let {label}_{k} = seq [{seq(part)}]")
        print()
    print(BODY)


HEADER = """\
// Demo 01 - isorhythmic motet for three synthesised voices (original; no chant or motet quoted).
// Generated by sketch.py (see its docstring for the note-choice rules); edit both together.
// Tenor: invented 10-pitch color x 4-note talea (+1 rest, 10 beats); statements 1-5 at full
// values, 6-10 in diminution (halved). Pythagorean tuning of the 12 names (ratios from C;
// thirds are not pure). Profile claims: see README.md.
piece "Talea in three voices (demo 01)" {
  meta { seed: 1, style: "ars_nova", profile: "composer.machaut.motets" }
  tempo 90
  tuning ratios([1, 1.0534979423868314, 1.125, 1.1851851851851851, 1.265625, 1.3333333333333333, 1.423828125, 1.5, 1.5802469135802468, 1.6875, 1.7777777777777777, 1.8984375], a4: 440hz)
  length 54s
"""

BODY = """\
  instrument low_voice = synth.additive(partials: [1, 0.6, 0.35, 0.25, 0.12, 0.06], attack: 90ms, release: 400ms)
  instrument mid_voice = synth.additive(partials: [1, 0.5, 0.4, 0.15, 0.1, 0.05], attack: 70ms, release: 350ms)
  instrument high_voice = synth.additive(partials: [1, 0.35, 0.3, 0.1, 0.06], attack: 50ms, release: 300ms)
  bus nave = fx.reverb(size: 0.82, damp: 0.5, mix: 0.3) | fx.gain(level: -2.5dB)

  part tenor on low_voice -> nave {
    pan: 0
    at 0b: concat(tenor_1, tenor_2, tenor_3, tenor_4, tenor_5) vel 0.55
    at 50b: concat(tenor_6, tenor_7, tenor_8, tenor_9, tenor_10) vel 0.6
  }
  part motetus on mid_voice -> nave {
    pan: -0.35
    at 0b: concat(motetus_1, motetus_2, motetus_3, motetus_4, motetus_5) vel 0.45
    at 50b: concat(motetus_6, motetus_7, motetus_8, motetus_9, motetus_10) vel 0.5
  }
  part triplum on high_voice -> nave {
    pan: 0.35
    at 0b: concat(triplum_1, triplum_2, triplum_3, triplum_4, triplum_5) vel 0.38
    at 50b: concat(triplum_6, triplum_7, triplum_8, triplum_9, triplum_10) vel 0.42
  }
}"""


if __name__ == "__main__":
    main()
