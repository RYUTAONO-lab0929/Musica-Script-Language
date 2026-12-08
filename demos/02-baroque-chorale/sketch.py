# ruff: noqa: E501  (the embedded MusicaScript lines are kept as they appear in the .msc)
"""Drafting aid for `chorale.msc` (demo 02). Prints the MusicaScript source to stdout.

    python demos/02-baroque-chorale/sketch.py > demos/02-baroque-chorale/chorale.msc

The `.msc` file is the source of the piece; this script documents how its alto, tenor and
bass were found, and a test checks that it still prints exactly the committed file.

The soprano melody and the chord of every beat are written by hand (an original melody, not
a chorale tune). The lower voices are chosen by a dynamic programme over complete voicings,
using classroom four-part conventions as constraints (our modelling choices, the same ones
`common_practice.chorale` checks): conventional SATB ranges, no crossing or overlap, upper
voices within an octave, no parallel (or contrary) fifths/octaves/unisons, every chord
tone present (a missing fifth costs extra), the leading tone never doubled, a bass leading
tone in V6 resolving up to the tonic, inner-voice leaps of at most a fifth; among the
remaining voicings the one with the least total motion wins (bass motion counts half).
"""

from __future__ import annotations

from itertools import product

NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]
RANGES = {"alto": (55, 74), "tenor": (48, 67), "bass": (40, 60)}  # chorale.VOICE_RANGES

# chord name -> (pitch classes root/third/fifth[/seventh], leading tone pc or None)
CHORDS = {
    "I": ((7, 11, 2), None),
    "ii": ((9, 0, 4), None),
    "iii": ((11, 2, 6), None),
    "IV": ((0, 4, 7), None),
    "V": ((2, 6, 9), 6),
    "V7": ((2, 6, 9, 0), 6),
    "vi": ((4, 7, 11), None),
    "V/vi": ((11, 3, 6), 3),
}

# (soprano MIDI, chord, beats); every phrase is two 4/4 bars ending on a half-note fermata
PHRASES = [
    [
        (67, "I", 1),
        (69, "V", 1),
        (71, "I", 1),
        (72, "IV", 1),
        (71, "I", 1),
        (69, "ii", 1),
        (69, "V", 2),
    ],
    [
        (71, "I", 1),
        (72, "ii", 1),
        (74, "V", 1),
        (72, "V7", 1),
        (71, "I", 1),
        (69, "V", 1),
        (67, "I", 2),
    ],
    [
        (71, "I", 1),
        (71, "vi", 1),
        (69, "ii", 1),
        (67, "vi", 1),
        (66, "V/vi", 1),
        (67, "vi", 1),
        (66, "V/vi", 2),
    ],
    [
        (74, "I", 1),
        (72, "IV", 1),
        (71, "I", 1),
        (69, "ii", 1),
        (71, "I", 1),
        (69, "V", 1),
        (67, "I", 2),
    ],
]

Voicing = tuple[int, int, int]  # alto, tenor, bass


def name(p: int) -> str:
    return f"{NAMES[p % 12]}{p // 12 - 1}"


def voicings(sop: int, chord: str) -> list[tuple[Voicing, float]]:
    pcs, lt = CHORDS[chord]
    root, third = pcs[0], pcs[1]
    out = []
    ranges = [range(lo, hi + 1) for lo, hi in RANGES.values()]
    for a, t, b in product(*ranges):
        notes = (sop, a, t, b)
        if not sop >= a >= t >= b or sop - a > 12 or a - t > 12:
            continue
        if any(n % 12 not in pcs for n in notes):
            continue
        if b % 12 not in (root, third):
            continue
        if lt is not None and sum(n % 12 == lt for n in notes) > 1:
            continue
        present = {n % 12 for n in notes}
        missing = [pc for pc in pcs if pc not in present]
        if missing and (missing != [pcs[2]] or len(pcs) == 4):
            continue
        cost = (1.0 if missing else 0.0) + (0.6 if b % 12 == third else 0.0)
        cost += 0.3 if sum(n % 12 == third for n in notes) > 1 else 0.0  # prefer root doubling
        out.append(((a, t, b), cost))
    return out


def bad_motion(prev: tuple[int, ...], cur: tuple[int, ...]) -> bool:
    for i in range(4):
        for j in range(i + 1, 4):
            iv0, iv1 = (prev[i] - prev[j]) % 12, (cur[i] - cur[j]) % 12
            moved = prev[i] != cur[i] and prev[j] != cur[j]
            if moved and iv0 == iv1 and iv0 in (0, 7):
                return True  # parallel or contrary fifths / octaves / unisons
    for i in range(3):  # overlap between neighbours
        if cur[i] < prev[i + 1] or cur[i + 1] > prev[i]:
            return True
    return False


def motion_cost(prev: tuple[int, ...], cur: tuple[int, ...]) -> float | None:
    cost = 0.0
    for k in (1, 2):  # inner voices
        d = abs(cur[k] - prev[k])
        if d > 7 or d == 6:
            return None
        cost += d
    d = abs(cur[3] - prev[3])
    if d == 6 or d > 12:
        return None
    return cost + 0.5 * d


def harmonize(melody: list[tuple[int, str, int]]) -> list[tuple[int, ...]]:
    layers = [voicings(s, c) for s, c, _ in melody]
    best: list[dict[Voicing, tuple[float, Voicing | None]]] = [{v: (c, None) for v, c in layers[0]}]
    for k in range(1, len(melody)):
        prev_s, prev_c, _ = melody[k - 1]
        s = melody[k][0]
        lt = CHORDS[prev_c][1]
        layer: dict[Voicing, tuple[float, Voicing | None]] = {}
        for v, c in layers[k]:
            cur = (s, *v)
            pick: tuple[float, Voicing | None] | None = None
            for pv, (pc, _) in best[-1].items():
                prev = (prev_s, *pv)
                if bad_motion(prev, cur):
                    continue
                if lt is not None and prev_c.startswith("V") and pv[2] % 12 == lt:
                    if v[2] != pv[2] + 1:  # bass leading tone resolves up by a semitone
                        continue
                m = motion_cost(prev, cur)
                if m is None:
                    continue
                if pick is None or pc + m + c < pick[0]:
                    pick = (pc + m + c, pv)
            if pick is not None:
                layer[v] = pick
        best.append(layer)
    v_end = min(best[-1], key=lambda v: best[-1][v][0])
    path: list[Voicing] = [v_end]
    for k in range(len(melody) - 1, 0, -1):
        prev = best[k][path[-1]][1]
        assert prev is not None
        path.append(prev)
    path.reverse()
    return [(s, *v) for (s, _, _), v in zip(melody, path, strict=True)]


def main() -> None:
    melody = [n for ph in PHRASES for n in ph]
    chords = harmonize(melody)
    voices = ("soprano", "alto", "tenor", "bass")
    print(HEADER)
    k = 0
    for p, ph in enumerate(PHRASES, 1):
        rows = chords[k : k + len(ph)]
        durs = [d for _, _, d in ph]
        print(f"  // phrase {p}: " + " ".join(c for _, c, _ in ph))
        for i, v in enumerate(voices):
            notes = ", ".join(f"{name(r[i])}:{d}b" for r, d in zip(rows, durs, strict=True))
            print(f"  let {v}_{p} = seq [{notes}]")
        print()
        k += len(ph)
    print(BODY)


HEADER = """\
// Demo 02 - four-part chorale in G major (original melody and harmony; no chorale quoted).
// Generated by sketch.py (soprano and chords by hand, lower voices by a voice-leading search);
// edit both together. Four phrases of two 4/4 bars, each ending on a half-note fermata.
piece "Chorale in G (demo 02)" {
  meta { seed: 2, style: "baroque", key: "G major", profile: "composer.bach.chorales" }
  tempo 56
  meter 4/4
  tuning edo(12, a4: 440hz)
  length 37s
"""

BODY = """\
  instrument flute8 = synth.additive(partials: [1, 0.3, 0.12, 0.05], attack: 40ms, release: 250ms)
  instrument principal = synth.additive(partials: [1, 0.55, 0.3, 0.18, 0.1, 0.05], attack: 40ms, release: 250ms)
  instrument bourdon = synth.additive(partials: [1, 0.15, 0.4, 0.05, 0.12], attack: 50ms, release: 300ms)
  bus church = fx.reverb(size: 0.78, damp: 0.45, mix: 0.28) | fx.gain(level: -3dB)

  part soprano on principal -> church {
    pan: 0.15
    at 0b: concat(soprano_1, soprano_2, soprano_3, soprano_4) vel 0.5
  }
  part alto on flute8 -> church {
    pan: -0.15
    at 0b: concat(alto_1, alto_2, alto_3, alto_4) vel 0.42
  }
  part tenor on flute8 -> church {
    pan: 0.3
    at 0b: concat(tenor_1, tenor_2, tenor_3, tenor_4) vel 0.42
  }
  part bass on bourdon -> church {
    pan: -0.3
    at 0b: concat(bass_1, bass_2, bass_3, bass_4) vel 0.5
  }
}"""


if __name__ == "__main__":
    main()
