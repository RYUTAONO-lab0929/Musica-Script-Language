# ADR-0005: Plugin host for the VST3/AU runtime (`runtime/plugin`)

Date: 2026-12-09 · Status: accepted (AU path measured on the development Mac; VST3 path implemented but not yet exercised against a real VST3)

## Context

MS-050 (#23) must render Music IR through one owned instrument and one owned effect, offline,
on the development Mac (Apple Silicon, arm64; macOS reported by Python as Darwin 25.6). MusicaScript is
**MIT**. Spec §H asks us to compare hosts on license, Apple Silicon, offline rendering and
VST3/AU support, and the project rules forbid GPL code in core modules.

### Options (license data from PyPI metadata / vendor pages, accessed 2026-12-08/09)

| Option | License | Apple Silicon | Offline render from Python | VST3 | AU | Measured here |
|---|---|---|---|---|---|---|
| **pedalboard** (Spotify) | **GPL-3.0** (PyPI classifier) | arm64 wheels (cp312) | yes (`process`, MIDI list for instruments) | yes | yes | VST3: an open-source VST3 loaded in ~10.7 s. **AU: loading a system AU hung > 60 s with 100 % CPU in native code, on both 0.9.16 (pinned) and 0.9.26 (latest)**, while `auval` validated the same AU in < 1 s |
| **DawDreamer** | **GPL-3.0** (PyPI classifier) | arm64 wheels (cp311–313) | yes (render graph) | yes | yes (macOS) | not installed (not needed after the AU result below) |
| **Own JUCE-based host** | JUCE 8: AGPL-3.0 or paid commercial licence | yes | yes (we would write it) | yes | yes | not attempted: needs a C++ build, plus AGPL or a paid licence |
| **Apple AVAudioEngine via PyObjC** | PyObjC: **MIT**; AVFoundation is part of macOS | yes (native) | yes: `enableManualRenderingMode(.offline)` | **no** | yes (v2 + v3) | **works**: Apple AU instrument + Apple AU effect loaded, rendered and automated offline (numbers in the PR / `docs/evidence`) |
| **Max / Max for Live** | proprietary | yes | no headless offline render from Python | via Live | via Live | — |
| **Ableton Live** (ADR-0004) | proprietary | yes | **no** render/export in the LOM (ADR-0004) | yes | yes | — |

Both Python VST3 hosts available today (pedalboard, DawDreamer) are GPL-3.0. A JUCE host
would be AGPL-3.0 or need a paid licence (forbidden: no paid software).

## Decision

1. **Interface first.** `musicascript.runtime.plugin` defines a host-neutral backend protocol
   (`PluginBackend.load(spec) -> LoadedPlugin` with `parameters()`, `render_instrument()`,
   `process_effect()`). Core modules (`lang`, `ir`, `runtime.standalone`, `assets`, `cli`,
   and `runtime.plugin` itself) import **no** host library; a test enforces this.
2. **AU backend: AVAudioEngine through PyObjC (MIT)** — optional extra `musicascript[au]`
   (`pyobjc-framework-AVFoundation`, macOS only). This is the default for `au` registry assets.
3. **VST3 backend: pedalboard (GPL-3.0)** — optional extra `musicascript[plugins]`, imported
   only inside the plugin worker process when a `vst3` asset is rendered. Installing that
   extra is the user's choice; the MIT code of MusicaScript does not depend on it. Anyone
   distributing an environment that includes pedalboard must follow the GPL-3.0 for that
   combination. DawDreamer would be equivalent (also GPL-3.0) and is not added.
4. **Process isolation.** Every plugin job (load → enumerate parameters → bind → render) runs
   in a fresh worker process with the remaining wall-clock budget as its timeout. A plugin
   that hangs (e.g. waiting for an authorization dialog) or crashes is killed and reported as
   unavailable; it can never hang or crash the renderer.
5. **MIDI is internal only.** The IR keeps Hz. The runtime maps each note to the nearest
   12-EDO key plus a per-note-channel pitch bend (bend range assumed ±2 semitones, the GM
   default — reported, not verified per plugin). MIDI never appears in the IR.
6. **Parameters are never invented.** Parameter keys/ranges/units come from the loaded
   plugin at run time, are stored only in the local registry (`~/.musicascript` /
   `MUSICASCRIPT_HOME`), and IR params/curves that the plugin did not report, or values
   outside the reported range, are compile-like errors (no fallback).
7. **Unavailable ≠ silent.** Default: fail with a diagnostic. `--plugin-fallback standalone`
   substitutes `synth.sine` / bypasses the effect and lists each substitution in the report.

## Consequences

- AU instruments/effects work on macOS with MIT-only dependencies; VST3 needs the GPL extra.
- The VST3 path is implemented but **not exercised against a real VST3 in this change**: the
  open-source VST3 that loaded wrote its own settings file on load, so it was not used for
  tests (we load plugins read-only and do not touch user files). Commercial VST3s (e.g.
  instruments needing activation) are untested; they are expected to be killed by the
  timeout if they wait on a dialog.
- AU support in pedalboard should be re-checked on future releases; if it is fixed, nothing
  changes for users of the AVAudioEngine backend.
- Automation is sampled every 64 frames (≈1.3 ms at 48 kHz) for AU and every 512 frames
  for the pedalboard backend. IR 0.1.0 has no control curves for bus effects, so plugin
  effect automation is reachable through the runtime API but not yet from the language.
- Plugin instrument output is stereo; on non-stereo pieces it is downmixed and spatialised
  like standalone stereo voices. Plugin effects support 1- and 2-channel pieces only.
