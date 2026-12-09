# Evidence — #48 installed-plugin smoke tests (local_only run)

Date: 2026-12-09 · Machine: Apple Silicon (arm64), macOS 26.6 · Python 3.12 · pedalboard 0.9.16, PyObjC 13.1
(the host extras were installed from the local package cache; nothing was downloaded).
Result: **2 passed, 2 failed** (the failures are reported below and were not worked around).

The test is opt-in. It loads only the plugins named in `MUSICASCRIPT_SMOKE_TARGETS` (`name:format:role[:component]`). With that variable unset or empty it is skipped, and there are no default targets. `local_only` tests are also deselected by default (`addopts = ["-m", "not local_only"]`). The run recorded here is equivalent to:

```bash
MUSICASCRIPT_SMOKE_TARGETS="FM8:au:instrument,FM8:vst3:instrument:FM8,bx_saturator V2:vst3:effect,CardinalSynth:vst3:instrument" \
MUSICASCRIPT_SMOKE_EVIDENCE=plugin-smoke.jsonl \
  uv run pytest -m local_only -s tests/test_plugin_smoke_local.py
```

When it ran, the test still had these four as built-in defaults, and pytest had no `addopts`, so even a plain `pytest` on a Mac with the host extras installed loaded them. Review of #186 found this (blocker B1); the defaults have since been removed. Only name plugins you intend to load.

The user allowed the plugins already installed in the standard plugin folders (the ones Ableton Live scans) to be loaded for local tests.
Each plugin was found by `musica plugins discover` logic in those folders, registered in a temporary
`MUSICASCRIPT_HOME` (`system_plugins = true`), and rendered from a short MusicaScript piece
(3 s, 48 kHz, `seq [C4:1b, E4:1b, G4:1b, C5:2b]` at 120 bpm; effects get the notes from `synth.additive` through a
`bus = plugin.<id>()`). Every plugin job ran in a fresh worker process under `sandbox-exec`: writes only in
a temporary job directory, temporary HOME/TMPDIR/XDG dirs, allow-listed environment, no outbound IP, and
(after the first run, see below) no connection to the preferences daemon. No GUI was opened, no licence or
settings file was copied into the sandbox, and nothing on the content SSD was touched. No audio is committed.

| Plugin (vendor) | Format | Role | Outcome | Peak / RMS (dBFS) | Non-silent | Plugin job |
|---|---|---|---|---|---|---|
| FM8 (Native Instruments) | AU | instrument | **not loaded**: `AU could not be instantiated (OSStatus -3000)` | — | — | — |
| FM8 (Native Instruments GmbH) | VST3 | instrument | **rendered** (component `FM8` of a 2-plugin bundle); 954 parameters reported | −17.98 / −26.69 | 84 % of 1024-frame blocks | 23.6 s |
| bx_saturator V2 | VST3 | effect | **loaded, rendered digital silence** (12 parameters reported, output exactly 0) | — | 0 % | 0.2 s |
| CardinalSynth (free, GPL-3.0) | VST3 | instrument | **rendered**; 2117 parameters reported | −10.02 / −17.16 | 100 % | 23.8 s |

Duration 3.000 s, 2 channels, all output finite, −1 dBFS ceiling respected, no fallbacks, all notes on MIDI
channel 1 (no microtonal notes in this piece).

## What happened, per plugin

- **FM8 AU:** the component declares `sandboxSafe = false`. Under `sandbox-exec` AudioToolbox does not
  offer such components, so instantiation fails with -3000. Stopped here: the sandbox was not removed. ADR-0005 §4 now documents this.
- **FM8 VST3:** the first attempt failed with a host `ValueError`. Run inside the same sandbox, pedalboard said the
  bundle holds two plugins (`FM8`, `FM8 FX`); the host error now says so. With `component: "FM8"` it rendered sound that follows the notes (silent tail after the release).
  The output does not show whether FM8 ran licensed or in demo mode. Its licence state lives outside the sandbox and was not provided.
- **bx_saturator V2 VST3:** it loads and reports parameters, but its output is all zeros for a non-silent input.
  That is consistent with a missing licence or authorisation, which is not reachable from the temporary HOME. Stopped here, with no
  workaround. (Only the VST3 of this plugin is installed under that name; the AU folder holds an empty
  `bx_saturator V2.component` directory, plus a separate "UAD bx_saturator V2" by Universal Audio that was not tested.)
- **CardinalSynth VST3:** rendered. The output is non-silent for the whole 3 s, so the default patch makes sound by itself; this
  run does not show that the output follows the MIDI notes.

## Writes outside the sandbox (before/after listing)

Before and after each run, the newest files under `~/Documents`, `~/Library/Preferences`,
`~/Library/Application Support/Native Instruments` (plus Plugin Alliance, Cardinal and `~/Library/Audio`) were
listed and compared.

- **First FM8 VST3 run (profile without the preferences rule): one write.** A new file
  `~/Library/Preferences/com.native-instruments.FM8.plist` (1.1 kB: empty browser column settings) was created through
  `cfprefsd`, which the file-write rules do not cover (the gap that ADR-0005 already listed). It was **left in place** for the user to
  inspect or remove (`defaults delete com.native-instruments.FM8`).
- **Fix:** the sandbox profile now denies `mach-lookup` of `com.apple.cfprefsd.daemon` / `.agent`
  (`test_sandbox_blocks_preference_writes`). The Apple AU local tests (`tests/test_plugin_local.py`, 3 passed) and
  CardinalSynth still work with it.
- **Re-run of all four with the fix:** no change in `~/Documents`, the Native Instruments, Plugin Alliance or Audio
  folders; the FM8 preferences file was not touched (mtime unchanged). The only changed files in
  `~/Library/Preferences` were macOS system daemons' own (`com.apple.dataaccess.babysitter`,
  `com.apple.spotlightknowledged.pipeline`, `com.apple.DuetExpertCenter.AppPredictionExpert`), which change in the background
  with no plugin running too (they also changed during the earlier runs).

## Not covered

- An AU instrument from a third party (blocked by `sandboxSafe = false` under this confinement; see ADR-0005 §4 and §8 for the App Sandbox helper follow-up).
- Whether licensed plugins run in full or demo mode: licence state is deliberately not available in the sandbox.
- Ableton Live's own custom plugin folder: none is configured on this machine; its preference file is binary and is not parsed.
