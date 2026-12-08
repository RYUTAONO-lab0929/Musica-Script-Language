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

The first four are frozen snapshots of schema 0.1.0 (loaded via the 0.1.0 → 0.2.0 migration); `param_control` is 0.2.0. Fixtures are not golden compiler output: do not regenerate
them when the compiler changes. When the schema version changes, keep these files and add
new fixtures for the new version (see docs/MUSIC_IR_SPEC.md "Versioning").

They were produced with (from the repository root):

```bash
uv run musica compile examples/hello.msc -o tests/fixtures/ir/hello.json
uv run musica compile tests/fixtures/ir/src/tone_only.msc -o tests/fixtures/ir/tone_only.json
uv run musica compile tests/fixtures/ir/src/azimuth_8ch.msc -o tests/fixtures/ir/azimuth_8ch.json
uv run musica compile tests/fixtures/ir/src/ratio_tuning.msc -o tests/fixtures/ir/ratio_tuning.json
uv run musica compile examples/param_control.msc -o tests/fixtures/ir/param_control.json   # schema 0.2.0
```
