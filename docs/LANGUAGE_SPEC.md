# MusicaScript Language Specification — v0.1

Normative grammar: [`src/musicascript/lang/grammar.lark`](../src/musicascript/lang/grammar.lark) (Lark, LALR(1)).
Typed standard library: [`src/musicascript/lang/stdlib.py`](../src/musicascript/lang/stdlib.py).
Condensed guide used by AI agents: [`src/musicascript/agent/language_guide.md`](../src/musicascript/agent/language_guide.md).

## 1. Design goals

1. **Sound-first, not MIDI-first.** Notes, continuous sound gestures (`tone`), control curves, tuning and space are peers.
2. **Time is plural.** Metric time (`b`, beats under a tempo map), absolute time (`s`, `ms`) and free time (absolute positions with no meter) can be mixed in one piece.
3. **No tuning assumption.** 12-EDO is a library value (`edo(12)`), not a built-in. Any EDO, ratio set or cents set is first-class; pitches may be written as names, Hz, cents offsets or scale degrees.
4. **Declarative core, functional transforms.** A piece declares instruments, buses and parts; material is built with pure functions (`transpose`, `invert`, …). There is no general-purpose I/O, so programs written by an LLM cannot touch files or the network.
5. **Machine-checkable.** Every error has a stable code, a source location and a hint, returned as JSON to AI agents (`musica check --json`).

Influences studied (design ideas only, no code reused): SuperCollider (separation of language and server; unit generators), Csound (orchestra/score split), OpenMusic and Strasheela (constraint-based and functional composition), LilyPond and MEI (textual, structural notation). See `docs/RESEARCH.md`.

## 2. Lexical structure

- Comments: `// …` to end of line. Whitespace is insignificant.
- Strings: double-quoted, JSON escapes.
- Numbers: `12`, `-3.5`, `.25`.
- Quantities: number immediately followed by a unit: `s ms b hz Hz kHz dB db st c %`.
- Note names: `[A-G](bb|b|#|x)?-?[0-9]` e.g. `C4`, `F#3`, `Bb-1`; optional cents suffix `+31c` / `-14c`.
- Degree pitches: `^n` (0-based scale degree of the active tuning, from its tonic), with optional cents.

## 3. Program structure

```
piece "<title>" {
  meta { key: value, ... }        // seed: int makes stochastic devices reproducible
  tempo <bpm> [-> <bpm> over <beats>b]
  meter <n>/<d>
  tuning edo(n, a4: <hz>) | ratios([...], a4:, tonic:) | cents([...], a4:, tonic:)
  length <time>
  channels <1..16>
  speakers stereo | ring8          // optional loudspeaker layout (Music IR 0.3.0)
  let <name> = <expr>
  instrument <name> = <device>(<named args>)
  bus <name> = <fx>(...) | <fx>(...) ... [{ <effect>.<param>: <value> | curve(...) ... }]
  part <name> on <instrument> [-> <bus>] { <part items> }
}
```

Part items:
- `at <time>: <event> [vel <0..1>]`
- `repeat <n> every <time> from <time>: <event> [vel x]`
- `<control>: <value>` or `<control>: curve(<time>: <value>, ...) [interp linear|exp|step|smooth]`

Events/expressions:
- `seq [item, ...]` where item = `<pitch>:<dur>` | `rest:<dur>` | `chord [<pitch>, ...]:<dur>` | `<name>` | `<call>`
- `chord [...]:<dur>`
- `tone <dur> [at <pitch>]` — a continuous sound gesture; compiles to a `synth` event, not a note.
- `audio(...)` — playback of a registered audio asset (see Audio material); compiles to an `audio` event.
- Calls: `transpose(s, 7st|-31c)`, `retrograde(s)`, `invert(s, <axis pitch>)`, `augment(s, k)`, `concat(a, b, ...)`, `loop(s, n)`.

## 4. Semantics

### Time
A tempo map converts beats to seconds: constant tempo, or a linear tempo ramp over N beats followed by constant tempo (closed form, `TempoMap`). Durations in beats are measured *at the position where they occur* (so ramps lengthen/shorten notes correctly). Sequences advance a cursor; a seq may mix beat and second durations.

### Pitch and tuning
`frequency(name, cents, tuning)` (in `musicascript.tuning`) is the only place where note names become frequencies:
- `edo(n)`: the 12 spelled names map to the nearest step of n-EDO relative to `a4`. A name exactly halfway between two steps (e.g. `D#4` in 19-EDO) takes the upper step, so the same spelling is always exactly an octave apart in adjacent octaves.
- `ratios` / `cents`: one octave starting at C (step 0 = 1/1 or 0 c). Note names require 12 steps; other sizes use `^n`.
Transformations operate on frequency (`transpose` multiplies by 2^(cents/1200); `invert` reflects geometrically around the axis), so they are tuning-neutral.

### Devices and types
Every built-in device has a typed signature (`stdlib.DEVICES`): parameter type (`time hz db num str list`), range and choices. Arguments must be named. Unknown devices, unknown parameters, wrong units and out-of-range values are compile errors. `plugin.*` devices are typed by the local Asset Registry from parameters the real plugin reported (never invented).

### Controls
A control is a constant or a `curve(<time>: <value>, ...) [interp linear|exp|step|smooth]` over absolute piece time.
Values use the parameter's unit (`dB`, `hz`/`kHz`, `s`/`ms`/`b`, or a number; `%` = /100 for plain numbers). A value in
beats is a duration measured from the start of the piece under the tempo map, as for device arguments.

**Part controls** (`<name>: ...` inside `part`): `gain` (dB), `pan` (−1..1, stereo) and `azimuth` (degrees) exist on
every part; `elevation` (degrees, −90..90) and `distance` (metres, 0..1000) exist when a layout is declared (see
Space). Any numeric parameter of the part's instrument may also be controlled by its
bare name (`cutoff: curve(...)`). Parameters marked `continuous` in `stdlib.DEVICES` act **while the sound plays**,
including inside one long note or `tone`; the others (`attack`, `release`, `decay`, …) are sampled at each note
onset and the compiler emits warning MS285.

**Bus controls** (body of a `bus` declaration) target an effect parameter as `<effect>.<param>`:

```
bus space = fx.reverb(size: 0.85, mix: 0) | fx.lowpass() | fx.lowpass() {
  reverb.mix: curve(0s: 0, 16s: 0.7) interp smooth
  lowpass_2.cutoff: curve(0s: 12kHz, 16s: 900hz) interp exp
}
```

`<effect>` is the effect kind without `fx.` when that kind occurs once in the chain, or `<kind>_<n>` for its n-th
occurrence (1-based; always accepted). Only `continuous` effect parameters can be controlled (others: MS287).
`plugin.*` effects cannot be targeted yet: their parameters are typed by the local Asset Registry, never invented.

Continuous parameters in v0.1 (same set in `stdlib.DEVICES` and `runtime.standalone.renderer.CONTINUOUS_PARAMS`, checked by a test):

| Device | Parameters | Standalone evaluation |
|---|---|---|
| `synth.subtractive` | `cutoff`, `resonance` | filter coefficients per 32-sample block |
| `synth.noise` | `cutoff` | filter coefficients per 32-sample block |
| `synth.fm` | `index`, `ratio` | per sample (`ratio` is phase-integrated) |
| `synth.granular` | `density` | per sample (inhomogeneous Poisson grain onsets by thinning) |
| `synth.granular` | `grain`, `jitter`, `spread` | read at each grain onset |
| `fx.reverb` | `mix`, `size` | per sample (`size` = comb feedback) |
| `fx.reverb` | `damp` | coefficients per 32-sample block |
| `fx.delay` | `feedback`, `mix` | per sample (`time` is fixed) |
| `fx.gain` | `level` | per sample |
| `fx.lowpass`, `fx.highpass` | `cutoff` | coefficients per 32-sample block |
| `fx.saturate` | `drive`, `mix` | per sample |

Why two rates: curves for values that enter sample-wise arithmetic (gains, mixes, FM index, comb feedback) are
rendered per sample with vectorised numpy and applied per sample. The coefficients of a recursive (IIR) filter cannot
change every sample without a per-sample Python loop, so they are recomputed once per 32-sample block (1.5 kHz control
rate at 48 kHz, 0.67 ms) from the curve value at the block centre; those curves are evaluated at block centres only
(no full-length array). Runs of identical coefficients are filtered in one `lfilter` call. At a coefficient change the
biquad state is carried through the equivalent TPT state-variable filter (its two integrator states are kept and
re-expressed in the new coefficients), which stays well-behaved under modulation: a cutoff step overshoots the louder
static filter by at most 0.9 dB, and 20 Hz ↔ 20 kHz jumps every 10 ms at resonance 0.95 peak at 1.31 vs 1.24 static
(tested). The reverb's one-pole damping rebuilds its state from past input/output. A curve that is constant over the
span renders exactly like the static parameter (tested for every continuous instrument parameter).

### Space

`speakers <layout>` declares a loudspeaker layout; `channels` must equal its speaker count (MS205):

| Layout | Channels | Speaker azimuths (channel order) |
|---|---|---|
| `stereo` | 2 | +30°, −30° (L, R) |
| `ring8` | 8 | 0°, 45°, …, 315° (channel k at k·45°) |

Azimuth is in degrees, 0 = front, positive = counter-clockwise (to the listener's left). With a layout, a part's
spatial trajectory is the three controls `azimuth`, `elevation` and `distance`; each is a constant or a `curve`,
like any other control. `pan` is not allowed with a layout, and `elevation`/`distance` are not allowed without one
(MS206, reported at the control). The layouts are horizontal, so `elevation` draws warning MS207: it is kept in the
IR but does not change the standalone render.

`<instrument>.<param>: ...` (the part's own instrument name, a dot, a parameter) always addresses the instrument
parameter. It is how a plugin parameter keyed `distance` or `elevation` is automated, since the bare names mean the
trajectory; for other parameters it is equivalent to the bare name.

Plugin bus effects accept 1- or 2-channel pieces only (MS208 for more channels). Without `speakers` the v0.1 behaviour is unchanged: `pan` for stereo, and for `channels > 2` an `azimuth`
crossfade over `channels` equally spaced speakers.

```
channels 8
speakers ring8
part orbit on drone {
  at 0s: tone 7s at A2
  azimuth: curve(0s: 0, 8s: 360)       // one turn, counter-clockwise
  distance: curve(0s: 1, 8s: 4)        // recedes: -12 dB at 4 m
}
```

The standalone runtime pans by pairwise 2-D VBAP with constant power and attenuates by the inverse-distance law
(unity within 1 m); in a gap of 180° or more (behind a stereo pair) a moving source crossfades between the gap's
edge speakers over 30° around the middle of the gap. Granular voices with stereo `spread` are folded to mono before
panning when a layout is declared (details: MUSIC_IR_SPEC "Spatial").

### Audio material

`audio(...)` is an event (after `at <time>:` or `repeat ...:`, or through a `let` name) that plays a registered
audio asset (Music IR 0.4.0 `AudioEvent`). The asset is a registry id, never a path (MS291); without one, the part's
`sampler` asset is used. Parts with a `plugin.*` instrument cannot hold audio events (MS294).

```
instrument kit = sampler(asset: "audio_0123456789abcdef0123")
part beat on kit {
  at 0b: audio(onset: 2, dur: 1b)                          // 3rd onset slice of the whole file
  at 1b: audio(slice: 1, of: 8, dur: 1b, reverse: true)    // 2nd of 8 equal slices, backwards
  at 2b: audio(offset: 1.2s, length: 0.5s, stretch: 1.5, pitch: 1.75)   // 7/4 up, 1.5x longer
  at 4b: audio("audio_00000000000000000042", length: 0.4s, loop: true, xfade: 30ms, dur: 4b)
}
```

| Argument | Value | Meaning |
|---|---|---|
| (first) / `asset:` | string | registry id (`musica assets list --kind audio`) |
| `dur:` | s, ms, b | sounding duration in the piece (beats measured at the event). May be omitted only with `length:` and no slicing or looping: then `length × stretch / rate` |
| `offset:`, `length:` | s, ms | region of the asset (asset time; beats are rejected) |
| `onset: n` | integer | n-th onset slice of the region (0-based; detected when rendering) |
| `slice: n` + `of: k` / `cuts: [t, ...]` | integer | n-th of k equal slices / slices between cut times (s or ms from the region start) |
| `reverse:`, `loop:` | `true` / `false` | play backwards / repeat until `dur` |
| `xfade:` | s, ms | loop crossfade (default 10 ms) |
| `stretch:` | number 1/16..16 | duration factor, pitch kept |
| `pitch:` | `c`, `st` or a ratio | pitch shift, duration kept: `350c`, `-2st`, `1.5` (= 701.955 c); ±4800 c. A bare number is always a frequency ratio: `pitch: 2` is an octave, not 2 semitones (warning MS297 for bare whole numbers ≥ 2) |
| `rate:` | number 1/16..16 | varispeed (pitch and speed together) |
| `gain:` | dB | −120..24 |
| `fade_in:`, `fade_out:` | s, ms | edge fades (default 2 ms) |
| `fade:` | `equal_power` / `linear` | fade and loop-crossfade shape |
| `vel` | 0..1 | as for notes (amplitude factor) |

Overlap two events with a matching fade-out / fade-in to crossfade them (`linear` for the same recording,
`equal_power` for unrelated material). `rate × pitch ratio` must stay in 1/16..16. Algorithms, measured accuracy and
artefacts: MUSIC_IR_SPEC "Audio material".

## 5. Limits (enforced by the compiler)

| Limit | Value |
|---|---|
| Source size | 256 KB |
| Events after expansion | 50 000 |
| Piece length, and end time of every event | 1200 s |
| `repeat` / `loop` count | 2 000 |
| `let` reference depth | 32 (catches recursion) |
| Effects / controls per bus | 16 / 64 (also enforced by the standalone runtime) |
| Channels | 1–16 |

## 6. Diagnostics

| Code | Meaning |
|---|---|
| MS001 | source too large |
| MS100 | syntax error (with expected tokens) |
| MS201–204 | duplicate / unknown declarations, bad channel count |
| MS205 | unknown speaker layout, or `channels` differs from its speaker count |
| MS206 | `elevation`/`distance` without `speakers`, or `pan` with `speakers` |
| MS207 | (warning) `elevation` on a horizontal layout does not change the standalone render |
| MS208 | plugin bus effect in a piece with more than 2 channels |
| MS210–211 | tuning / tempo errors |
| MS220–226 | device kind / parameter / type / range errors |
| MS230–231 | time unit errors |
| MS240–242 | pitch errors |
| MS250–251 | unknown names / wrong expression kind |
| MS260–264 | function call errors |
| MS270–271 | velocity / duration errors |
| MS280–284 | control errors (unknown/non-numeric target, interpolation, value/unit, order, range) |
| MS285 | (warning) instrument parameter is sampled at note onset only |
| MS286 | bus control names no effect of that bus, or an ambiguous one (use `<kind>_<n>`) |
| MS287 | effect parameter cannot be controlled continuously |
| MS288 | the same target is controlled twice |
| MS290 | `audio()` argument errors (unknown / duplicate argument, type, unit, range, used inside a sequence) |
| MS291 | `audio()` asset missing or not a registry id (paths are rejected) |
| MS292 | `audio()` slicing arguments inconsistent (`onset` / `slice` + `of` / `cuts`) |
| MS293 | `audio()` duration unknown at compile time (add `dur:`) |
| MS294 | `audio()` on a part with a `plugin.*` instrument |
| MS296 | (warning) `audio()` fade longer than half of `dur`, or loop `xfade` longer than half the looped material: shortened at render time |
| MS297 | (warning) `audio()` `pitch:` given as a bare whole number ≥ 2: read as a frequency ratio |
| MS301 | (warning) material longer than declared length |
| MS302 | no sound events |
| MS901–904 | resource limits (events, piece length, nesting, event end > 1200 s) |
| MS905 | bus has more than 16 effects or 64 controls |

## 7. Tooling

`musica check | compile | render | analyze | fmt | compose` (see `README.md`). The formatter is idempotent and semantics-preserving (tested).
