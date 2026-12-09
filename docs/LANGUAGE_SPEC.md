# MusicaScript Language Specification — v0.2

Normative grammar: [`src/musicascript/lang/grammar.lark`](../src/musicascript/lang/grammar.lark) (Lark, LALR(1)).
Typed standard library: [`src/musicascript/lang/stdlib.py`](../src/musicascript/lang/stdlib.py).
Condensed guide used by AI agents: [`src/musicascript/agent/language_guide.md`](../src/musicascript/agent/language_guide.md).

v0.2 adds sections and form, seeded `choose`, pure `def` functions with arithmetic and conditionals, and per-note
parameter maps (§3, §4); it emits Music IR schema 0.6.0. Every v0.1 program is a v0.2 program with the same
music (the v0.1 test-suite and examples compile unchanged; only the IR version and new empty fields differ).

## 1. Design goals

1. **Sound-first, not MIDI-first.** Notes, continuous sound gestures (`tone`), control curves, tuning and space are peers.
2. **Time is plural.** Metric time (`b`, beats under a tempo map), absolute time (`s`, `ms`) and free time (absolute positions with no meter) can be mixed in one piece.
3. **No tuning assumption.** 12-EDO is a library value (`edo(12)`), not a built-in. Any EDO, ratio set or cents set is first-class; pitches may be written as names, Hz, cents offsets or scale degrees.
4. **Declarative core, functional transforms.** A piece declares instruments, buses and parts; material is built with pure functions (`transpose`, `invert`, …). There is no general-purpose I/O, so programs written by an LLM cannot touch files or the network.
5. **Machine-checkable.** Every error has a stable code, a source location and a hint, returned as JSON to AI agents (`musica check --json`).

Influences studied (design ideas only, no code reused): SuperCollider (separation of language and server; unit generators), Csound (orchestra/score split), OpenMusic and Strasheela (constraint-based and functional composition), LilyPond and MEI (textual, structural notation). See `docs/RESEARCH.md`.

## 2. Lexical structure

- Comments: `// …` to end of line. Whitespace is insignificant.
- Strings: double-quoted, JSON escapes: `\"` `\\` `\/` `\b` `\f` `\n` `\r` `\t` and `\uXXXX` (four hex
  digits; a UTF-16 surrogate pair such as `\ud834\udd1e` gives one character). Any other escape (`\x41`, `\q`, `\0`,
  ...) and an unpaired surrogate are errors (MS003). Every other character, non-ASCII text included (`"é"`,
  `"武満"`), is kept exactly as written and counts as itself, e.g. towards the UTF-8 byte limit of a per-note string
  (#108; earlier parsers decoded the UTF-8 bytes of non-ASCII text a second time, so `"é"` became `"Ã©"`).
  The `piece` title is a string literal like any other: its escapes are decoded and the same MS003 errors apply
  (#120; earlier parsers kept it as written between its quotes, escapes undecoded).
- Numbers: `12`, `-3.5`, `.25`.
- Quantities: number immediately followed by a unit: `s ms b hz Hz kHz dB db st c %`. No whitespace is allowed
  between them: `1b` is a quantity, `1 b` is the number `1` followed by the name `b` (so `meta { seed: 7 s: 1 }`
  has the keys `seed` and `s`, #63). Earlier parsers also accepted `1 b`; such sources now fail with MS100 and a
  hint `write 1b, not 1 b` instead of being read differently.
- Note names: `[A-G](bb|b|#|x)?-?[0-9]` e.g. `C4`, `F#3`, `Bb-1`; optional cents suffix `+31c` / `-14c`.
- Degree pitches: `^n` (0-based scale degree of the active tuning, from its tonic), with optional cents.
- Operators (v0.2): `+ - * /`, `< <= > >= == !=`, `( )`; `*` also in `form [A * 2]`.
- Keywords: `piece meta tempo over meter tuning length channels speakers let instrument bus part on at repeat
  every from vel curve interp seq rest chord tone` and (v0.2) `def section form if then else`. The lexer is
  contextual (Lark): a keyword is only recognised where the grammar allows it, so e.g. `let form = ...` still names a
  `let`; avoid keywords as names anyway, since `if` cannot be referenced where a value may start with `if`.

## 3. Program structure

```
piece "<title>" {
  meta { key: value, ... }        // seed: int makes stochastic devices reproducible
                                  // a list holds only numbers or only strings/names; other values/items (MS214)
  tempo <bpm> [-> <bpm> over <beats>b]
  meter <n>/<d>
  tuning edo(n, a4: <hz>) | ratios([...], a4:, tonic:) | cents([...], a4:, tonic:)
  length <time>
  channels <1..16>
  speakers stereo | ring8          // optional loudspeaker layout (Music IR 0.3.0)
  let <name> = <expr>               // binds a sequence; for numbers use def <name>() = <value>
  instrument <name> = <device>(<named args>)
  bus <name> = <fx>(...) | <fx>(...) ... [{ <effect>.<param>: <value> | curve(...) ... }]
  part <name> on <instrument> [-> <bus>] { <part items> }
  def <name>(<param>, ...) = <value>                               // v0.2 pure function
  section <name> [length <time>] { <part> { <at|repeat> ... } ... }  // v0.2
  form [<section> [* <n>], ...]                                      // v0.2
}
```

Part items:
- `at <time>: <event> [vel <0..1>]`
- `repeat <n> every <time> from <time>: <event> [vel x]`
- `<control>: <value>` or `<control>: curve(<time>: <value>, ...) [interp linear|exp|step|smooth]`
- An event may not start before 0s, the start of the piece: `at -1s` in a part, `repeat ... from -1b`, or a `repeat`
  whose negative `every` steps below 0s is an error (MS232, reported once per source location even when a `form`
  plays its section many times), as is a position or curve-point time too large to be a finite number of seconds.
  Inside a section a negative position is a pickup before the instance start and is valid while the event still
  starts at or after 0s.

`meter <n>/<d>`: both numbers must be whole numbers in 1..255 (MS215, #137; `meter 0/4`, `-3/4`, `3.5/4` and
`256/4` are errors, and `3.5/4` is no longer truncated to 3/4). 255 is the largest count a MIDI time signature can
hold (one byte). The unit need **not** be a power of two: the meter is a notational label (time is beats under the
tempo map, §4), and irrational meters such as `4/3` exist in notated music. Exports that cannot write such a meter say
so instead of rejecting the piece: MusicXML / MEI use 4/4 as a notational frame and warn, MIDI omits the time
signature and warns. Every meter in the repository's examples, demos and tests (2/4, 3/4, 4/4, 6/8, 7/8) passes
this rule.

Events/expressions:
- `seq [item, ...]` where item = `<pitch>:<dur> [{params}]` | `rest:<dur>` | `chord [<pitch>, ...]:<dur> [{params}]` | `<name>` | `<call>`
- `chord [...]:<dur> [{params}]` — `{params}` = `{<name>: <value>, ...}` per-note parameters (v0.2)
- `tone <dur> [at <pitch>]` — a continuous sound gesture; compiles to a `synth` event, not a note. An `at` that is
  followed by `<time> :` always starts the next `at` statement, so a pitchless `tone 1s` may be directly followed by
  `at 2s: ...` (#60; in the grammar this statement keyword is the terminal `_AT`, reported as `AT`).
- `audio(...)` — playback of a registered audio asset (see Audio material); compiles to an `audio` event.
- Calls: `transpose(s, 7st|-31c)`, `retrograde(s)`, `invert(s, <axis pitch>)`, `augment(s, k)`, `concat(a, b, ...)`, `loop(s, n)`,
  `choose([a, b, ...] [, [weights]])` (v0.2) and calls of `def` functions (v0.2).
- Values (v0.2) additionally: arithmetic, comparisons, `if … then … else …`, `( … )` (see §4).

## 4. Semantics

### Time
A tempo map converts beats to seconds: constant tempo, or a linear tempo ramp over N beats followed by constant tempo (closed form, `TempoMap`). Durations in beats are measured *at the position where they occur* (so ramps lengthen/shorten notes correctly). Sequences advance a cursor; a seq may mix beat and second durations.

### Pitch and tuning
`frequency(name, cents, tuning)` (in `musicascript.tuning`) is the only place where note names become frequencies:
- `edo(n)`: the 12 spelled names map to the nearest step of n-EDO relative to `a4`. A name exactly halfway between two steps (e.g. `D#4` in 19-EDO) takes the upper step, so the same spelling is always exactly an octave apart in adjacent octaves.
- `ratios` / `cents`: one octave starting at C (step 0 = 1/1 or 0 c). Note names require 12 steps; other sizes use `^n`.
Transformations operate on frequency (`transpose` multiplies by 2^(cents/1200); `invert` reflects geometrically around the axis), so they are tuning-neutral.
Every sounding pitch must lie in 0.001 Hz ≤ f < 24000 Hz; this holds for Hz literals (`0.001hz` and `0.5hz` are allowed, `0.0009hz`, `0hz` and `24000hz` are not) and for pitches produced by names, degrees, `transpose` and `invert` alike. Pitches outside it, including ones whose computation overflows a float (e.g. `cents([0, 1300000])` or `C4+1000...0c`), are MS240 errors (MS210 for a `tonic:` that overflows), not crashes; the message names the bounds: `must be >= 0.001 and < 24000 Hz`.
The upper bound is the exclusive upper bound of Music IR `freq`. The lower bound (#144) is a practical engineering floor, not a claim about hearing: one period of 0.001 Hz (1000 s) still fits in the longest piece the compiler produces (1200 s, see §5 Limits), whereas below 1/1200 Hz (about 0.00083 Hz) no piece can hold even one cycle; 0.001 is the round value just above that. It also keeps denormal floats (e.g. a 320-digit `0.000…05hz`) out of the IR, and so out of the exporters' pitch and octave arithmetic. Music IR itself still accepts any `0 < freq < 24000` (see MUSIC_IR_SPEC "Events"), so IR from other producers may carry lower frequencies. The floor applies only to pitches; `hz` device arguments keep their own ranges (MS226).
The `invert` axis is written like any pitch: a note, `^n` or Hz (`invert(s, 440hz)`). A Hz axis is a Hz literal and has the literal bounds (MS240 outside 0.001 Hz ≤ f < 24000 Hz), even though the axis never sounds. Nothing is lost by this: the reflection of f is axis²/f, so for any f in the range an axis below 0.001 Hz gives a result below 0.001 Hz and an axis of 24000 Hz or more gives one above 24000 Hz; the error then points at the axis instead of at every resulting note. Note and degree axes are not range-checked themselves (e.g. `invert(transpose(seq [C0:1b], -40000c), C0-20000c)` compiles); only the reflected pitches are, as usual.
The tuning reference `a4:` must be written in Hz, and `tonic:` in Hz or as a note name; any other value (a bare number such as `a4: 432` or `tonic: 261`, a note for `a4:`, an interval such as `7st`, a degree, a string, a name) is MS210 (`a4 expects a frequency in hz, got a bare number (432)`, `tonic expects a frequency in hz or a note name, …`) instead of silently using 440 Hz or C4 (#160). Both references must be finite and at least 0.001 Hz (MS210, e.g. `tonic must be >= 0.001 Hz, got 0 Hz`); this keeps zero, negative and denormal values out of IR `Tuning`, whose `reference_hz` and `tonic_hz` must be > 0. They have no upper bound, because a reference need not sound itself: `tonic: 30000hz` is valid, and only the pitches built from it (`^-24` = 7500 Hz) are checked as pitches. The "write the unit" hint for a bare number is given only when the number is at least 0.001, so it never suggests a reference that is itself MS210 (#165). A keyword given twice in a tuning call (`edo(12, a4: 432hz, a4: 440hz)`) is MS210 too (`edo() argument 'a4' given twice`) instead of silently keeping the last value; so is a repeated keyword in any other call, in that call's own code: a device (MS222), `choose` (MS265), a built-in function or a `def` (MS260), `audio()` (MS290) and per-note parameters (MS272).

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
trajectory; for other parameters it is equivalent to the bare name. The mixer controls `gain`, `pan` and `azimuth`
are not instrument parameters, so `<instrument>.gain|pan|azimuth` is error MS280 (write the bare name). On a plugin
instrument `component` is a plugin host setting (it picks the AU component / VST3 sub-plugin in the instrument
declaration), so `component: ...` and `<instrument>.component: ...` are MS280 as well. A plugin parameter that
reports one of these reserved names is keyed with a suffix, which the dotted form does address: usually `gain_2`,
but the suffix depends on the order in which the plugin reports its parameters (`gain_3` if a parameter keyed
`gain_2` comes first). `musica plugins params <id> --role instrument` lists the exact keys; add
`--component <name>` when the declaration sets `component` (without `--role` the command reports effect parameters).

Plugin bus effects accept 1- or 2-channel pieces only: a plugin bus effect in any piece with more than 2 channels is
error MS208, also without `speakers`. Before language 0.3.0 (#51, which introduced Music IR 0.3.0) such a piece
compiled and failed only at render time. Without `speakers` the v0.1 behaviour is unchanged: `pan` for stereo, and
for `channels > 2` an `azimuth` crossfade over `channels` equally spaced speakers.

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

### Values, arithmetic and conditionals (v0.2)

Wherever a value is expected (function arguments, `def` bodies, `choose` lists, per-note parameters) these are
also allowed, with the usual precedence (`* /` over `+ -` over comparisons; parentheses group):

| Form | Meaning |
|---|---|
| `a + b`, `a - b`, `a * b`, `a / b` | numbers; or quantities of **one** unit: `2b + 1b`, `4st / 2`, `3 * 100c`, `4b / 2b` (= 2, a number). Mixed units (`2st + 1c`), division by zero and non-finite results are errors (MS252). |
| `a < b`, `<=`, `>`, `>=`, `==`, `!=` | numbers, or quantities of one unit; `==`/`!=` also compare strings. The result is the number 1 or 0. |
| `if c then a else b` | `c` must evaluate to a number; non-zero picks `a`. Only the chosen branch is evaluated. `else` is required. |

`C4 -14c` and `C4-14c` stay C4 lowered by 14 cents (a cents suffix, as in v0.1); pitches themselves take no
arithmetic (transpose them instead). For names and numbers, `n - 1` and `n-1` both subtract. Pitch positions (`<pitch>:<dur>`, `chord [...]`, `tone ... at`) also
accept a name (e.g. a `def` parameter) or a call (e.g. `choose([C4, E4]):1b`); degree pitches `^n` and `chord [...]:<dur>`
are values (they can be `choose` candidates and arguments).

### Sections and form (v0.2)

```
part lead on bell -> room { pan: -0.3 }       // a part may now have only controls
section A length 8b {                          // length is optional
  lead { at 0b: motif  at 4b: answer }         // only at / repeat inside; times relative to the section
}
section B { lead { repeat 4 every 1b from 0b: seq [C4:1b] } }
form [A * 2, B, A]                             // order and repetition; without form: each section once, in order
```

- A section groups material for already declared parts (`<part> { at ... repeat ... }`; unknown part: MS311). Controls
  (`gain`, curves, …) stay in the `part` declaration and cover the whole piece.
- `form [X, Y * n, ...]` plays sections back to back from time 0; `* n` repeats (a whole number 1..2000, MS263; at most
  2000 section instances in all). Unknown names: MS310. A second `form` is an error (MS201). Without `form`, sections play once each in
  declaration order. A part's own `at`/`repeat` statements stay at absolute times and are merged with the form.
- Each instance starts where the previous one ends. Its span is `length` (a duration measured where the instance starts,
  so `b` follows tempo ramps), or, without `length`, the end of its last sound. Material sounding past `length` is
  kept and overlaps the next section (warning MS312, once per section). A section with neither material nor length is
  an error (MS313).
- Inside a section, a position in `b` counts beats from the beat at which the instance starts; `s`/`ms` are seconds
  from its start. Negative positions reach back before the instance start (a pickup); only an event that would start
  before 0s is an error (MS232).
- Every instance is evaluated anew, so `choose` inside a repeated section can differ per repeat.
- The compiler records every instance in Music IR `form` (`{name, start, end, occurrence}`, schema 0.5.0); the events
  themselves are in the parts' tracks.

### Stochastic choice (v0.2)

`choose([a, b, c])` picks one candidate uniformly; `choose([a, b, c], [3, 2, 1])` or `choose([...], weights: [...])`
picks with the given non-negative weights (positive sum; a weight 0 is never picked). Candidates are any values:
sequences, names, chords, pitches (`choose([C4, ^3]):1b`), intervals (`transpose(m, choose([5st, 7st]))`), numbers.
Only the picked candidate is evaluated. Errors: MS265.

Reproducibility: draw *k* of the *n*-th `choose` call in the source (counted in source order) is
`SHA-256("musicascript/choose|<seed>|<n>|<k>")` read as a fraction in [0, 1). The seed is the `--seed` compile option
(`musica check|compile|render --seed N`, `compile_source(src, seed=N)`) if given, else `meta { seed: N }`, else 0; it
must be an integer 0..2^53−1 (MS212; source numbers are floats, so larger integers would not be read exactly) and is written to the IR's `seed`. Consequences (tested):
- same source + same seed → byte-identical Music IR; a different seed generally gives different choices;
- reformatting (`musica fmt`) never changes the choices, and adding or removing a `choose` call only renumbers the calls
  after it;
- there is no hidden global random state, clock or entropy source.

Evaluation order (which decides *k*): parts in declaration order, then the form; statements in order; `repeat`
iterations in order. A `let` is evaluated once, at its first use, so `let m = seq [choose([C4, D4]):1b]` is the same
everywhere; a `def` call evaluates its body on every call.

### User functions (v0.2)

```
def ladder(s, n, step) = if n <= 1 then s else concat(s, ladder(transpose(s, step), n - 1, step))
def hit(p, level) = seq [p:0.25b {dynamic: level}, rest:0.25b]
part a on bell { at 0b: ladder(seq [C4:1b], 4, 2st)  at 8b: hit(choose([C4, E4]), 0.5 + 0.25) }
```

- `def <name>(<params>) = <value>` declares a pure function at piece level. Its body sees only its parameters, the
  piece's `let`s and the other `def`s (lexical scope; a caller's parameters are not visible). Recursion, including
  mutual recursion, is allowed.
- Arguments are evaluated once, before the call (by value), positionally or by parameter name; wrong arity or unknown
  names: MS260. A `def` may return a sequence, a number, a quantity or a pitch. A body is checked when it is called.
- Purity: the language has no I/O, no host-code execution, no file, network, clock or environment access; built-in and
  user functions only compute values. `def` names may not shadow built-ins (MS266) or other `def`/`let` names (MS201).
- Termination is guaranteed by counted limits (§5), never by wall-clock time, so a program compiles identically on every
  machine: recursion depth (MS906), evaluation steps per compilation (MS907) and expression nesting (MS903). Hitting
  one stops the compilation with that diagnostic. A step is one evaluated expression node **or one unit of note data
  created or copied** by a sequence operation (a `let` reference, `seq`, `transpose`, `loop`, `concat`, …): a note
  costs 1, plus 1 per extra chord member, plus the size of its per-note parameters (1 per number or list element,
  1 per 16 bytes of text). Writing per-note parameters to IR events is charged the same way. So the budget bounds
  the real work even when a few calls move very large sequences.

### Per-note parameters (v0.2)

A note or chord may carry a parameter map: `C4:1b {articulation: staccato, dynamic: "mf", bright: 0.3}`,
`chord [C4, E4]:2b {roll: 1}`. Values are numbers, strings, bare words (stored as strings) or lists of numbers,
computed with the usual expressions (a `def` parameter works). Quantities with units, duplicate names and more than 32
entries are errors (MS272), and so is a parameter name longer than 64 characters (MS213: the name is a key of the
`params` of every event that carries it). The map is copied to every note of a chord and survives `transpose`, `invert`,
`retrograde`, `augment`, `loop` and `concat`.

Parameters are carried into Music IR `NoteEvent.params` (or `SynthEvent.params` on an unpitched instrument) as data.
No name is reserved and none maps to MIDI; a runtime uses names it understands. The standalone runtime currently
interprets none of them, so they do not change its audio; `vel` remains the way to set loudness.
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
| Expression nesting (incl. calls) | 400 (MS903; deeper sources are refused by the parser, also MS903) |
| `def` recursion depth | 64 nested calls (MS906) |
| Evaluation steps per compilation (nodes + notes copied) | 2 000 000 (MS907) |
| `def` parameters | 16 |
| `choose` candidates | 256 |
| Per-note parameters per note | 32 (MS272) |
| Per-note parameter name length | 64 characters (MS213; the name is copied into the `params` of every event that carries it, so it is capped like a section name, MS209) |
| Per-note parameter value size | lists ≤ 256 numbers, strings/words ≤ 256 UTF-8 bytes (MS272) |
| Per-note parameter size in the whole IR | 200 000 units (numbers + list elements + text/16 bytes) (MS272) |
| Pitches per chord | 64 (MS908) |
| Section instances played by the form | 2 000 (each `* n` ≤ 2 000) |
| Section, part, instrument and bus name length | 64 characters (MS209; a section name is copied into every `form` instance of the IR, and part, instrument and bus names become IR ids, which the schema caps at 64 characters since a track id is also its stem's file name, #187). `let` and `def` names are not capped: the IR does not copy them, so the 256 KB source limit already bounds them. Diagnostics shorten every long name they echo (below) |
| `audio()` `cuts:` entries in the whole IR | 200 000 (MS298; one list holds at most 4 095, and it is copied into every event that uses it) |
| Effects / controls per bus | 16 / 64 (also enforced by the standalone runtime) |
| Channels | 1–16 |

Every limit is a count, not a time budget: a time budget would make the same program compile on one machine and
fail on another, breaking reproducibility. The step budget bounds compile time instead: a naive `fib(40)` stops with
MS907 after 1.72–1.85 s on the development laptop (Apple silicon, Python 3.12; 3 runs), and a program that
repeatedly transposes a 50 000-note `let` inside doubly recursive `def`s stops after 0.57 s (3 runs); these are
measurements, not guarantees for other machines. The budget leaves room for v0.1-style programs at the event limit:
24 `repeat 2000` statements of `transpose(m, k)` (48 000 notes) take 480 001 steps, under a quarter of the budget
(tested). Number literals that overflow a 64-bit float are rejected when parsing (MS002).

Identical diagnostics (same code, severity, message and source location) are reported once per compilation: a
section played many times by `form`, or a `repeat`, would otherwise repeat every error and warning of its material.
An `audio()` call that has failed is not checked again for the same part, so its errors appear once and the
compiler does not redo the work for every repetition (#78).

A diagnostic that repeats a user-written name (or other user text, such as an asset id or an unexpected token) escapes its control characters (C0/C1 controls and DEL as `\n`, `\r`, `\t` or `\xNN`, U+2028/U+2029 as `\u2028`/`\u2029`), so text such as a string literal holding a newline can never start a line of its own in the output. A name whose escaped form has up to 64 characters is shown in full, a longer one as its first 40 characters followed by `... (<n> chars)`, e.g. `form names unknown section 'nnnn... (100000 chars)'`. Hints that list names (`sections: ...`, `declared instruments: ...`) show at most 16, then `... (<k> more)`. Messages therefore stay short however long a name is (#103). The Music IR validators, which also check externally loaded IR JSON, echo track, instrument, bus, control target, device, section, speaker layout and `schema_version` names the same way, lone surrogates escaped as `\uNNNN` (#108).

## 6. Diagnostics

| Code | Meaning |
|---|---|
| MS001 | source too large |
| MS002 | number literal too large (overflows a 64-bit float) |
| MS003 | string literal with an escape that is not a JSON escape, or an unpaired `\uD800`–`\uDFFF` surrogate |
| MS100 | syntax error (with expected tokens; names the fix for a space between a number and its unit) |
| MS201 | a name defined twice: a `let`, instrument, part, `def` or section, or `form` declared twice |
| MS202 | a part uses an unknown instrument (the hint lists the declared instruments) |
| MS203 | a part routes to an unknown bus |
| MS204 | `channels` is not in 1..16 |
| MS205 | unknown speaker layout, or `channels` differs from its speaker count |
| MS206 | `elevation`/`distance` without `speakers`, or `pan` with `speakers` |
| MS207 | (warning) `elevation` on a horizontal layout does not change the standalone render |
| MS208 | plugin bus effect in a piece with more than 2 channels |
| MS209 | section, part, instrument or bus name longer than 64 characters |
| MS210–211 | tuning / tempo errors (MS210 also: a tuning keyword given twice) |
| MS212 | seed is not an integer in 0..2^53−1 |
| MS213 | per-note parameter name longer than 64 characters |
| MS214 | `meta` list mixes numbers and strings (e.g. `style: ["baroque", 3]`), or holds an item that is not a number, string or name — a nested list, an expression such as `1+2`, a note value such as `C4`, a call — which the IR cannot hold (#124; such items used to be dropped silently). A scalar value of such a kind (`key: C4`, `x: 1+2`) is MS214 too (#130); `seed` reports MS212 instead. The message names the item kind, shortened, and the hint fits it: quote a note value (`key: "C4"`), flatten a nested list, write an expression's result as a number. A list of strings or names is kept as strings (Music IR 0.6.0), a list of numbers as numbers |
| MS215 | `meter` count or unit is not a whole number in 1..255 (e.g. `meter 0/4`, `-3/4`, `3.5/4`, `256/4`; #137). The unit need not be a power of two (§3) |
| MS216 | two part, instrument or bus names differ only in case (`Lead` / `lead`, #198): they become IR ids, and a part's stem `<name>.wav` would be one file on a case-insensitive filesystem. An exact repeat is MS201 |
| MS217 | a part name is a Windows reserved file name, in any case: `CON`, `PRN`, `AUX`, `NUL`, `COM0`–`COM9`, `LPT0`–`LPT9` (#198; a part becomes a track whose stem is `<name>.wav`). Instrument and bus names never name a file, so `bus aux` is fine |
| MS220–226 | device kind / parameter / type / range errors (MS222 also: a parameter given twice) |
| MS230–231 | time unit errors |
| MS232 | event would start before 0s (`at`, `repeat ... from`/`every`, also via a section), or a position / curve-point time that is not a finite time |
| MS240–242 | pitch errors |
| MS250–251 | unknown names / wrong expression kind |
| MS252 | arithmetic or comparison on incompatible values, division by zero, non-finite result |
| MS253 | `if` condition is not a number |
| MS260–264 | function call errors (MS260 also: wrong arguments to a `def`, a keyword argument given twice) |
| MS265 | `choose` errors (empty list, weights count/sign/sum, `weights:` given twice) |
| MS266 | invalid `def` (shadows a built-in, repeated or too many parameters) |
| MS270–271 | velocity / duration errors |
| MS272 | invalid per-note parameter (unit, duplicate, kind, more than 32, value too large, total size exceeded) |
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
| MS298 | `audio()` `cuts:` lists exceed 200 000 times summed over all events (compilation stops) |
| MS301 | (warning) material longer than declared length |
| MS302 | no sound events |
| MS310 | `form` names an unknown section |
| MS311 | a section uses an unknown part |
| MS312 | (warning) a section's material sounds past its `length` |
| MS313 | a section has neither material nor `length` |
| MS901–904 | resource limits (events, piece length, nesting, event end > 1200 s; MS904 is reported once per compilation) |
| MS905 | bus has more than 16 effects or 64 controls |
| MS906 | `def` recursion deeper than 64 |
| MS907 | evaluation step budget exceeded |
| MS908 | chord with more than 64 pitches |

## 7. Tooling

`musica check | compile | render | validate | export | analyze | fmt | compose | repair | compose-team` and more (full list in
`README.md` and `musica --help`); `check`, `compile` and `render` take
`--seed N`. The formatter is idempotent and semantics-preserving, including v0.2 syntax (tested); it never changes
`choose` results.

**Formatter (`musica fmt`).** Two-space indentation by `{ }` depth and canonical spacing around `, | -> =`. A
statement continues over the following lines while a `(` or `[` is open, or while the next line starts with `|` (an
effect chain). A statement longer than 100 columns is wrapped: first after the `{` and before the `}` of every `{ }` written on its line (each item then becomes a statement in the block), then an effect chain before each `|`; otherwise the longest
top-level `( )`, `[ ]` or (inside brackets) `{ }` group breaks after its opening bracket, with its items on one line if they fit,
packed into lines if every item is flat, else one per line and wrapped the same way. Line breaks typed inside `( )` or
`[ ]` are re-joined and re-wrapped, so they do not depend on how such a list was typed (lines inside a block `{ }`
stay separate statements). A statement with a comment inside keeps its
line breaks and is only re-indented. Only whitespace the grammar ignores is changed, never inside a string or token;
tests check idempotence and an identical Music IR before and after formatting for every `.msc` in the repository,
also at narrower widths. Comments are never wrapped. A statement nested deeper than 100 brackets, or whose
non-space length times nesting depth exceeds `WRAP_BUDGET`, stays on one line. Only `\n` ends a line (with an optional `\r`
before it), as in the parser: `\f`, `\v`, `\x85`, U+2028 and other characters Python also treats as line breaks
stay inside their line, comment or string.

**Editor support.** [`editors/textmate/musicascript.tmLanguage.json`](../editors/textmate/musicascript.tmLanguage.json)
is a TextMate grammar (scope `source.musicascript`, file type `.msc`). It covers comments, strings with the JSON
escapes of §2 (other escapes and unpaired surrogate escapes are marked invalid), keywords, numbers and quantities with every unit, note names with
cents, scale degrees, operators, devices (`synth.*`, `sampler`, `fx.*`, `plugin.*`), built-in functions, tunings,
track controls, speaker layouts and curve interpolations. `editors/textmate/package.json` makes the folder a VS Code
extension that associates `.msc` with it: copy or symlink the folder into `~/.vscode/extensions/` (or use
*Developer: Install Extension from Location*), or import the grammar into any TextMate-compatible editor.
`tests/test_textmate_grammar.py` keeps the grammar in sync with `grammar.lark`, `stdlib.py` and the compiler, and
tokenises every `.msc` in the repository, comparing each token's scope with the token Lark produces. The web UI
editor (`ui/`) is a plain textarea and does not use the grammar yet.

Examples: `examples/form_and_chance.msc` (sections, form, `choose`, per-note parameters) and
`examples/functions.msc` (recursive `def`, arithmetic, conditionals, 19-EDO).
