# Music IR fixtures

Stored Music IR documents used by `tests/test_ir_tooling.py`. Every `*.json` file here must
load through `musicascript.ir.load_ir` (migrate, then validate), round-trip unchanged, contain
no filesystem paths, and render to non-silent audio with the standalone runtime.

| Fixture | Source | Covers |
|---|---|---|
| `hello.json` | `examples/hello.msc` | notes, chord, `tone`, curves, bus chain, 12-EDO with cents |
| `tone_only.json` | `src/tone_only.msc` | `synth` events only (no notes), no tempo/meter declared |
| `azimuth_8ch.json` | `src/azimuth_8ch.msc` | 8 output channels, `azimuth` curve, `repeat` |
| `ratio_tuning.json` | `src/ratio_tuning.msc` | 7-step `ratios` tuning addressed by `^n` degrees, 7/8 meter |
| `param_control.json` (0.2.0) | `examples/param_control.msc` | continuous instrument-param curves, bus effect-param curves (`Bus.controls`) |
| `spatial_ring.json` (0.3.0) | `examples/spatial_ring.msc` | `ring8` speaker layout, `azimuth`/`distance`/`elevation` trajectories |
| `audio_material.json` (0.4.0) | `src/audio_material.msc` | audio events: onset / count / times slices, reverse, loop with crossfade, varispeed, stretch, pitch (cents and ratio), gain, fades, `speakers stereo` |
| `form_and_chance.json` (0.5.0) | `examples/form_and_chance.msc` | `form` (sections, repeats), per-note `params`, seeded `choose` (seed 1) |
| `meta_lists.json` (0.6.0) | `src/meta_lists.msc` | `meta` lists of strings (`style`, `tags`) next to a numeric `range` list |

The first four are frozen snapshots of schema 0.1.0, `param_control` of 0.2.0 and `spatial_ring` of 0.3.0 and `audio_material` of 0.4.0 and `form_and_chance` of 0.5.0 (all loaded via the migration chain); `meta_lists` is 0.6.0. The `audio_material` asset ids are placeholders: `tests/test_ir_tooling.py` renders it with a synthetic loader. Fixtures are not golden compiler output: do not regenerate
them when the compiler changes. When the schema version changes, keep these files and add
new fixtures for the new version (see docs/MUSIC_IR_SPEC.md "Versioning").

They were produced with (from the repository root):

```bash
uv run musica compile examples/hello.msc -o tests/fixtures/ir/hello.json
uv run musica compile tests/fixtures/ir/src/tone_only.msc -o tests/fixtures/ir/tone_only.json
uv run musica compile tests/fixtures/ir/src/azimuth_8ch.msc -o tests/fixtures/ir/azimuth_8ch.json
uv run musica compile tests/fixtures/ir/src/ratio_tuning.msc -o tests/fixtures/ir/ratio_tuning.json
uv run musica compile examples/param_control.msc -o tests/fixtures/ir/param_control.json   # schema 0.2.0
uv run musica compile examples/spatial_ring.msc -o tests/fixtures/ir/spatial_ring.json     # schema 0.3.0
uv run musica compile tests/fixtures/ir/src/audio_material.msc -o tests/fixtures/ir/audio_material.json  # 0.4.0
uv run musica compile examples/form_and_chance.msc -o tests/fixtures/ir/form_and_chance.json  # schema 0.5.0
uv run musica compile tests/fixtures/ir/src/meta_lists.msc -o tests/fixtures/ir/meta_lists.json  # schema 0.6.0
```
