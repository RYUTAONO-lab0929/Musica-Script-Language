# Evidence — #23 plugin runtime (local_only run)

Date: 2026-12-09 · Machine: Apple Silicon (arm64), macOS 26.6 · Python 3.12 · `uv sync --extra au`
Command: `uv run pytest -m local_only -s tests/test_plugin_local.py` → **3 passed** (~32 s).
Re-run 2026-12-09 after review fixes: every plugin job ran in a worker under `sandbox-exec` (writes only in a temp job dir, no outbound IP); only macOS system AUs were loaded.

Plugins were chosen automatically at run time from the macOS system components folder:
**an Apple AU instrument** (first bundled `aumu` that produced sound) and **an Apple AU effect**
(first bundled `aufx` with a writable parameter that audibly changes the output). Their names,
parameters and paths were recorded only in a temporary local registry, not in the repository.
Host: AVAudioEngine offline manual rendering via PyObjC (ADR-0005).

| Check | Measured |
|---|---|
| Render (3.0 s, 48 kHz, stereo; 4 notes incl. one +50 cent note) | 144 000 frames, finite, peak −47.11 dBFS, RMS −52.33 dBFS, 3.66 s wall clock |
| Instrument | 4 parameters reported by the plugin; all notes on MIDI channel 1 (`channels_used: [1]`); the one non-overlapping +50 cent note bent on channel 1 and reset; 0 overlapping bent notes, 0 stolen voices; job 0.47 s |
| Effect | 41 parameters reported by the plugin; 1 set from the IR; job 0.38 s |
| −1 dBFS ceiling, effect param at its reported max | pre-ceiling peak **+12.89 dBFS** → safety gain −13.89 dB → output peak **−1.00 dBFS** |
| Same, param at its reported min | pre-ceiling peak −107.1 dBFS, no gain change |
| Continuous automation (min → max curve on the effect param, 64-frame control grid) | RMS diff vs static-min render: start 0.0, end 3.357; vs static-max render: start 3.355, end 0.0 |

Also measured (not part of the test suite, see ADR-0005): pedalboard 0.9.16 and 0.9.26 hung
(> 60 s, killed) when loading a system AU that `auval` validated in < 1 s.
