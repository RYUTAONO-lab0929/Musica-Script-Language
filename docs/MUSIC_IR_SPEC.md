# Music IR Specification — schema 0.1.0

Implementation: [`src/musicascript/ir/models.py`](../src/musicascript/ir/models.py) (Pydantic v2, `extra="forbid"`, frozen).
JSON Schema: `MusicIR.model_json_schema()`; exported to `schemas/music-ir-0.1.0.json` (planned in the IR tooling issue).

## Principles

- Engine-neutral: the IR is the only contract between the language and runtimes (standalone, plugin host, Ableton).
- All times are **absolute seconds**; the musical origin (source line, beat) is kept in `source` for explainability.
- Pitch is **frequency in Hz** (+ optional label). MIDI note numbers are derived only at export time, by an adapter.
- Notes, sound gestures and audio-file playback are peer event kinds; continuous control is a separate first-class list.
- Assets are referenced by registry id, never by filesystem path (keeps the IR publishable).

## Top level `MusicIR`

| Field | Type | Notes |
|---|---|---|
| `schema_version` | str | semver of this schema |
| `title`, `seed`, `meta` | | `seed` drives every stochastic device |
| `duration` | float s | 0 < d ≤ 3600 |
| `channels` | int 1–16 | output channel count |
| `meter` | (n, d) \| null | informational; not required |
| `tempo` | `TempoSegment[]` | beat↔time map used at compile time; kept for export (MIDI/MusicXML/Ableton) |
| `tuning` | `Tuning` | `edo` / `ratios` / `cents`, `reference_hz`, `tonic_hz`, `steps` |
| `instruments` | `DeviceDef[]` | `{id, kind, params}`; kind e.g. `synth.fm`, `sampler`, `plugin.<registry id>` |
| `buses` | `Bus[]` | `{id, effects: DeviceDef[], gain_db}` — DSP graph v0.1 is track → bus chain → master |
| `tracks` | `Track[]` | `{id, instrument, bus, events[], controls[]}` |
| `provenance` | `Provenance` | compiler id, sha256 of source, profile, notes |

## Events (discriminated by `kind`)

- `note`: `start, dur, freq, label?, velocity, source`
- `synth`: `start, dur, freq?, velocity, params, source` — sound without note semantics (noise, textures, drones)
- `audio`: `start, dur, asset, offset, rate, velocity, source` — playback of a registered asset

## Control curves

`{target, points: [(t, v)], interp: linear|exp|step|smooth, unit}`; points ascending in time. Targets: `gain` (dB), `pan`, `azimuth` (degrees) or an instrument/effect parameter name.

## Versioning and compatibility

- Additive, optional fields → minor bump; removals/renames/semantic changes → major bump with a migration function in `ir/migrate.py` and fixtures in `tests/fixtures/ir/`.
- Validation rejects unknown fields and dangling references (unknown instrument/bus).
- Compatibility tests load every stored fixture of earlier versions (introduced with the first schema change).

## Planned (tracked in Issues)

Spatial trajectories as 3-D points, per-event parameter curves, section/form structure, routing graph beyond bus chains, articulation vocabulary.

## Stems (standalone runtime)

A stem is the track rendered alone through its bus chain and bus gain ("solo-through-bus"). For linear bus chains the stems sum exactly to the mix (tested); for non-linear chains (e.g. `fx.saturate`) they do not, by definition.
