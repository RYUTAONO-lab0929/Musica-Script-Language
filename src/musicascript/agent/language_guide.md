# MusicaScript v0.2 — concise guide for code generation

A program is one `piece "Title" { ... }`. Comments start with `//`.
Strings: JSON escapes only (`\"` `\\` `\n` `\t` `\uXXXX`); other escapes such as `\'` or `\x41` are errors (MS003).

## Declarations (inside piece)
- `meta { seed: 7, profile: "bach" }` — metadata; `seed` makes randomness reproducible.
- `tempo 72` or `tempo 60 -> 96 over 32b` (linear tempo change over 32 beats).
- `meter 3/4` (optional; music need not be metric).
- `tuning edo(12, a4: 440hz)` | `tuning edo(19)` | `tuning ratios([1, 1.0667, 1.125, ...], a4: 440hz, tonic: 261.63hz)` | `tuning cents([0, 90, 204, ...], tonic: C4)`
  First step must be 1 (ratios) or 0 (cents). Note names need 12-step scales; use degree pitches `^n` for others.
- `length 30s` (optional; otherwise last event + 2s). `channels 8` for multichannel (default 2).
- `speakers ring8` (with `channels 8`) or `speakers stereo`: loudspeaker layout; enables `elevation`/`distance` controls; `pan` is then not allowed.
- `let name = seq [...]` — reusable material.
- `instrument name = <kind>(param: value, ...)` — arguments are always named.
- `bus name = fx.reverb(size: 0.8, mix: 0.3) | fx.delay(time: 0.5b, feedback: 0.4, mix: 0.2)`
  Optional body automates effect params over time: `bus v = fx.reverb(mix: 0) | fx.lowpass() { reverb.mix: curve(0s: 0, 8s: 0.6) lowpass.cutoff: curve(0s: 8kHz, 8s: 500hz) interp exp }`
  (`<effect>` = kind without `fx.`; `<kind>_2` for a second use). Continuous effect params: reverb size/damp/mix, delay feedback/mix, gain level, lowpass/highpass cutoff, saturate drive/mix.
- `part name on <instrument> [-> <bus>] { ... }`

## Units
`s ms b` (b = beats), `hz kHz`, `dB`, `st` (semitone = 100 cents), `c` (cents), `%`. Bare numbers in time positions are beats. A unit attaches to its number with no space: write `1b`, not `1 b`.

## Pitches
`C4`, `F#3`, `Bb2`, `A4+31c` (cents offset), `440hz`, `^7` (scale degree 7 of the tuning, from its tonic).

## Part statements
- `at <time>: <event> [vel 0..1]`
- `repeat <n> every <time> from <time>: <event> [vel x]`
- `<control>: <number>` or `<control>: curve(0s: -60dB, 4s: -12dB, 10s: -60dB) [interp linear|exp|step|smooth]`
  Controls: `gain` (dB, -120..12), `pan` (-1..1), `azimuth` (degrees, 0 = front, counter-clockwise), `elevation` (degrees) and `distance` (metres; both need `speakers`; elevation is ignored by horizontal layouts), or any numeric instrument parameter (`<instrument>.<param>` names it explicitly, e.g. a plugin's `distance`).
  These act continuously, even inside one long note/tone: subtractive cutoff/resonance, noise cutoff, fm index/ratio, granular grain/density/jitter/spread. Other params are sampled at each note onset.

## Events
- `seq [C4:1b, E4:0.5b, rest:1b, chord [C4, E4, G4]:2b, 440hz:500ms, theme]` — notes advance in time.
- `chord [C4, E4, G4]:2b` (at most 64 pitches)
- `tone 10s` or `tone 10s at 110hz` — a continuous sound gesture (no notes), good for noise/granular/drones.
- functions: `transpose(seq, 7st)`, `transpose(seq, -50c)`, `retrograde(seq)`, `invert(seq, E4)`, `augment(seq, 2)`, `concat(a, b, ...)`, `loop(seq, 4)`
- per-note parameters (data carried into the IR, not MIDI): `seq [C4:1b {articulation: staccato, dynamic: "mf"}]`; numbers, strings, words or number lists, no units (at most 32 per note; lists ≤ 256 numbers, text ≤ 256 bytes).

## v0.2: chance, functions, form
- `choose([a, b, c])` or `choose([a, b, c], [3, 1, 1])` picks one candidate (sequence, chord, pitch, interval...), reproducibly from `meta { seed: n }`: `seq [choose([C4, E4]):1b]`, `transpose(m, choose([5st, 7st]))`. A `let` is evaluated once; a `def` call each time.
- `def name(a, b) = <value>` — pure function; arithmetic `+ - * /`, comparisons `< <= > >= == !=`, `if c then x else y`. Recursion must reach a base case (max depth 64, 2000000 evaluation steps; every note copied counts as a step): `def ladder(s, n) = if n <= 1 then s else concat(s, ladder(transpose(s, 2st), n - 1))`.
- Sections: declare parts (they may hold only controls), then `section A length 8b { lead { at 0b: motif } bass { repeat 4 every 2b from 0b: seq [D2:2b] } }` (times relative to the section) and `form [A * 2, B, A]` (without `form`: each section once, in order).

## Instruments (standalone runtime, no MIDI involved)
- `synth.sine(attack, release)`
- `synth.additive(partials: [1, 0.5, ...], inharmonicity: 0..0.1, decay: 2s, attack, release)`
- `synth.subtractive(wave: "saw"|"square"|"triangle", cutoff: 1200hz, resonance: 0..0.95, attack, release)`
- `synth.fm(ratio: 1.4, index: 3, index_decay: 1s, attack, release)`
- `synth.noise(color: "white"|"pink"|"brown", cutoff: 3000hz, attack, release)`
- `synth.granular(source: "sine"|"noise"|"<asset id>", grain: 60ms, density: 40, jitter: 0..1, spread: 0..1, attack, release)`
- `synth.pluck(decay: 2s, brightness: 0..1, attack, release)` (Karplus–Strong)
- `sampler(asset: "<asset id>", root: 261.63hz)`
Effects: `fx.reverb(size, damp, mix)`, `fx.delay(time, feedback, mix)`, `fx.gain(level)`, `fx.lowpass(cutoff)`, `fx.highpass(cutoff)`, `fx.saturate(drive, mix)`.

## Example
```
piece "Example" {
  meta { seed: 1 }
  tempo 80
  tuning edo(12, a4: 440hz)
  let motif = seq [D4:1b, F4:1b, A4:2b]
  instrument bell = synth.additive(partials: [1, 0.4, 0.2], decay: 3s, release: 1s)
  instrument air = synth.noise(color: "pink", cutoff: 2500hz)
  bus room = fx.reverb(size: 0.8, mix: 0.35)
  part a on bell -> room {
    at 0b: motif vel 0.6
    at 4b: invert(motif, A4)
    pan: curve(0s: -0.6, 8s: 0.6)
  }
  part b on air -> room {
    at 0s: tone 8s
    gain: curve(0s: -60dB, 3s: -26dB, 8s: -60dB)
  }
}
```
