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
- Calls: `transpose(s, 7st|-31c)`, `retrograde(s)`, `invert(s, <axis pitch>)`, `augment(s, k)`, `concat(a, b, ...)`, `loop(s, n)`.

## 4. Semantics

### Time
A tempo map converts beats to seconds: constant tempo, or a linear tempo ramp over N beats followed by constant tempo (closed form, `TempoMap`). Durations in beats are measured *at the position where they occur* (so ramps lengthen/shorten notes correctly). Sequences advance a cursor; a seq may mix beat and second durations.

### Pitch and tuning
`frequency(name, cents, tuning)` (in `musicascript.tuning`) is the only place where note names become frequencies:
- `edo(n)`: the 12 spelled names map to the nearest step of n-EDO relative to `a4`.
- `ratios` / `cents`: one octave starting at C (step 0 = 1/1 or 0 c). Note names require 12 steps; other sizes use `^n`.
Transformations operate on frequency (`transpose` multiplies by 2^(cents/1200); `invert` reflects geometrically around the axis), so they are tuning-neutral.

### Devices and types
Every built-in device has a typed signature (`stdlib.DEVICES`): parameter type (`time hz db num str list`), range and choices. Arguments must be named. Unknown devices, unknown parameters, wrong units and out-of-range values are compile errors. `plugin.*` devices are typed by the local Asset Registry from parameters the real plugin reported (never invented).

### Controls
A control is a constant or a `curve(<time>: <value>, ...) [interp linear|exp|step|smooth]` over absolute piece time.
Values use the parameter's unit (`dB`, `hz`/`kHz`, `s`/`ms`, or a number; `%` = /100 for plain numbers).

**Part controls** (`<name>: ...` inside `part`): `gain` (dB), `pan` (−1..1, stereo) and `azimuth` (degrees, ring of
`channels` speakers) exist on every part. Any numeric parameter of the part's instrument may also be controlled by its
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

Why two rates: curves are always rendered per sample with vectorised numpy. Values that enter sample-wise arithmetic
(gains, mixes, FM index, comb feedback) are applied per sample at no extra cost. The coefficients of a recursive (IIR)
filter cannot change every sample without a per-sample Python loop, so they are recomputed once per 32-sample block
(1.5 kHz control rate at 48 kHz, 0.67 ms) from the curve value at the block centre, with the filter state carried
across blocks; runs of identical coefficients are filtered in one call. A constant curve renders identically to the
static parameter (tested).

## 5. Limits (enforced by the compiler)

| Limit | Value |
|---|---|
| Source size | 256 KB |
| Events after expansion | 50 000 |
| Piece length, and end time of every event | 1200 s |
| `repeat` / `loop` count | 2 000 |
| `let` reference depth | 32 (catches recursion) |
| Channels | 1–16 |

## 6. Diagnostics

| Code | Meaning |
|---|---|
| MS001 | source too large |
| MS100 | syntax error (with expected tokens) |
| MS201–204 | duplicate / unknown declarations, bad channel count |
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
| MS301 | (warning) material longer than declared length |
| MS302 | no sound events |
| MS901–904 | resource limits (events, piece length, nesting, event end > 1200 s) |

## 7. Tooling

`musica check | compile | render | analyze | fmt | compose` (see `README.md`). The formatter is idempotent and semantics-preserving (tested).
