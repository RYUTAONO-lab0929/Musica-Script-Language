# Evidence — DoD 13/14: owned commercial plugins on the real machine (#48, #211)

Date: 2026-12-09 · Machine: Apple Silicon (arm64), macOS 26.6 (build 25G70) · Python 3.12 · PyObjC 13.1 (`au` extra)
Result: **DoD 14 done** (an owned (user-licensed) commercial AU effect rendered a MusicaScript piece through the
sandboxed plugin path). **DoD 13 done by user decision (2026-12-10)**: the FM8 VST3 run from #48 counts;
see section 4. No AU instrument rendered: none installed declares `sandboxSafe = true`.

Ground rules for every run (the user's conditions): the plugins are the user's own installed ones; each
plugin job ran in a fresh worker under `sandbox-exec` (writes only in a temp job dir, temp HOME/TMPDIR,
no outbound IP, no preferences / clipboard / keychain (SecurityServer) / DNS daemons); the parent process
also ran with a temp HOME and a temp `MUSICASCRIPT_HOME`; no licence, preset or settings file was copied
into the sandbox; no licence check was bypassed; nothing was written to the real `~/Library`. The Komplete
SSD was not mounted, so only the system AU folder was used. No audio is committed; renders were deleted
after measurement.

## 1. Sandbox-safe candidates (read-only scan)

`AudioComponents` entries of every `Info.plist` under the system `Components` folder were read with
`plistlib` (282 entries). Only these declare `sandboxSafe = true`:

| Product (vendor) | Type | Commercial? |
|---|---|---|
| Eos 2 (Audio Damage) | `aufx` reverb | commercial, licensed |
| Other Desert Cities (Audio Damage) | `aufx` delay | commercial, licensed |
| Relay (iZotope) | `aufx` utility | uncertain: free iZotope utility, shipped with its commercial bundles |
| Melodya (MusicDevelopments) | `aumi` MIDI effect | uncertain; not an audio effect or instrument, not tested |
| Apple AES3 decoder | `adec` codec | system codec, not a plugin |

**No `aumu` instrument is sandbox-safe.** Every AU instrument in the folder (Native Instruments,
Arturia, Output, Soundpaint, ACE Studio, Minimal, Limo, BEATSURFING, G-Sonique) has the key absent or
`false`, as do all Universal Audio, Native Instruments, Output, Xfer and Kazrog effects.

## 2. Smoke test (`tests/test_plugin_smoke_local.py`, `SubprocessExecutor`)

```bash
uv venv <scratch>/au-venv --python 3.12
VIRTUAL_ENV=<scratch>/au-venv uv pip install -e ".[au]" pytest hypothesis==6.127.4
MUSICASCRIPT_SMOKE_TARGETS="Eos 2:au:effect,Other Desert Cities:au:effect,Relay:au:effect" \
MUSICASCRIPT_SMOKE_EVIDENCE=<scratch>/smoke.jsonl \
  <scratch>/au-venv/bin/python -m pytest -m local_only -s -p no:cacheprovider tests/test_plugin_smoke_local.py
# 3 passed in 24.48s
MUSICASCRIPT_SMOKE_TARGETS="OTT:au:effect" ... (same command)
# 1 failed (expected, see below)
```

Each command ran under a hard wall-clock cap with its process group killed afterwards.

| Plugin | `sandboxSafe` | Outcome | Peak / RMS (dBFS) | Non-silent | Params reported | Plugin job |
|---|---|---|---|---|---|---|
| Eos 2 (Audio Damage) | true | **rendered**, no fallbacks | −2.98 / −14.83 | 100 % | 16 | 0.40 s |
| Other Desert Cities (Audio Damage) | true | **rendered**, no fallbacks | −1.00 / −13.18 | 100 % | 108 | 0.39 s |
| Relay (iZotope) | true | **rendered**, no fallbacks | −1.89 / −13.16 | 90.7 % | 17 | 0.49 s |
| OTT (Xfer, freeware) | absent | **failed cleanly**: `AU could not be instantiated (NSOSStatusErrorDomain -3000)` | — | — | — | whole test ≈ 4 s |

All renders: 3.000 s, 2 channels, finite, ≤ −1 dBFS, `au_loaded_in_process: true`, backend
`avfoundation`. The non-sandbox-safe AU did not hang: the AVFoundation host got −3000 back at once,
well inside its 20 s instantiate timeout, and the render failed with `RenderError` (no fallback, no
workaround).

**#211 item 2 (SecurityServer deny with a licensed plugin):** the current profile, which denies
`com.apple.SecurityServer`, rendered both licensed Audio Damage effects with sound. The deny therefore does
not break these licensed plugins, so the rule stays. The comparison run *without* the deny was not
made: it is only needed if the deny breaks a plugin, and lifting it would let a plugin write keychain items
into the real `~/Library`.

## 3. Real piece through Eos 2 (DoD 14)

An 8 s piece: a staccato additive-synth melody routed to `bus space = plugin.<Eos 2 AU id>(component: "Eos 2")`
(factory default state, no parameters set), plus a dry additive bass. The bypass render is the same file
with that bus replaced by `fx.gain(level: 0dB)`. Both were rendered with the CLI and measured with
`musicascript.analysis.analyze` and `musicascript.analysis.loudness.loudness`.

```bash
HOME=<scratch>/home MUSICASCRIPT_HOME=<scratch>/mshome TMPDIR=<scratch>/tmp   # config: system_plugins = true
musica assets scan
musica plugins discover --json          # Eos 2 AU id
musica render wet.msc -o <scratch>/wet.wav --report <scratch>/wet.json
musica render dry.msc -o <scratch>/dry.wav --report <scratch>/dry.json
```

| Metric | Eos 2 (wet) | Bypass (dry) |
|---|---|---|
| Duration / channels | 8.000 s / 2 | 8.000 s / 2 |
| Peak / true peak (dBFS) | −1.36 / −1.36 | −1.00 / −0.99 |
| RMS (dBFS) | −12.11 | −12.10 |
| Integrated loudness (LUFS) | −10.61 | −10.73 |
| Loudness range (LU) | 0.62 | 0.71 |
| Spectral centroid (Hz) | 537 | 586 |
| Stereo correlation L/R | 0.886 | 1.000 |
| Side (L−R)/2 RMS (dBFS) | −24.29 | silent (exactly 0) |
| Onsets detected | 15 | 14 |
| Plugin report | `plugin_isolation` = sandboxed worker, `fallbacks: []`, 16 params reported, job 0.40 s | standalone, no plugins |

Proof the effect changed the signal: wet − dry has RMS −19.70 dBFS and peak −4.79 dBFS (the files are
not identical). The dry mix is exactly mono, while the Eos 2 mix has a side signal at −24.3 dBFS and
L/R correlation 0.886, i.e. a stereo reverb from a mono source. The centroid drops by about 50 Hz.

The output does not show whether Eos 2 ran licensed or in a demo mode. Its licence state was not
provided to the sandbox, and nothing was done to change that.

## 4. DoD 13: FM8 VST3, accepted by the user

**Update 2026-12-10.** The user decided that the FM8 VST3 render below counts for DoD 13. What that run
shows, and what it does not:

- It is the user's own installed FM8 (Native Instruments), VST3 component `FM8`, loaded through the VST3
  host path (pedalboard) inside `sandbox-exec` with a temp HOME ([48-plugin-smoke.md](48-plugin-smoke.md)).
- It rendered sound that follows the notes (peak −17.98 dBFS, RMS −26.69 dBFS, sound in 84 % of
  1024-frame blocks, silent tail after the release).
- **Licensed or demo mode is unknown.** The output does not show it, the licence state was not provided
  to the sandbox, and nothing was done to find out or to change it. No licence check was bypassed.
- The first FM8 VST3 attempt (with an older sandbox profile) created
  `~/Library/Preferences/com.native-instruments.FM8.plist` through `cfprefsd`; it was later removed with
  the user's OK. The sandbox profile now denies `cfprefsd` (PR #186), and the re-run with that profile
  changed nothing in `~/Documents` or the plugin vendors' folders, and did not touch that file.
- No AU instrument has rendered. The routes below stay open for that.

### Earlier analysis (2026-12-09)

There is no sandbox-safe AU instrument on this machine, and AudioToolbox will not open a
non-sandbox-safe component for a `sandbox-exec` process (ADR-0005, #211). No AU instrument was rendered.
The earlier #48 run (`docs/evidence/48-plugin-smoke.md`) rendered the FM8 **VST3** under the same
sandbox, but it could not tell licensed from demo mode, and it is not counted here. Options:

1. **The Komplete SSD** (not mounted today). Its NI AUs are probably not sandbox-safe either, since
   none of the NI AUs in the system folder are. Its VST3 versions go through the VST3 path below.
2. **A VST3 host path** (pedalboard, `plugins` extra): VST3 has no `sandboxSafe` gate. An instrument
   rendered this way, with a check that the output follows the notes and an answer on licensed vs. demo
   state that does not bypass anything, would close DoD 13.
3. **An App Sandbox helper with the `audio-unit-host` entitlement** (ADR-0005 decision 8 follow-up):
   the only route for non-sandbox-safe AUs that keeps them confined. Out-of-process AU loading is not an
   option, because it runs the plugin outside our sandbox.

## Writes outside the sandbox

After the runs, the files changed in the last 40 minutes under `~/Library/Preferences`, `~/Library/Audio` and
`~/Documents` were listed. None was written during these runs (all plugin loads were after 22:00 local). Native
Instruments preference files there carry a 21:41 timestamp from before this session, and no NI plugin
was loaded here.
