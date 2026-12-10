# ADR-0004: Ableton Live control path for the Ableton runtime adapter

Date: 2026-12-08 · Status: accepted 2026-12-10 (live smoke test passed on Live 12.4.16 — [evidence](../evidence/15-ableton-live.md); `Song.file_path` is readable from the Python Remote Script)

## Context

> **Update 2026-12-10:** the live smoke test has now run on Live 12.4.16. For path B (our own
> Remote Script) tracks, arrangement MIDI clips with notes, `insert_device`, parameter control
> with read-back, output routing, undo and reading `Song.file_path` were exercised against Live;
> see [evidence/15-ableton-live.md](../evidence/15-ableton-live.md). The text and table below are
> the pre-test research and are kept as they were.

MS-052 (#25) builds `musicascript.runtime.ableton`, which must turn a Music IR document into
tracks, clips, devices and automation in Ableton Live 12 on the development Mac (the installed
app is named `Ableton Live 12 Suite.app`; the edition is inferred from the app name only
**[unverified]**). The
adapter sits on the runtime side of the `lang → IR ← runtime` boundary (ADR-0001): it reads IR
only, never the language.

Inventory measured on this machine on 2026-12-08 (read-only; details and method in
`docs/RESEARCH.md` §4):

- Ableton Live **12.4.16** (build 2026-10-30), universal binary (`x86_64 arm64`).
- Max for Live runtime present: Live bundles Max **9.1.5** (universal); a separate Max.app
  **9.1.4** is also installed. (That Suite includes Max for Live is **[unverified]** — see [10];
  the bundled Max inside the app was measured.)
- Third-party Remote Scripts (control surface scripts) are already installed. Their names are
  not recorded here; what matters for this decision is that some listen on local TCP/UDP ports
  that our bridge must not reuse (see Decision 1).
- **Live was not running** during this research, and no bridge port was listening. Therefore
  **no capability below has been exercised against Live on this machine yet.** Everything in the
  capability table comes from primary documentation and is marked as such. Running the live
  smoke test is the first task of #25 (see "Verification plan").

### Candidate paths compared (sources accessed 2026-12-08)

Legend: **doc** = stated in the primary source listed; **[unverified]** = not confirmed in a
primary source or not measured; **—** = not mentioned in the primary source.

| Capability | A. Live Object Model via Max for Live (JS / `live.object`) | B. Own Python Remote Script + local socket | C. AbletonOSC | D. LivePilot (MCP) | E. Producer Pal (MCP + REST) |
|---|---|---|---|---|---|
| Create MIDI/audio/return tracks | doc (`Song.create_midi_track`, `create_audio_track`, `create_return_track`) [1] | same LOM calls from Python [unverified — Python API undocumented by Ableton] | doc [5] | — (clip/note editing described) [6] | doc [8] |
| Create clips + write notes | doc (`Clip.add_new_notes`, probability, velocity_deviation, release_velocity) [3] | same [unverified] | doc (`/live/clip_slot/create_clip`, `/live/clip/add/notes`) [5] | doc (notes/clips) [6] | doc [8] |
| Arrangement placement | doc (`Track.create_midi_clip(start_time, length)`, `create_audio_clip(file_path, position)`, `duplicate_clip_to_arrangement`) [2] | same [unverified] | read-only arrangement getters [5] | arrangement editing described, placement detail — [6] | doc (place/move/split/duplicate) [8] |
| Load native devices | doc (`Track.insert_device(name, index)`, Live 12.3+, native devices only) [2] | same [unverified] | — [5] | doc (browser + atlas) [6] | doc [8] |
| Load plug-ins / samples from the browser | no Browser class in LOM index [4] | reference projects load browser items from a Remote Script [7] → [unverified API] | — | doc [6] | doc (browser search; plug-in list 12.4+) [8] |
| Device parameter control | doc (`DeviceParameter`) [4] | same [unverified] | doc [5] | doc [6] | doc; third-party plug-in full control needs its remote script + Live 12.4+ [8] |
| Automation | clip: only `clear_envelope` / `clear_all_envelopes` documented on Clip page [3]; envelope writing [unverified] | [unverified] | — | partially described [6] | doc (clip envelopes; arrangement "with limits"; needs its remote script) [8] |
| Routing | doc (input/output routing type/channel get/set) [2] | same [unverified] | doc [5] | doc [6] | doc [8] |
| Tuning (non-12-EDO) | doc (`TuningSystem.note_tunings`, `reference_pitch` settable; no create/load function) [9] | same [unverified] | — | — | — |
| Record | doc (`record_mode`, `trigger_session_record`) [1] | same [unverified] | doc [5] | `capture_audio` [6] | — |
| Render / export audio | **none** in LOM (`Song` has no save/export) [1] | none known [unverified] | — | — | — |
| Save the Set | **none** (`Song.file_path` is get-only) [1] | none known [unverified] | — | — | — |
| Undo | doc (`Song.undo`/`redo`) [1] | same [unverified] | — | doc (`undo` tool) [6] | — |
| License | Ableton/Cycling '74 runtime, our code under our license | our code; Ableton's Remote Script API is undocumented | MIT [5] | **BSL 1.1** (not open source; MIT on change date 2030-04-13) [6][6a] | MIT; name is a trademark [8] |
| User install steps | load an .amxd device into each Set [unverified — design assumption, not from a cited page] | copy script folder once + select it as Control Surface (same procedure documented for AbletonOSC [5] and ableton-mcp [7]) | copy script + select Control Surface [5] | `npx livepilot --setup` (Node 18+, Python 3.12+) [6] | drag `Producer_Pal.amxd` into Set; Node 20+; Live 12.3+ [8] |
| Apple Silicon | Live and bundled Max are universal binaries (measured); device runs natively on arm64 [unverified] | Live is universal (measured); script runs in Live's embedded Python [unverified] | not stated [5] | not stated [6] | not stated [8] |

Notes:
- Paths C–E describe themselves as a Remote Script and/or Max for Live device [5][6][8]; that
  they expose the same object model and semantics as the LOM reference [1]–[4], [9] is
  **[unverified]**. We found no Ableton-published reference for the Python Remote Script API
  (absence not proven → **[unverified]**), so its stability across Live updates is unknown.
- No path offers audio export or Set save. Render and save remain user actions (or the
  standalone runtime renders, ADR-0002).

## Decision

1. **Primary path — own minimal Python Remote Script ("MusicaScript bridge") + localhost
   socket.** A small Remote Script, kept in this repo under `integrations/ableton/` (in #25),
   installed into `~/Music/Ableton/User Library/Remote Scripts/MusicaScript/`. It listens on
   `127.0.0.1` only, on a configurable port that avoids ports used by other bridges: 11000/11001
   (AbletonOSC [5]) and 9877/9878 (defaults seen in locally installed third-party bridge code,
   measured 2026-12-08). It accepts newline-delimited JSON commands from a **fixed allow-list**
   (no `eval`, no arbitrary LOM path calls), executes them on Live's main thread, and returns
   results with LOM ids.

   - **Per-session auth token (required).** On start the bridge generates a random token
     (≥ 32 bytes from a CSPRNG) and writes it to `~/.musicascript/ableton/session-token` with
     file mode `0600` (outside git). Every request must carry it; the bridge compares in constant
     time and closes the connection on a missing or wrong token before executing anything. The
     token changes whenever Live/the script restarts. Whether a Remote Script can write that file
     is **[unverified]** and is checked in the smoke test; if not, the adapter generates the token
     and the user pastes it once per session into a bridge-side config (decided in #25).
   - **Dedicated test Set only.** The bridge and the adapter refuse every write unless the open
     Set is the configured MusicaScript test Set (see "Test Set guard" below).
   Reasons: one-time setup that works for any Set; arrangement placement, native device insert,
   parameters and routing use LOM calls documented in [1]–[3]; no Node runtime; no license
   constraint (unlike BSL LivePilot); no third-party protocol we do not control; deterministic
   and testable via a fake backend in CI.

2. **Fallback — Producer Pal REST API** (MIT, Max for Live, Live 12.3+ [8]). Used if the
   bridge script cannot do something reliably (notably automation writing and browser/plug-in
   loading, which Producer Pal documents [8]). Implemented as a second `LiveBackend`; it is not
   required for v1. It must pass the same Test Set guard; whether Producer Pal's API can report
   the Set name/path or track names is **[unverified]** — if it cannot, this backend refuses to
   run. Whether its REST API supports authentication is **[unverified]**; if it does not, it is
   used only with explicit per-session user opt-in.

3. **Zero-install degradation — file hand-off.** When no backend is reachable, the adapter
   exports MIDI (via `export/`) and WAV stems (standalone runtime) plus a placement report the
   user can drag into Live. This never claims that Live was controlled.

4. **Not chosen as runtime dependencies:** LivePilot (BSL 1.1; fine as a developer's
   interactive tool, not something MusicaScript ships against); AbletonOSC (no device loading,
   no arrangement clip creation, no automation per its README [5]); writing `.als` files
   directly (undocumented format) — deferred; a pure Max for Live JS device (A) — the bridge
   reaches the same LOM without requiring a device in every Set, and LOM has no browser
   access [4]. A remains an option for audio-rate features later.

### Microtonal pitch (IR stores Hz)

The adapter must not silently round. Per track it chooses and reports one strategy:
(a) every note within ±1 cent of 12-EDO A4=440 → plain MIDI notes; (b) a Live tuning system is
already loaded in the test Set → set `TuningSystem.note_tunings` / `reference_pitch` [9]
(whether third-party plug-ins follow Live tuning is **[unverified]**); (c) otherwise render the
track with the standalone runtime and place it as an arrangement audio clip
(`Track.create_audio_clip`) [2]. Per-note pitch bend / MPE through the API is **[unverified]**
and not relied on.

### Test Set guard

`connect()` must verify, before any write, that the open Set is the configured test Set, and
fail closed (raise `NotTestSetError`, perform no write) otherwise. Both checks must pass:

1. **File marker:** `Song.file_path` (get-only in the LOM [1]) is non-empty and its file name
   equals the configured test Set name from `~/.musicascript/config` (e.g.
   `MusicaScript-Test.als`). An unsaved/untitled Set fails. (Implementation note, #25: the
   name is read from `~/.musicascript/ableton/bridge.json`, next to the session token.)
2. **Sentinel track:** a track named exactly `__MUSICASCRIPT_TEST_SET__` exists at index 0.

The guard is re-checked at the start of every write batch (the user may switch Sets between
calls). The bridge enforces the same check server-side, so a client bug cannot bypass it.

### Minimal adapter interface (for #25)

Two layers, keeping the mapping pure and testable:

```python
# runtime/ableton/plan.py — pure, no I/O
def plan_from_ir(ir: MusicIR, caps: Capabilities) -> LivePlan: ...
# LivePlan = tempo/meter ops, tracks (kind, name, device refs), clips (track, start_beat,
# length_beats, notes | audio asset id), params, automation, routing, plus a list of
# Degradations (e.g. "track 'drone': microtonal → rendered audio").

# runtime/ableton/backend.py — one implementation per control path
class LiveBackend(Protocol):
    def connect(self, token: str, test_set: TestSetMarker) -> LiveInfo: ...
        # authenticates with the per-session token, then runs the Test Set guard
        # (file name + sentinel track); raises AuthError / NotTestSetError, never writes
    def verify_test_set(self) -> None: ...        # re-run guard; called before each write batch
    def capabilities(self) -> Capabilities: ...   # probed, not assumed
    def set_tempo(self, bpm: float) -> None: ...
    def set_signature(self, num: int, den: int) -> None: ...
    def create_track(self, kind: Literal["midi", "audio", "return"], name: str) -> TrackRef: ...
    def insert_device(self, track: TrackRef, device: DeviceSpec) -> DeviceRef: ...
    def list_params(self, device: DeviceRef) -> list[ParamInfo]: ...
    def set_param(self, device: DeviceRef, name: str, value: float) -> float: ...  # read-back
    def create_midi_clip(self, track: TrackRef, start_beat: float, length_beats: float,
                         notes: Sequence[LiveNote]) -> ClipRef: ...
    def create_audio_clip(self, track: TrackRef, asset_path: Path, start_beat: float) -> ClipRef: ...
    def write_automation(self, target: ParamTarget, points: Sequence[tuple[float, float]]) -> None: ...
    def set_output_routing(self, track: TrackRef, target: str) -> None: ...
    def undo(self) -> None: ...
```

Rules: no method other than `connect`/`verify_test_set`/`capabilities` may run before a
successful guard; seconds → beats via the IR tempo map; `asset_path` is resolved by the asset registry
from an allow-list (IR never carries paths); `set_param` only accepts parameter names that
`list_params` returned from the real device (no invented plug-in parameters); every
unsupported capability becomes a recorded `Degradation`, never a silent skip.

## Consequences

- One-time install per machine (install + select the Control Surface), plus preparing one
  dedicated test Set with the sentinel track; the adapter refuses to touch any other Set.
- We own a small Python component that depends on Ableton's undocumented Remote Script API;
  a Live update can break it. Mitigation: `capabilities()` probe + smoke test per Live version.
- Render and save stay manual (or standalone render). The adapter documents this in its output.
- Automation and plug-in loading may need the Producer Pal fallback until the bridge supports
  them; that is decided by measurement in #25, not assumed here.

## Verification plan (first step of #25, needs the user)

In the **dedicated test Set** (saved as the configured name, sentinel track at index 0; never a
real project): start Live, select the bridge as Control Surface, confirm that a request without
the token and a request against a non-test Set are both refused, and run a scripted smoke test that creates 1 MIDI + 1 audio track, places one
arrangement MIDI clip with 4 notes at beat 8, inserts one native device (e.g. Operator), sets
one parameter and reads it back, sets output routing, then undoes. Record the measured results
in `docs/RESEARCH.md` §4 and flip this ADR to "accepted" or revise it.

## Sources (all accessed 2026-12-08)

- [1] LOM `Song`: https://docs.cycling74.com/apiref/lom/song/
- [2] LOM `Track`: https://docs.cycling74.com/apiref/lom/track/
- [3] LOM `Clip`: https://docs.cycling74.com/apiref/lom/clip/
- [4] LOM index: https://docs.cycling74.com/apiref/lom/
- [5] AbletonOSC README: https://github.com/ideoforms/AbletonOSC
- [6] LivePilot README: https://github.com/dreamrec/LivePilot ; [6a] license: https://github.com/dreamrec/LivePilot/blob/main/LICENSE
- [7] ableton-mcp (AbletonMCP) README: https://github.com/ahujasid/ableton-mcp
- [8] Producer Pal: https://github.com/adamjmurray/producer-pal , https://producer-pal.org/features
- [9] LOM `TuningSystem`: https://docs.cycling74.com/apiref/lom/tuningsystem/
- Ableton Help, third-party Remote Scripts: https://help.ableton.com/hc/en-us/articles/209072009-Installing-third-party-remote-scripts (returned HTTP 403 to automated fetch; not read)
- [10] Ableton Help, Max for Live bundled in Live: https://help.ableton.com/hc/en-us/articles/360000036850-Max-for-Live-bundled-in-Live (title found via Ableton's knowledge search; article body not read → edition statement **[unverified]**)
- [11] Producer Pal features (limitations incl. "cannot group tracks"): https://producer-pal.org/features
