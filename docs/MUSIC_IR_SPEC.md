# Music IR Specification — schema 0.6.0

Implementation: [`src/musicascript/ir/models.py`](../src/musicascript/ir/models.py) (Pydantic v2, `extra="forbid"`, frozen).
JSON Schema: [`schemas/music-ir-0.6.0.json`](../schemas/music-ir-0.6.0.json), generated from `MusicIR.model_json_schema()` by
[`ir/schema.py`](../src/musicascript/ir/schema.py) (sorted keys, 2-space indent, plus `$schema` = JSON Schema 2020-12 and
`x-schema-version`). Regenerate with `uv run musica schema -o schemas/music-ir-0.6.0.json`; `musica schema` without `-o`
prints it. `tests/test_ir_tooling.py` and a CI step fail if the committed file differs from the generated schema.

## Principles

- Engine-neutral: the IR is the only contract between the language and runtimes (standalone, plugin host, Ableton).
- All times are **absolute seconds**; the musical origin (source line, beat) is kept in `source` for explainability.
- Pitch is **frequency in Hz** (+ optional label). MIDI note numbers are derived only at export time, by an adapter.
- Notes, sound gestures and audio-file playback are peer event kinds; continuous control is a separate first-class list.
- Assets are referenced by registry id, never by filesystem path (keeps the IR publishable).
- Every float is **finite**: NaN/±Inf are rejected at validation (`allow_inf_nan=False`), because JSON cannot carry them
  and a document containing them could not be loaded back. `MusicIR` → JSON → `MusicIR` is an exact round trip
  (property-tested in `tests/test_properties.py`).

## Top level `MusicIR`

| Field | Type | Notes |
|---|---|---|
| `schema_version` | str | semver of this schema; `migrate` rejects a version with a dot-separated component of more than 9 ASCII digits as `MigrationError` (#120) |
| `title`, `seed`, `meta` | | `seed` drives every stochastic device; it is the seed the compiler used for `choose(...)` (source `meta { seed }` or the `--seed` option), so the IR records how to reproduce itself. `meta` maps a key to a number, a string, a list of numbers or (0.6.0) a list of strings, e.g. `style: ["baroque", "classical"]`; a list never mixes numbers and strings. Values and list items are validated strictly (#124, #130), also in loaded JSON: `true`, `[1.5, "2"]` or `[true]` is rejected rather than coerced to numbers, and `"2"` stays a string. This also applies to older documents after migration: a pre-0.6.0 bool in meta, once loaded as `1.0`, now fails validation (see Versioning) (integers are numbers, so `[40, 2000]` is fine) |
| `duration` | float s | 0 < d ≤ 1200 (`MAX_DURATION_S`; was 3600 before #188, see Resource limits) |
| `channels` | int 1–16 | output channel count |
| `speakers` | `SpeakerLayout` \| null | 0.3.0: loudspeaker layout, one speaker per output channel (see Spatial) |
| `form` | `SectionSpan[]` | 0.5.0: played section instances in time order (see Form); empty = no form |
| `meter` | (n, d) \| null | informational; not required |
| `tempo` | `TempoSegment[]` | beat↔time map used at compile time; kept for export (MIDI/MusicXML/Ableton); see Tempo map |
| `tuning` | `Tuning` | `edo` / `ratios` / `cents`, `reference_hz`, `tonic_hz`, `steps` |
| `instruments` | `DeviceDef[]` | `{id, kind, params}`; kind e.g. `synth.fm`, `sampler`, `plugin.<registry id>` |
| `buses` | `Bus[]` | `{id, effects: DeviceDef[], gain_db, controls: ControlCurve[]}` — DSP graph v0.1 is track → bus chain → master |
| `tracks` | `Track[]` | `{id, instrument, bus, events[], controls[]}` |
| `provenance` | `Provenance` | compiler id, sha256 of source, profile, notes |

Ids (#187): `Track.id`, `Track.instrument`, `Track.bus`, `Bus.id` and every instrument id match
`^[A-Za-z_][A-Za-z0-9_]{0,63}$` (the source grammar's NAME, at most 64 characters); a bus effect id may add one
numeric suffix, `<NAME>.<index>` (the compiler names effects `<bus>.0`, `<bus>.1`, ...). Track, instrument and bus
ids are unique within their kind, and effect ids within their bus, also after casefolding (`Lead` and `lead` are
rejected when the IR is validated, not when their stems are written, #198). A track id is never a Windows reserved
file name in any case (`CON`, `PRN`, `AUX`, `NUL`, `COM0`–`COM9`, `LPT0`–`LPT9`, #198; this check is not part of
the JSON schema pattern). Instrument, bus and effect ids never name a file and may be such names (`aux`, `aux.0`). A track id is the file name of its stem
(`<stems dir>/<id>.wav`), so these rules keep an id from naming a path: no separators, no `.` / `..`, never empty.
`runtime.standalone.export` checks every stem name again before writing anything, refuses reserved names and names that differ only in
case (one file on a case-insensitive filesystem) and writes each WAV atomically without following a symlink. Before
#187 the 0.6.0 schema had no id pattern; the patterns were added to 0.6.0 without a version bump, because every IR
the compiler has emitted already conforms (the grammar only produces NAMEs) and no migration could make an unsafe id
safe: a hand-written document with one fails validation instead.

`plugin.<registry id>` devices (track instruments and bus effects) are rendered by `runtime.plugin` (ADR-0005). Their `params` keys must be keys the real plugin reported at run time (recorded only in the local registry); values must lie inside the reported range. `component` (string) is reserved: it picks one AU component / VST3 sub-plugin of a bundle. Track control curves whose `target` is a plugin parameter key become continuous plugin automation.

## Tempo map

`tempo` is how beat-based adapters (MIDI, MusicXML, MEI, a future Ableton exporter) recover metric positions from
the absolute seconds of the events; runtimes do not need it. `TempoSegment = {start_beat, start_time, bpm, bpm_end,
end_beat}`. Every adapter reads it by the same rule, implemented once in
[`export/timing.py`](../src/musicascript/export/timing.py) (`TempoReader`):

- Segments are taken in order of `start_beat`. Of several with the same `start_beat`, only the last in the list
  counts; the others govern zero beats and are ignored (no warning: nothing of them is cut). A segment governs
  from its `start_beat` up to the next segment's `start_beat` (the last one, indefinitely). Its `start_beat` /
  `start_time` pair is authoritative: the next segment takes over at its own `start_beat` and `start_time`,
  whatever the previous curve would have reached.
- `start_time` must increase with `start_beat` (taken in the order above): of two counted segments, the one with
  the larger `start_beat` has the strictly larger `start_time`. IR validation (`MusicIR`) rejects a map that breaks
  this, naming the two `tempo[i]` positions and the rule (no values). `TempoReader` itself still reads such a map if
  it is handed one that bypassed validation (beat → seconds picks the segment by `start_beat`, seconds → beat by
  `start_time`, so the two directions disagree near it), with a warning.
- **Before the first segment** its `bpm` holds (constant tempo backwards from its `start_beat` / `start_time`), even
  when that segment is a ramp: a ramp is never extrapolated backwards. This is the compiler's rule before beat 0.
- Beat-based files start at beat 0. If the map puts beat 0 at a time other than 0 s (e.g. `start_beat` 10 at
  `start_time` 1 s, 30 bpm: beat 0 at −19 s), every onset in them is offset by that much; adapters warn about it,
  and MIDI reports the offset in its measured onset error.
- `bpm == bpm_end`: constant tempo; `end_beat` is ignored.
- `bpm != bpm_end`: tempo ramps linearly **in beats** from `bpm` at `start_beat` to `bpm_end` at `end_beat` (or, when
  `end_beat` is null, at the next segment's `start_beat`), then holds `bpm_end` until the next segment. Seconds within
  the ramp follow the closed form `t = 60 / k · ln((bpm + k·x) / bpm)`, with `k = (bpm_end − bpm) / ramp length`
  and `x` beats into the segment (the same formula the compiler uses).
- **Overlapping ramp** (`end_beat` past the next segment's `start_beat`): the ramp keeps its slope (defined by
  `end_beat`) and is cut where the next segment starts; `bpm_end` is never reached. Adapters warn about it. Such a map
  is valid IR (the compiler does not produce one; hand-written or generated IR may).
- A ramp with no usable end (`end_beat` ≤ `start_beat`, or `end_beat` null on the last segment) is held at `bpm`,
  with a warning.
- An empty `tempo` is read as 120 bpm from beat 0, with a warning.

## Events (discriminated by `kind`)

- `note`: `start, dur, freq, label?, velocity, params, source` — `params` (0.5.0) is an open map of named per-note
  parameters written in the source (`C4:1b {articulation: staccato, dynamic: "mf"}`); values are numbers, strings or
  lists of numbers, without units. They are data: no name is reserved and no name implies MIDI (no CC or
  key-switch mapping is defined). A runtime uses the names it understands and ignores the rest; the standalone
  runtime currently uses none, so `params` do not change its audio (tested).
- `synth`: `start, dur, freq?, velocity, params, source` — sound without note semantics (noise, textures, drones);
  notes played on an unpitched instrument become `synth` events and carry their per-note `params` here
- `freq` (on `note` and `synth`) must satisfy `0 < freq < 24000` Hz. The language compiler is stricter: since #144 it
  rejects sounding pitches below 0.001 Hz (MS240, see LANGUAGE_SPEC "Pitch and tuning"), so compiled IR never has
  `freq < 0.001`. The schema deliberately does not follow: raising its lower bound would make some valid 0.6.0
  documents invalid, a semantic change that the Versioning rules below allow only with a version bump and a migration
  that could only reject them; and the IR is the contract for other producers too. Consumers must therefore handle any
  positive finite `freq`; the standalone runtime renders such values finitely (tested down to 1e-310 Hz in
  `tests/test_language_v02.py`), and the exporters skip such a note with a warning like any other pitch outside
  MIDI keys 0..127 or written octaves 0..9 (#146; tested with the smallest subnormal, 5e-324 Hz, whose `freq / 440`
  underflows to 0, so `export/pitch.midi_float` then takes the logarithm of `freq` itself). The theory views and
  analyses and the plugin runtime's MIDI transport use the same rule through `tuning.log2_ratio` (#159): theory
  validation reports such a note like any other far-out pitch, and the plugin runtime rejects it with its usual
  `PluginParamError` (outside the MIDI key range). Tested with 5e-324, 1e-322 and 2.2e-321 Hz.
- `audio`: `start, dur, asset, offset, rate, velocity, source` — playback of a registered asset; 0.4.0 adds
  `length, slice, reverse, loop, loop_xfade, stretch, pitch, gain_db, fade_in, fade_out, fade_shape`
  (see Audio material)

## Control curves

`{target, points: [(t, v)], interp: linear|exp|step|smooth, unit, device}`; points ascending in time, times in
absolute seconds of the piece.

- In `Track.controls`: `target` is `gain` (dB), `pan`, a spatial target `azimuth` (degrees), `elevation` (degrees,
  0.3.0) or `distance` (metres, 0.3.0), or a parameter of the track's instrument; `device` is null (or the track's
  instrument id).
- In `Bus.controls` (0.2.0): `target` is a parameter of the effect whose `DeviceDef.id` is `device`; `device` is
  required and must be an effect of that bus (validated).
- Each target appears at most once per track (for `elevation` / `distance`: once with `device` null and once with
  `device` = the instrument), and each `(device, target)` at most once per bus (validated).

Runtimes apply curves on the parameters the language marks `continuous` while sound is playing (see LANGUAGE_SPEC
"Controls" for which ones and at what rate the standalone runtime evaluates them); other instrument parameters are
sampled at note onset.

## Spatial (0.3.0)

Space is a first-class parameter: a layout says where the loudspeakers are, and three track control curves say where
each source is over time. Curves use the ordinary `ControlCurve` representation (points, `interp`), so a trajectory
is edited, migrated and rendered like any other continuous control.

- `SpeakerLayout = {name, speakers: [{azimuth}]}`; `speakers[i]` feeds output channel `i`; 2–16 speakers, no two with
  the same direction, and `len(speakers)` must equal `channels` (validated). Azimuth convention (layouts and
  trajectories): degrees on the horizontal plane, 0 = front, positive = counter-clockwise seen from above (towards the
  listener's left). Presets (`musicascript.ir.speaker_layout(name)`): `stereo` = [+30, −30] (ch 0 = L, ch 1 = R);
  `ring8` = channel k at k·45°. Elevated speakers (domes) are not in this schema version.
- Trajectory: track controls `azimuth` (degrees), `elevation` (degrees, −90..90) and `distance` (metres, 0..1000)
  with `device` null; value ranges are validated. `elevation` and `distance` require a layout; with a layout, `pan`
  is rejected (use `azimuth`). Without any curve a source is at azimuth 0, elevation 0, distance 1 m.
- Instrument parameters with those names: a track control `elevation` / `distance` whose `device` is the track's
  instrument id is that instrument's parameter, not the trajectory (needed for plugins that report e.g. a
  "Distance" parameter, keyed `distance`). The language writes it as `<instrument>.distance: ...`; the 0.2.0 → 0.3.0
  migration rewrites old bare `elevation` / `distance` controls to this form.
- Without a layout (`speakers: null`, every pre-0.3.0 document) rendering is unchanged: `pan` (constant-power,
  stereo) and the legacy equal-ring `azimuth` crossfade for `channels > 2`.

Standalone rendering with a layout (`runtime/standalone/spatial.py`):

- Panning: pairwise 2-D vector base amplitude panning (VBAP) as described by Pulkki, J. Audio Eng. Soc. 45(6), 1997.
  For a source between adjacent speakers a, b (angle γ < 180°, source at angle u from a):
  `g_a = sin(γ−u)/sin γ`, `g_b = sin u / sin γ`, then normalised to `g_a² + g_b² = 1` (constant power). A direction
  in a gap of ≥ 180° (e.g. behind a stereo pair) has no valid pair: it is clamped to the nearer speaker of the gap,
  except within 30° (`GAP_CROSSFADE_DEG`) around the middle of the gap, where it crossfades from one edge speaker
  to the other with constant power (cos/sin). This is a runtime choice, not part of VBAP; it keeps a source moving
  through the gap from switching speakers within one sample (a click). Tested: a 0→360° sweep in 8 s at 22 050 Hz
  steps no speaker gain by more than 2·10⁻⁴ per sample on stereo and on an irregular 5-speaker layout. Gains are
  computed per sample (vectorised, in chunks of 65 536 samples).
- Distance: inverse-distance amplitude law of a free-field point source, clamped inside the 1 m reference distance:
  `g(r) = 1 / max(r, 1 m)` (unity up to 1 m, −6.02 dB per doubling beyond). No air absorption, delay or Doppler.
- Elevation: horizontal layouts cannot reproduce it; the value is kept in the IR (for runtimes with elevated
  speakers) but does not change the gains. The render report lists such tracks in `speakers.elevation_ignored_tracks`
  (only the trajectory, `device` null: a device-qualified `elevation` is a plugin parameter and is not listed).
- Plugin runtime (`runtime/plugin`): with a layout, a plugin instrument's stereo output is folded to mono, then
  gain, VBAP and distance are applied exactly as for a standalone track (shared `layout_spatialize`; tested with a
  fake host). The trajectory curves (`device` null) are mixer controls there and are never forwarded to the plugin;
  a device-qualified `elevation` / `distance` is forwarded as the plugin parameter. Plugin parameter keys are
  unchanged from 0.2.0 (only `gain`, `pan`, `azimuth`, `component` are reserved), for instruments and effects alike.
  Plugin *effects* accept 1- or 2-channel pieces only, so `speakers stereo` works with plugin bus effects; with
  more channels the compiler reports MS208, and a hand-written IR fails at render time with `RenderError`
  ("supports 1- or 2-channel pieces only"). The IR itself does not encode this runtime limit.
- Stereo voices (granular with `spread`) are folded to mono before panning, also under `speakers stereo`: their
  stereo spread is lost (it is kept without a layout). The `-1 dBFS` safety ceiling applies to the whole multichannel
  mix as before.
- Export: `write_wav` writes all channels to one PCM-24 WAV (format tag 1, no channel mask: channel `i` is
  `speakers[i]`, which is generally not a standard surround position). `WAVE_FORMAT_EXTENSIBLE` is not used because
  libsndfile (through `soundfile`) writes it with channel mask 0xFF for 8 channels, i.e. a 7.1 assignment that would
  mislabel a ring, and `soundfile` offers no way to set mask 0.

## Audio material (0.4.0)

`AudioEvent` fields (all but `start`, `dur`, `asset` optional; defaults = plain playback):

| Field | Default | Meaning |
|---|---|---|
| `asset` | — | registry id; must match `^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$` (no `/`, `~`, `:`), so a path cannot be stored |
| `offset`, `length` | 0, null | region `[offset, offset + length)` of the asset in seconds (null = to the asset end) |
| `slice` | null | `{by: onsets, index}`, `{by: count, index, count}` or `{by: times, index, times}` (cuts in s from the region start, ascending; at most 4 095 per event; the MusicaScript compiler also caps the cuts of all events at 200 000, MS298); one slice of the region |
| `reverse` | false | play the (sliced) material backwards |
| `loop`, `loop_xfade` | false, 0.01 s | repeat the material until `dur`, crossfading `loop_xfade` s at the loop point |
| `rate` | 1 | varispeed (tape-style): pitch and speed change together |
| `stretch` | 1 | time-stretch: duration × `stretch`, pitch kept (1/16..16) |
| `pitch` | 0 | pitch shift in cents, duration kept (−4800..4800); any ratio, so non-12-EDO targets work |
| `gain_db`, `velocity` | 0 dB, 0.8 | amplitude `velocity · 10^(gain_db/20)` |
| `fade_in`, `fade_out`, `fade_shape` | 2 ms, 2 ms, `equal_power` | edge fades (`linear` or `equal_power`); also the loop crossfade shape |

`dur` is the sounding time in the piece: the event is cut at `dur` (and at the piece end), or ends earlier when
non-looped material runs out. `rate · 2^(pitch/1200)` must lie in 1/16..16 (render error otherwise). Overlapping
events with a fade-out and a fade-in of the same length form a crossfade: `linear` sums correlated material (the same
recording) back exactly (tested to 1e-12), `equal_power` keeps the level of uncorrelated material (noise: within
0.5 dB, tested). Audio events are mono (stereo assets are folded to mono by the loader); their output is mixed into
the track like a voice, so track `gain`, `pan` / `azimuth` / `distance` (VBAP with a layout) and the bus chain apply.
The track instrument does not sound for audio events; parts holding them must not use a `plugin.*` instrument.

Standalone processing (`runtime/standalone/material.py`), in this order, all deterministic:

1. Region and slice. Onset slices use `assets.analysis.detect_onsets`, i.e. the detector of the sample-analysis
   `onset_count` descriptor (docs/SAMPLE_ANALYSIS.md) run on the region (preceded by silence, so the region start
   is onset 0 when it starts in sound; an onset less than ~50 ms after it merges with it), refined to the sample
   where the energy of 32-sample sub-frames first rises ≥ 9 dB. Slice i runs from onset i to onset i+1. Asking for
   more onsets than detected, or a slice that is empty at the render rate (e.g. 4096 equal slices of 1 ms, or
   two cuts closer than one sample), is a render error. Limitation: frames within 50 dB of the loudest one count
   as sounding, so if the noise floor of the material is less than ~50 dB below its peak, noise fluctuations
   of ≥ 9 dB can be detected as (false) onsets.
2. Anti-alias: before reading faster than real time (ratio > 1), a zero-phase 8th-order Butterworth low-pass at
   0.9 × the new Nyquist frequency (tested: a 15 kHz partial read at 2× is ≥ 60 dB below the kept partial).
3. Reverse, then loop: the first X = `loop_xfade` samples play once, then the body `x[X:]` repeats, its last X
   samples crossfaded with `x[:X]`, so the seam is continuous whenever the material is. X is clamped to half the
   material (the compiler warns with MS296 when it can tell). The loop is read lazily (a 120 s loop of a 0.25 s region holds only the region and the body).
4. Varispeed by `rate · 2^(pitch/1200)`: 4-point Catmull-Rom interpolation.
5. Time-stretch by `stretch · 2^(pitch/1200)` with a phase vocoder, so pitch-shift = resampling + stretch and
   stretch and pitch are independent. The phase vocoder goes back to Flanagan & Golden, "Phase Vocoder", Bell
   System Technical Journal 45(9), 1966; the FFT short-time analysis/resynthesis with separate analysis and
   synthesis hops used for time-scale modification here follows Portnoff, "Implementation of the digital phase
   vocoder using the fast Fourier transform", IEEE Trans. ASSP 24(3), 1976, and Dolson, "The phase vocoder: a
   tutorial", Computer Music Journal 10(4), 1986. Hann window of 2048 samples (4096 at 96 kHz), synthesis hop
   N/4 (smaller when compressing, so the analysis hop stays ≤ N/4), frames centred so output time t reads input
   time t/α to within half a sample; overlap-add normalised by the summed squared window. Phases: identity phase
   locking (Laroche & Dolson, "Improved phase vocoder time-scale modification of audio", IEEE Trans. Speech and
   Audio Processing 7(3), 1999): peaks are bins larger than two neighbours on each side; a peak's phase advances
   by its instantaneous frequency × hop, other bins keep their phase offset to the peak of their region (regions
   end at the midpoint between adjacent peaks, one of the two boundary choices the paper describes, the other
   being the lowest-amplitude bin between them). Skipped when the
   factor is exactly 1 (plain playback is sample-exact). The stretch runs frame by frame; per-frame cost does not
   depend on the event length (a 60 s stretched, pitch-shifted loop renders in about 1 s on an Apple-silicon Mac).
6. Fades and gain.

Measured on generated signals (`tests/test_audio_material.py`, 48 kHz):

| Quantity | Result |
|---|---|
| Pitch-shift f0 error (440 Hz sine; +350, −500, +701.955, +1200, −1731, +3.86 c) | ≤ 1.4·10⁻⁷ c |
| Stretch timing: energy centroids of Gaussian bursts, stretch 0.5–3 with pitch 0 / +350 c | ≤ 0.003 ms |
| Energy per second of material after stretch | within a few % depending on material (≤ 1.2 % on the four-burst test signal; 4.3 % was measured independently for a single Gaussian burst at stretch 0.5) |
| Amplitude ripple of a stretched two-partial tone (stretch 1.37) | 0.71 dB |
| Onset positions (abrupt bursts; 22.05 / 48 / 96 kHz) | −1.3..−1.0 / −0.5 / −0.5 ms (never late) |
| Loop seam (sine, region not a whole number of periods), max sample step vs source | linear 1.00×, equal-power 1.12× (no crossfade: 17.8×) |

Known artefacts and limits: the phase vocoder smears transients over about one window (43 ms at 48 kHz; stretched
attacks start up to a few tens of ms early) and noisy or dense material can sound "phasy"; there is no transient
preservation. Equal-power crossfades raise correlated material by up to 3 dB inside the crossfade (use `linear` for
loops of tonal material). Fades longer than half the sounding length are shortened to half of it (compiler
warning MS296 when `dur` is shorter than twice a fade).

Memory: rendering loads each asset whole (mono float64, at most 600 s, `assets.loader`); per track, loaded
assets are kept in a cache of at most 256 MiB, and an asset larger than that (e.g. > ~350 s at 96 kHz) bypasses
the cache and is loaded again for every event that uses it. The phase vocoder keeps two float64 buffers of the
event's output length (output and summed window): for a 600 s event at 96 kHz that is about 460 MB each
(~0.9 GB peak, plus the returned event and the track buffers), so very long stretched events at high sample
rates are memory-heavy; unstretched playback, reverse and loops do not allocate these buffers.

## Form (0.5.0)

`form` lists every played instance of a source `section`, in time order:
`SectionSpan = {name, start, end, occurrence}` with absolute seconds, `end > start`, and `occurrence` = how many
instances of that name have been played so far (1-based; `form [A, B, A]` gives A#1, B#1, A#2). Instances do not
overlap (validated: each starts at or after the previous end). The span is the section's declared `length`, or the
end of its last sound; sounds that ring past the span stay in the tracks (the compiler warns, MS312). Events keep
living in `tracks` (a section is structure, not a container), so a runtime that ignores `form` renders the same
audio. `form` is for analysis, export (rehearsal marks, Ableton locators) and explanation.
The MusicaScript compiler limits section names to 64 characters (LANGUAGE_SPEC MS209), since every instance repeats
the name; the schema itself does not cap `name`, so IR from other producers is not rejected for it.

## Versioning and compatibility

- Additive, optional fields → minor bump; removals/renames/semantic changes → major bump with a migration function in `ir/migrate.py` and fixtures in `tests/fixtures/ir/`.
- Validation rejects unknown fields, dangling references (unknown instrument/bus) and non-finite floats (see Principles).
- Loading: `musicascript.ir.load_ir(text)` parses JSON, runs `migrate()` and validates with `MusicIR`. Use it for any
  stored or externally supplied IR; `MusicIR.from_json` validates only the current version.
- Migration: [`ir/migrate.py`](../src/musicascript/ir/migrate.py) holds `MIGRATIONS`, a registry
  `version -> Migration(to_version, step)`. `migrate(data)` returns a migrated deep copy, walking steps until a
  terminal entry (`to_version == version`), which must be the current `SCHEMA_VERSION`. Registered: `0.1.0 → 0.2.0`
  (additive: `Bus.controls` and `ControlCurve.device` are new optional fields, so a 0.1.0 document only changes its
  version string; a document declaring 0.1.0 that already contains `Bus.controls` or `ControlCurve.device` is
  rejected), `0.2.0 → 0.3.0` (`MusicIR.speakers` is new and optional; a track control `elevation` / `distance` with
  `device` null, which in 0.2.0 could only mean an instrument parameter, gets `device` = the track's instrument so it
  keeps that meaning; nothing else changes, and having no layout the document renders bit-identically; one declaring
  0.2.0 that already has `speakers` is rejected), `0.3.0 → 0.4.0` (new optional `AudioEvent` fields whose
  defaults mean plain playback, so only the version string changes; one declaring 0.3.0 that already uses a
  0.4.0 audio field is rejected; `asset` must now be an id, so a path-like `asset` fails validation. No 0.3.0
  runtime played the asset of an audio event — the standalone renderer sounded the track instrument at
  220 Hz instead; from 0.4.0 the asset plays), `0.4.0 → 0.5.0` (additive: `MusicIR.form` and
  `NoteEvent.params` are new optional fields with empty defaults, so only the version string changes; any older
  document that already has `form` or a note with `params` is rejected), `0.5.0 → 0.6.0` (`MusicIR.meta` values may
  also be lists of strings; every 0.5.0 document is valid, so only the version string changes; any older document whose
  meta already holds a list with a string item is rejected. This includes numeric strings: a hand-written 0.5.0 `["1.5"]`, which 0.5.0's lax `list[float]` coerced to `[1.5]`, is rejected rather than migrated, because 0.6.0 would keep it as a string list; write the number as `1.5` (#124). Bools are the other exception: a hand-written pre-0.6.0 document with a bool in meta (e.g. `meta.flag = true`, or `[true]`), which the lax `float` loaded as `1.0`, now migrates unchanged and then fails validation, because 0.6.0 meta values are strict; write `1` or `"true"` instead (#130)) and the terminal `0.6.0` identity. Versions newer than the build,
  unknown versions, missing/non-string `schema_version`, non-object input and broken or cyclic chains raise
  `MigrationError`.
- Fixtures: [`tests/fixtures/ir/`](../tests/fixtures/ir/) stores frozen 0.1.0 documents (`hello`, `tone_only`,
  `azimuth_8ch`, `ratio_tuning`), 0.2.0 `param_control`, 0.3.0 `spatial_ring`, 0.4.0 `audio_material`
  (placeholder asset ids; the render test supplies synthetic material for them), 0.5.0 `form_and_chance` and 0.6.0
  `meta_lists` (sources and regeneration commands in its
  README). Tests load every fixture through `load_ir`, check round-trip equality (for older-version files: equality with the migrated
  document), check that no string looks like a filesystem path, and render each with the
  standalone runtime at 22050 Hz, requiring non-silent output within -1 dBFS. On a schema change keep the old fixtures
  (they become the compatibility set) and add fixtures for the new version.

## Version history

- 0.6.0: `MusicIR.meta` values may be lists of strings (issue #111: the compiler used to drop the strings of a
  meta list, so `style: ["baroque"]` arrived as `[]`). `schemas/music-ir-0.5.0.json` is kept.
- 0.5.0: `MusicIR.form` (`SectionSpan`) and `NoteEvent.params` (language v0.2). `schemas/music-ir-0.4.0.json` is kept.
- 0.4.0: audio material: `AudioEvent.length`, `slice` (`AudioSlice`), `reverse`, `loop`, `loop_xfade`,
  `stretch`, `pitch`, `gain_db`, `fade_in`, `fade_out`, `fade_shape`; `asset` restricted to id characters.
  `schemas/music-ir-0.3.0.json` is kept.
- 0.3.0: `MusicIR.speakers` (`SpeakerLayout`), spatial track targets `elevation` and `distance`.
  `schemas/music-ir-0.2.0.json` is kept.
- 0.2.0: `Bus.controls` (effect-parameter curves) and `ControlCurve.device`. `schemas/music-ir-0.1.0.json` is kept.
- 0.1.0: initial schema.

## Planned (tracked in Issues)

3-D (dome) layouts with triplet-wise VBAP, per-event parameter curves, curves on `plugin.*` parameters, routing graph beyond bus chains, an articulation vocabulary that runtimes interpret (today `NoteEvent.params` is uninterpreted data).

## Resource limits (#188)

The compiler's limits hold for every IR document, not only compiled ones: `duration` ≤ `MAX_DURATION_S` = 1200 s
(JSON schema `maximum`) and at most `MAX_EVENTS` = 50 000 events over all tracks. Both constants live in
`ir/models.py`; the compiler imports them and reports them earlier, with a source position (MS901, MS902, MS904).

They are **validation errors** of the model, not a pre-render check, so they cannot be skipped by an entry point:
`MusicIR(...)`, `MusicIR.from_json` and `load_ir` (after migration) all reject such a document, and with them
`POST /render {ir}` (422, no job), `musica render x.json` (exit 2), the agent and the plugin runtime, which only ever
see validated `MusicIR` objects. The 0.6.0 schema was tightened from 3600 s to 1200 s without a version bump, as
for the id patterns (#187): the compiler never emitted a longer piece, every committed demo / fixture IR still loads,
and no migration can shorten a piece, so a hand-written document over the limit fails validation instead.

The model limits alone do not bound memory (16 channels × 1200 s × many tracks at 96 kHz is still hundreds of GiB),
so every render also checks an **audio-buffer budget** before it allocates anything
(`runtime.standalone.renderer.check_render_budget`, used by the standalone and the plugin runtime). With
n = ⌈duration × sr⌉ frames and c channels the estimate is
`n × 8 × (c × (k × tracks + 2 × buses + 4) + 16)` bytes, k = 2 with stems (each track's output plus its stem copy)
and 1 without; the `2 × buses + 4` channel-wide buffers are bus inputs and outputs, the unbussed sum, the mix and two
working copies (spatialiser, bus effects), and the 16 mono buffers cover a track's sums, curves and a voice as long
as the piece. Asset material is not counted. The largest demo (06: 63 s, 8 ch, 7 tracks, 48 kHz) is estimated at
4.0 GiB, against a measured tracemalloc peak of 3.4 GiB.

Callers that analyse the mix while the render result is alive (the API render job, `musica render`, the compose
loop and the agent team) check with `analysis=True`: the estimate is then the larger of the render peak and the mix
plus stems plus `analysis.analysis_peak_bytes(n, c)` = `8 × (17n + c × (n + 8 × min(n, 2^18 + 128)))`, a bound on the
temporaries of `analyze` / `evaluate` (16 mono buffers for the FFT / STFT measures, a copy per channel, the 4×
oversampled true-peak block; measured with tracemalloc at 1.2–2.5× below it). For short many-channel pieces the
analysis dominates (16 ch, 1 track: ≈ 8× the mix). `tests/test_render_budget.py` runs a whole render job at exactly
its estimate and checks the traced peak stays within it. The API job and the CLI also drop the stems once they are
written, before the analysis. The compose loop keeps its best version's result and the team keeps every rendered
version's result, so each of their renders gets the budget minus the bytes those kept results hold.

The default budget is **8 GiB** (`DEFAULT_MAX_RENDER_BYTES`), for the CLI and the API alike. It is per render: an API
server runs up to `max_running_jobs` (default 2) jobs at once, so its worst case is the budget × that (16 GiB by
default). On a smaller machine lower `musica serve --max-render-gib`; a 4 GiB API default was considered and not
taken, because the largest demo (06) is estimated at 3.97 GiB and would sit at the limit. Over it, the render raises `RenderError` naming the
estimate and the limit: `musica render` exits 2, an API render job fails with that message. The budget is set only by
whoever runs the renderer: `musica render --max-render-gib`, `musica serve --max-render-gib` /
`Settings.max_render_bytes` for API render and compose jobs. A request body cannot set it (`RenderBody` forbids unknown fields) and
neither can the IR. No `RLIMIT_AS` / `RLIMIT_DATA` is set on the job worker: `RLIMIT_AS` is unreliable on macOS, and
the limit would be inherited by the plugin host processes the worker starts.

## Stems (standalone runtime)

A stem is the track rendered alone through its bus chain and bus gain ("solo-through-bus"). For linear bus chains the stems sum exactly to the mix (tested); for non-linear chains (e.g. `fx.saturate`) they do not, by definition.
Each stem of a track that shares its bus costs one more pass of that bus chain (a track alone on its bus reuses the bus
output); `render(ir, stems=False)` skips them. Every render stage, including bus chains and stems, is bounded by the
runtime's wall-clock limit.

## Sample rate and the Nyquist frequency (standalone runtime, #137)

`freq` is limited to `0 < f < 24000` Hz whatever the render sample rate, so at 22050 or 44100 Hz a pitch can lie
at or above the Nyquist frequency sr/2, where a sampled oscillator aliases to a wrong, lower pitch. The standalone
runtime (and the standalone tracks of the plugin runtime) therefore:

- does not synthesise a `synth.sine`, `synth.fm` or `synth.subtractive` voice whose pitch is ≥ sr/2;
- drops each `synth.additive` partial whose frequency is ≥ sr/2, and does not synthesise a voice none of whose
  (non-zero) partials is left (#147);
- removes a `synth.fm` modulator wherever pitch × `ratio` is ≥ sr/2 (per sample when `ratio` is a curve), so the
  carrier plays unmodulated there. Where a `ratio` curve crosses sr/2 the index fades out linearly over the 10 ms
  before the crossing (and back in over the 10 ms after it) instead of switching: the switch spread a click over the
  spectrum (measured: worst frame -30 dB re the peak bin with the switch, -46 dB with the fade; #147);
- lists the voices not synthesised and the FM voices whose modulator was removed, counted, in `report["warnings"]`
  (the key is present only when something was left out; `musica render` also prints them). Partials dropped from an
  additive voice that still sounds are not listed.

One threshold, sr/2 itself, for every synth (#147; `synth.additive` used 0.95 × sr/2 before): sr/2 is where a sampled
sine starts to alias, and a component below it is reproduced at its own frequency, so a margin would only silence
correct pitches (and a sine voice and a one-partial additive voice at the same pitch would disagree). Filter cutoffs
stay clipped to 0.95 × sr/2 for a different reason: the bilinear transform's prewarping, tan(π fc / sr), diverges at
sr/2. Not guarded: FM sidebands above sr/2 (two-operator FM is not band-limited), granular sine grains, the
sampler's resampling, and `synth.pluck` (its delay line is at least two samples, so it cannot go above sr/2).

At 48 and 96 kHz no IR pitch reaches sr/2, so only the FM modulator rule can apply there (pitch × ratio ≥ 24 kHz,
e.g. 10 kHz × ratio 3), plus additive partials between 0.95 × sr/2 and sr/2, which are now kept. None of the
repository's demos, examples and IR fixtures has such a voice, an additive partial in that band, or a fundamental or
modulator within 0.95 × sr/2 .. sr/2 at 22050, 44100 or 48000 Hz (checked for #147), so their renders are unchanged
at every supported rate (compared byte for byte with the previous runtime).
