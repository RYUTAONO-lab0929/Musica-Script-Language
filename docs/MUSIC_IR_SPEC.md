# Music IR Specification — schema 0.1.0

Implementation: [`src/musicascript/ir/models.py`](../src/musicascript/ir/models.py) (Pydantic v2, `extra="forbid"`, frozen).
JSON Schema: [`schemas/music-ir-0.1.0.json`](../schemas/music-ir-0.1.0.json), generated from `MusicIR.model_json_schema()` by
[`ir/schema.py`](../src/musicascript/ir/schema.py) (sorted keys, 2-space indent, plus `$schema` = JSON Schema 2020-12 and
`x-schema-version`). Regenerate with `uv run musica schema -o schemas/music-ir-0.1.0.json`; `musica schema` without `-o`
prints it. `tests/test_ir_tooling.py` and a CI step fail if the committed file differs from the generated schema.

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

`plugin.<registry id>` devices (track instruments and bus effects) are rendered by `runtime.plugin` (ADR-0005). Their `params` keys must be keys the real plugin reported at run time (recorded only in the local registry); values must lie inside the reported range. `component` (string) is reserved: it picks one AU component / VST3 sub-plugin of a bundle. Track control curves whose `target` is a plugin parameter key become continuous plugin automation.

## Events (discriminated by `kind`)

- `note`: `start, dur, freq, label?, velocity, source`
- `synth`: `start, dur, freq?, velocity, params, source` — sound without note semantics (noise, textures, drones)
- `audio`: `start, dur, asset, offset, rate, velocity, source` — playback of a registered asset

## Control curves

`{target, points: [(t, v)], interp: linear|exp|step|smooth, unit}`; points ascending in time. Targets: `gain` (dB), `pan`, `azimuth` (degrees) or an instrument/effect parameter name.

## Versioning and compatibility

- Additive, optional fields → minor bump; removals/renames/semantic changes → major bump with a migration function in `ir/migrate.py` and fixtures in `tests/fixtures/ir/`.
- Validation rejects unknown fields and dangling references (unknown instrument/bus).
- Loading: `musicascript.ir.load_ir(text)` parses JSON, runs `migrate()` and validates with `MusicIR`. Use it for any
  stored or externally supplied IR; `MusicIR.from_json` validates only the current version.
- Migration: [`ir/migrate.py`](../src/musicascript/ir/migrate.py) holds `MIGRATIONS`, a registry
  `version -> Migration(to_version, step)`. `migrate(data)` returns a migrated deep copy, walking steps until a
  terminal entry (`to_version == version`), which must be the current `SCHEMA_VERSION`. In 0.1.0 the only entry is the
  0.1.0 identity. Versions newer than the build, unknown versions, missing/non-string `schema_version`, non-object input
  and broken or cyclic chains raise `MigrationError`.
- Fixtures: [`tests/fixtures/ir/`](../tests/fixtures/ir/) stores frozen 0.1.0 documents (`hello`, `tone_only`,
  `azimuth_8ch`, `ratio_tuning`; sources and regeneration commands in its README). Tests load every fixture through
  `load_ir`, check round-trip equality, check that no string looks like a filesystem path, and render each with the
  standalone runtime at 22050 Hz, requiring non-silent output within -1 dBFS. On a schema change keep the old fixtures
  (they become the compatibility set) and add fixtures for the new version.

## Planned (tracked in Issues)

Spatial trajectories as 3-D points, per-event parameter curves, section/form structure, routing graph beyond bus chains, articulation vocabulary.

## Stems (standalone runtime)

A stem is the track rendered alone through its bus chain and bus gain ("solo-through-bus"). For linear bus chains the stems sum exactly to the mix (tested); for non-linear chains (e.g. `fx.saturate`) they do not, by definition.
