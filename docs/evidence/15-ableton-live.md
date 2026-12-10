# Evidence: DoD 15 Ableton link verified on a real machine

The number in the file name is the Definition of Done row, not an issue number.
(`15-canon-fugue.md` is an older file from an earlier numbering of the table.)

Measured on 2026-12-10 on the development Mac, Ableton Live **12.4.16** (Suite app), with the
bridge from `main` at `9652684` plus the test fixes of this PR. Issues #24 (research/ADR) and
#25 (adapter). Decision record: [ADR-0004](../adr/0004-ableton-control-path.md).

## Setup (done by the user, with approval)

1. `musica ableton install-script --dest "$HOME/Music/Ableton/User Library/Remote Scripts"`
   added one new `MusicaScript` folder; the other Remote Script folders there were not touched.
2. The user restarted Live and selected **MusicaScript** as a Control Surface (Input/Output
   None). Live's `Log.txt` then showed `(MusicaScriptSurface) MusicaScript bridge listening on
   127.0.0.1:9201`, and `~/.musicascript/ableton/session-token` appeared with mode `0600`.
3. The dedicated test Set `MusicaScript-Test.als` (Live's default tracks, nothing else of
   value) was opened, and track 1 was renamed to `__MUSICASCRIPT_TEST_SET__`.

No existing music project was opened or changed. All writes went to the test Set.

## 1. Guard and token (ADR-0004 verification plan)

| Check | Result |
|---|---|
| `musica ableton check` with track 1 not yet renamed | `test Set guard: REFUSED (track 1 of the open Set is not named __MUSICASCRIPT_TEST_SET__)` (code `no_sentinel`) |
| `musica ableton check` after the rename | `bridge: 127.0.0.1:9201, Live 12.4.16` · `test Set guard: OK` |
| Request without token / with a wrong token (`test_request_without_token_is_refused`) | both answered `{"ok": false, "error": {"code": "auth"}}` and the connection was closed; the client raised `AuthError` |
| A new, unsaved Set open (`test_refuses_a_non_test_set`, `MUSICASCRIPT_ABLETON_SMOKE_NON_TEST=1`) | `musica ableton check`: `REFUSED (the open Set is not saved)`; `connect()` raised `NotTestSetError`; the read-only guarded command `verify_test_set` was answered `not_test_set` by the bridge. No write was sent to that Set. |

This also settles one [unverified] point of ADR-0004: `Song.file_path` **is** readable from a
Python Remote Script in Live 12.4.16 (the guard got past the file-name check and reported
`no_sentinel`, and reported `not_saved` for an unsaved Set).

## 2. Scripted smoke test (`test_verification_plan`)

`MUSICASCRIPT_ABLETON_SMOKE=1 uv run pytest -m local_only tests/test_ableton_local.py -s`,
second run (after the two test fixes below):

```json
{
  "live_version": "12.4.16",
  "capabilities": {
    "create_midi_track": true, "create_audio_track": true, "set_tempo": true,
    "set_signature": true, "undo": true, "create_midi_clip": true, "insert_device": true,
    "set_output_routing": true, "create_audio_clip": false, "write_automation": false,
    "tuning_system": false
  },
  "tracks": [4, 5],
  "clip": {"start": 8.0, "notes": 4},
  "device": {"name": "Operator", "params": 195},
  "set_param": {"name": "Transpose", "before": 0.0, "sent": -24.0, "readback": -24.0},
  "routing": "Main",
  "undo": true
}
```

`2 passed, 1 skipped` (the skipped one is the non-test Set check, run separately in §1).

Fixes to the test found by this run (the bridge itself needed none):

- The first run reported `"routing": "not_found: no unique output routing with that name"`: the
  test asked for `"Master"`, but Live 12 names the main output **`Main`**. The test now uses
  `"Main"`.
- The first run set `Transpose` to the middle of its range, 0.0, which was also its current
  value, so the read-back proved nothing. The test now sends a value away from the current one
  (here −24.0) and checks the read-back.

Observation, not yet explained: both runs created their tracks at indices 4 and 5, so the
tracks of the first run were gone after its final `undo`. Live seems to group the bridge's
changes into one undo step. This was not checked further (e.g. in Live's Edit menu).

## 3. `musica ableton build` from a MusicaScript source

A small piece with 12-EDO notes only (so every note can become a MIDI note):

```
piece "Live smoke" {
  meta { seed: 1, profile: "none" }
  tempo 100
  meter 4/4
  tuning edo(12, a4: 440hz)
  length 10s
  instrument keys = synth.fm(ratio: 2, index: 1.5)
  instrument low = synth.subtractive(cutoff: 800hz)
  part melody on keys { at 0b: seq [C4:1b, E4:1b, G4:1b, C5:1b, B4:2b, G4:2b] vel 0.7 }
  part bass on low { at 0b: seq [C2:4b, G2:4b] vel 0.8 }
}
```

`musica ableton build live_smoke.msc` → exit 0, `"ok": true`, `"aborted": null`. Operations
and Live's read-backs:

| Operation | Read-back |
|---|---|
| `set_tempo` 100 | 100.0 |
| `set_signature` 4/4 | [4, 4] |
| `create_track` midi `melody` | index 12, name `melody` |
| `insert_device` Operator on `melody` | Operator at device index 0 |
| `create_midi_clip` on `melody`, beat 0, 8 beats, 6 notes | start 0.0, length 8.0, `note_count` 6 |
| `create_track` midi `bass` | index 13, name `bass` |
| `insert_device` Analog on `bass` | Analog at device index 0 |
| `create_midi_clip` on `bass`, beat 0, 8 beats, 2 notes | start 0.0, length 8.0, `note_count` 2 |

Degradations reported: `synth.fm` approximated by Operator and `synth.subtractive` by Analog,
parameters not transferred. Nothing else was dropped.

Two repository examples were also built into the test Set (`examples/hello.msc`,
`examples/sakamoto_principles.msc`). Both returned `"ok": true` with tempo, meter, tracks and
devices set, and wrote **no** MIDI clips: their pitched parts contain notes 50 and 19 cents off
the 12-semitone grid, which the adapter reports as a `microtonal` Degradation instead of
rounding (the render-to-audio fallback of ADR-0004 is not implemented). Buses, effects,
control curves (automation) and synth gestures were reported as Degradations as documented.

## What this does not show

- Nobody listened to the Live result; sound in Live was not checked.
- Audio clips, automation, return tracks/effects and Live's tuning system are not supported by
  the bridge (`capabilities` says so); they stay Degradations.
- Saving and rendering stay manual in Live.
- One Live version (12.4.16) on one Mac. The Remote Script API is undocumented by Ableton, so a
  Live update can break the bridge; `musica ableton check` and this smoke test are the check.
