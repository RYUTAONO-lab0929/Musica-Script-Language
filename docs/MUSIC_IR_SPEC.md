# Music IR Specification — schema 0.4.0

Implementation: [`src/musicascript/ir/models.py`](../src/musicascript/ir/models.py) (Pydantic v2, `extra="forbid"`, frozen).
JSON Schema: [`schemas/music-ir-0.4.0.json`](../schemas/music-ir-0.4.0.json), generated from `MusicIR.model_json_schema()` by
[`ir/schema.py`](../src/musicascript/ir/schema.py) (sorted keys, 2-space indent, plus `$schema` = JSON Schema 2020-12 and
`x-schema-version`). Regenerate with `uv run musica schema -o schemas/music-ir-0.4.0.json`; `musica schema` without `-o`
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
| `schema_version` | str | semver of this schema |
| `title`, `seed`, `meta` | | `seed` drives every stochastic device; it is the seed the compiler used for `choose(...)` (source `meta { seed }` or the `--seed` option), so the IR records how to reproduce itself |
| `duration` | float s | 0 < d ≤ 3600 |
| `channels` | int 1–16 | output channel count |
| `speakers` | `SpeakerLayout` \| null | 0.3.0: loudspeaker layout, one speaker per output channel (see Spatial) |
| `form` | `SectionSpan[]` | 0.4.0: played section instances in time order (see Form); empty = no form |
| `meter` | (n, d) \| null | informational; not required |
| `tempo` | `TempoSegment[]` | beat↔time map used at compile time; kept for export (MIDI/MusicXML/Ableton) |
| `tuning` | `Tuning` | `edo` / `ratios` / `cents`, `reference_hz`, `tonic_hz`, `steps` |
| `instruments` | `DeviceDef[]` | `{id, kind, params}`; kind e.g. `synth.fm`, `sampler`, `plugin.<registry id>` |
| `buses` | `Bus[]` | `{id, effects: DeviceDef[], gain_db, controls: ControlCurve[]}` — DSP graph v0.1 is track → bus chain → master |
| `tracks` | `Track[]` | `{id, instrument, bus, events[], controls[]}` |
| `provenance` | `Provenance` | compiler id, sha256 of source, profile, notes |

`plugin.<registry id>` devices (track instruments and bus effects) are rendered by `runtime.plugin` (ADR-0005). Their `params` keys must be keys the real plugin reported at run time (recorded only in the local registry); values must lie inside the reported range. `component` (string) is reserved: it picks one AU component / VST3 sub-plugin of a bundle. Track control curves whose `target` is a plugin parameter key become continuous plugin automation.

## Events (discriminated by `kind`)

- `note`: `start, dur, freq, label?, velocity, params, source` — `params` (0.4.0) is an open map of named per-note
  parameters written in the source (`C4:1b {articulation: staccato, dynamic: "mf"}`); values are numbers, strings or
  lists of numbers, without units. They are data: no name is reserved and no name implies MIDI (no CC or
  key-switch mapping is defined). A runtime uses the names it understands and ignores the rest; the standalone
  runtime currently uses none, so `params` do not change its audio (tested).
- `synth`: `start, dur, freq?, velocity, params, source` — sound without note semantics (noise, textures, drones);
  notes played on an unpitched instrument become `synth` events and carry their per-note `params` here
- `audio`: `start, dur, asset, offset, rate, velocity, source` — playback of a registered asset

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
  speakers) but does not change the gains. The render report lists such tracks in `speakers.elevation_ignored_tracks`.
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

## Form (0.4.0)

`form` lists every played instance of a source `section`, in time order:
`SectionSpan = {name, start, end, occurrence}` with absolute seconds, `end > start`, and `occurrence` = how many
instances of that name have been played so far (1-based; `form [A, B, A]` gives A#1, B#1, A#2). Instances do not
overlap (validated: each starts at or after the previous end). The span is the section's declared `length`, or the
end of its last sound; sounds that ring past the span stay in the tracks (the compiler warns, MS312). Events keep
living in `tracks` (a section is structure, not a container), so a runtime that ignores `form` renders the same
audio. `form` is for analysis, export (rehearsal marks, Ableton locators) and explanation.

## Versioning and compatibility

- Additive, optional fields → minor bump; removals/renames/semantic changes → major bump with a migration function in `ir/migrate.py` and fixtures in `tests/fixtures/ir/`.
- Validation rejects unknown fields and dangling references (unknown instrument/bus).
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
  0.2.0 that already has `speakers` is rejected), `0.3.0 → 0.4.0` (additive: `MusicIR.form` and `NoteEvent.params`
  are new optional fields with empty defaults, so only the version string changes; a document declaring 0.3.0
  that already has `form` or a note with `params` is rejected) and the terminal `0.4.0` identity. Versions newer than the build,
  unknown versions, missing/non-string `schema_version`, non-object input and broken or cyclic chains raise
  `MigrationError`.
- Fixtures: [`tests/fixtures/ir/`](../tests/fixtures/ir/) stores frozen 0.1.0 documents (`hello`, `tone_only`,
  `azimuth_8ch`, `ratio_tuning`), 0.2.0 `param_control`, 0.3.0 `spatial_ring` and 0.4.0 `form_and_chance` (sources and regeneration commands in its
  README). Tests load every fixture through `load_ir`, check round-trip equality (for older-version files: equality with the migrated
  document), check that no string looks like a filesystem path, and render each with the
  standalone runtime at 22050 Hz, requiring non-silent output within -1 dBFS. On a schema change keep the old fixtures
  (they become the compatibility set) and add fixtures for the new version.

## Version history

- 0.4.0: `MusicIR.form` (`SectionSpan`) and `NoteEvent.params` (language v0.2). `schemas/music-ir-0.3.0.json` is kept.
- 0.3.0: `MusicIR.speakers` (`SpeakerLayout`), spatial track targets `elevation` and `distance`.
  `schemas/music-ir-0.2.0.json` is kept.
- 0.2.0: `Bus.controls` (effect-parameter curves) and `ControlCurve.device`. `schemas/music-ir-0.1.0.json` is kept.
- 0.1.0: initial schema.

## Planned (tracked in Issues)

3-D (dome) layouts with triplet-wise VBAP, per-event parameter curves, curves on `plugin.*` parameters, routing graph beyond bus chains, an articulation vocabulary that runtimes interpret (today `NoteEvent.params` is uninterpreted data).

## Stems (standalone runtime)

A stem is the track rendered alone through its bus chain and bus gain ("solo-through-bus"). For linear bus chains the stems sum exactly to the mix (tested); for non-linear chains (e.g. `fx.saturate`) they do not, by definition.
Each stem of a track that shares its bus costs one more pass of that bus chain (a track alone on its bus reuses the bus
output); `render(ir, stems=False)` skips them. Every render stage, including bus chains and stems, is bounded by the
runtime's wall-clock limit.
