# ADR-0004: Ableton Live control path for the Ableton runtime adapter

Date: 2026-12-08 · Status: proposed (to be confirmed by the live smoke test in MS-052 / #25)

## Context

MS-052 (#25) builds `musicascript.runtime.ableton`, which must turn a Music IR document into
tracks, clips, devices and automation in Ableton Live 12 Suite on the development Mac. The
adapter sits on the runtime side of the `lang → IR ← runtime` boundary (ADR-0001): it reads IR
only, never the language.

Inventory measured on this machine on 2026-12-08 (read-only; details and method in
`docs/RESEARCH.md` §4):

- Ableton Live **12.4.16** (build 2026-10-30), universal binary (`x86_64 arm64`).
- Max for Live runtime present: Live bundles Max **9.1.5** (universal); a separate Max.app
  **9.1.4** is also installed. (That Suite includes Max for Live is Ableton's statement [10];
  the bundled Max inside the app was measured.)
- Third-party control surface scripts already installed (names only): `LivePilot` (Remote Script
  reports v1.28.0), `Producer_Pal`, `SMYLZ_Producer`, `nanoKONTROL2_Field` in the User Library;
  `AbletonMCP` in the per-version "User Remote Scripts" folders.
- Claude Code MCP servers configured for Ableton (names only): `livepilot`, `smylz-producer`,
  `ableton-js-mcp`. Max-related: `MaxMSPMCP`, `max-mcp-server`.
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
| User install steps | load an .amxd device into the Set (per Set) | copy script folder once + select it as Control Surface | copy script + select Control Surface [5] | `npx livepilot --setup` (Node 18+, Python 3.12+) [6] | drag `Producer_Pal.amxd` into Set; Node 20+; Live 12.3+ [8] |
| Apple Silicon | runs inside Live/Max (both universal, measured) | runs inside Live (universal, measured) | runs inside Live | not stated [6] | not stated [8] |

Notes:
- Paths B–E all ultimately drive the same Live Object Model; the LOM reference [1]–[4], [9] is
  Ableton/Cycling '74's only public API documentation. Ableton does not publish a reference for
  the Python Remote Script API (treated as **[unverified]** stability).
- No path offers audio export or Set save. Render and save remain user actions (or the
  standalone runtime renders, ADR-0002).
- LivePilot's installed Remote Script (v1.28.0) and the version cached by `npx` (v1.31.1) differ
  (measured). Whether that mismatch matters is **[unverified]**.

## Decision

1. **Primary path — own minimal Python Remote Script ("MusicaScript bridge") + localhost
   socket.** A small Remote Script, kept in this repo under `integrations/ableton/` (in #25),
   installed into `~/Music/Ableton/User Library/Remote Scripts/MusicaScript/`. It listens on
   `127.0.0.1` only, on a configurable port distinct from the ones already in use by installed
   bridges (AbletonMCP 9877, LivePilot 9878 by its default code, AbletonOSC 11000/11001). It
   accepts newline-delimited JSON commands from a **fixed allow-list** (no `eval`, no arbitrary
   LOM path calls), executes them on Live's main thread, and returns results with LOM ids.
   Reasons: one-time setup that works for any Set; arrangement placement, native device insert,
   parameters and routing use LOM calls documented in [1]–[3]; no Node runtime; no license
   constraint (unlike BSL LivePilot); no third-party protocol we do not control; deterministic
   and testable via a fake backend in CI.

2. **Fallback — Producer Pal REST API** (MIT, Max for Live, Live 12.3+; `Producer_Pal.amxd`
   already in the User Library). Used if the bridge script cannot do something reliably
   (notably automation writing and browser/plug-in loading, which Producer Pal documents [8]).
   Implemented as a second `LiveBackend`; it is not required for v1.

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
    def connect(self) -> LiveInfo: ...            # Live version, tempo, track count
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

Rules: seconds → beats via the IR tempo map; `asset_path` is resolved by the asset registry
from an allow-list (IR never carries paths); `set_param` only accepts parameter names that
`list_params` returned from the real device (no invented plug-in parameters); every
unsupported capability becomes a recorded `Degradation`, never a silent skip.

## Consequences

- One user action per machine (install + select the Control Surface) instead of one per Set.
- We own a small Python component that depends on Ableton's undocumented Remote Script API;
  a Live update can break it. Mitigation: `capabilities()` probe + smoke test per Live version.
- Render and save stay manual (or standalone render). The adapter documents this in its output.
- Automation and plug-in loading may need the Producer Pal fallback until the bridge supports
  them; that is decided by measurement in #25, not assumed here.

## Verification plan (first step of #25, needs the user)

In a **dedicated, empty test Set** (never a real project): start Live, select the bridge as
Control Surface, and run a scripted smoke test that creates 1 MIDI + 1 audio track, places one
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
