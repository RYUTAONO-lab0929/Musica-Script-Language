# Research log

Rule: every factual claim here is either (a) measured on this machine, with date, or (b) a statement
to be verified against a primary source when the related issue is worked on — marked **[verify]**.
No invented sources. Composer-specific sources live with each profile in `knowledge/` and in
`docs/DATA_PROVENANCE.md`.

## 1. Local environment inspection (2026-12-08, measured)

| Item | Result |
|---|---|
| Hardware / OS | arm64 (Apple Silicon), macOS 26.6 |
| Python | 3.11, 3.12, 3.14 present; project pinned to 3.12 via uv 0.9.22 |
| Node | v25.9.0, npm 11.12, pnpm 11.12 |
| ffmpeg | 8.0.1 present |
| SuperCollider (`sclang`/`scsynth`) | **not installed** |
| Csound | **not installed** |
| Ableton | `Ableton Live 12 Suite.app` present |
| Max | `Max.app` present |
| Native Instruments | `Native Access.app`, `Native Instruments/` present; VST3: Kontakt, Kontakt 7, Kontakt 8, Massive, Massive X, Reaktor 6 |
| Arturia | `/Applications/Arturia` present (product list to be enumerated by the Asset Registry) |
| Output | `Portal.vst3` present |
| Valhalla | `ValhallaShimmer`, `ValhallaSupermassive`, `ValhallaVintageVerb` (VST3) |
| Plugin counts | 186 VST3, 420 AU components in `/Library/Audio/Plug-Ins` |
| LLM access | No `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` in env. `claude` CLI installed, but headless calls returned **401 "OAuth access token has been revoked"** → user must re-login. |

## 2. Technology decisions so far

| Area | Choice | Reason |
|---|---|---|
| Parser | Lark (LALR, contextual lexer) | pure Python, formal EBNF grammar file, good error objects; MIT **[verify license file]** |
| IR | Pydantic v2 | strict schemas, JSON Schema export, fast validation |
| Standard runtime | own numpy/scipy DSP | no install burden, runs in CI, deterministic with seeds; SuperCollider/Csound not installed locally (ADR-0002) |
| Plugin hosting | Spotify Pedalboard (candidate) | can load VST3/AU in Python **[verify Apple Silicon wheel, AU support, GPL-3.0 implications for distribution]** |
| LLM | provider abstraction | Claude Code CLI (user's own login), Anthropic API, OpenAI API, deterministic rule-based fallback |

## 3. Open research items (each has an Issue)

- Ableton control surface options → researched in §4 and ADR-0004 (live smoke test still pending, #25).
- music21 corpus licensing for Bach chorales; MEI/Humdrum sources for Machaut **[verify]**.
- CompMusic / Dunya data access terms for Hindustani/Carnatic material **[verify]**.
- CLAP audio-text embeddings for the asset search: model license and Apple Silicon performance **[verify]**.
- Essentia vs librosa for sample analysis (license: Essentia AGPL-3.0 **[verify]**, librosa ISC **[verify]**).

## 4. Ableton (MS-051 / #24, 2026-12-08)

Decision record: [ADR-0004](adr/0004-ableton-control-path.md). Sources accessed 2026-12-08 are
listed there.

### 4.1 Measured on this machine (read-only; Live was not launched, no Set opened or changed)

| Item | Result | Method |
|---|---|---|
| Ableton Live | 12.4.16 (build 2026-10-30), universal `x86_64 arm64` | `Info.plist` `CFBundleShortVersionString`; `lipo -archs` on the app binary |
| Max bundled in Live | 9.1.5, universal | `Info.plist` of the Max.app inside Live's `App-Resources/Max/` |
| Standalone Max.app | 9.1.4, universal | `Info.plist`, `lipo` |
| Built-in MIDI Remote Scripts | 150 entries (Ableton-supplied; not listed) | directory count inside the app bundle |
| User Library Remote Scripts | `LivePilot` (reports `__version__ = "1.28.0"`, default TCP 127.0.0.1:9878), `Producer_Pal`, `SMYLZ_Producer`, `nanoKONTROL2_Field` | `ls ~/Music/Ableton/User Library/Remote Scripts` |
| Per-version "User Remote Scripts" (prefs) | `AbletonMCP` (DEFAULT_PORT 9877) present for Live 12.2.5 … 12.4.16; `nanoKONTROL2_Field` in 12.4.5+ | `ls ~/Library/Preferences/Ableton/Live */User Remote Scripts` |
| Max for Live devices in User Library (names) | `Producer_Pal.amxd`, `LiveUdpBridge.amxd`, `LivePilot_Analyzer.amxd`, `AI Sequence Lab.amxd`, `Trill OSC to MIDI 30ch.amxd` | `find … -name "*.amxd"` |
| Claude Code MCP servers (names only) | Ableton-related: `livepilot` (project-scoped, `npx -y livepilot`), `smylz-producer` (global), `ableton-js-mcp` (`~/.claude/settings.json`); Max-related: `MaxMSPMCP`, `max-mcp-server` | `jq` keys of `~/.claude.json` and `~/.claude/settings*.json` (no env/tokens read out) |
| npx cache | `livepilot` 1.31.1 (license field `BSL-1.1`), `producer-pal` 2.6.1 (MIT) | `package.json` in `~/.npm/_npx` |
| Live running? | **No.** No listener on 9877/9878/11000/11001 | `pgrep -x Live`; `lsof -iTCP -sTCP:LISTEN` |

Consequence: **no control path was exercised against Live.** The capability comparison in
ADR-0004 is documentation-based; the live smoke test is step 1 of #25 and needs the user.

### 4.2 Findings from primary documentation

- The Live Object Model (Cycling '74 LOM reference) supports: track creation, arrangement MIDI
  clip creation at a time (`Track.create_midi_clip`), arrangement audio clips from a file
  (`Track.create_audio_clip`), Live 11+ note API with probability / velocity deviation / release
  velocity, native-device insertion by name (`Track.insert_device`, Live 12.3+), parameter and
  routing control, session/arrangement record flags, undo/redo, and a settable
  `TuningSystem.note_tunings` / `reference_pitch`.
- The LOM has **no** Browser class, **no** Set save and **no** audio export/render. Clip
  automation: only clearing is documented on the Clip page; writing envelopes **[unverified]**.
- Ableton does not publish a reference for the Python Remote Script API; Remote-Script based
  tools (AbletonMCP, LivePilot, Producer Pal's remote script) use it anyway → stability across
  Live updates **[unverified]**.
- AbletonOSC (MIT, Live 11+): tracks, clips, notes, parameters, routing, record; arrangement is
  read-only; no device loading, automation, render or save in its README.
- LivePilot (BSL 1.1, v1.31.1, Live 12): Remote Script over local TCP + MCP server; device
  loading, parameters, routing, audio capture; save/render not mentioned. BSL is not an open
  source license (changes to MIT on 2030-04-13).
- Producer Pal (MIT, Live 12.3+ with Max for Live, Node 20+): tracks, session/arrangement
  clips, audio clips, native devices, Drum Rack/Simpler from samples, clip automation, routing,
  browser search; REST API. Render/save not mentioned; cannot group tracks.

### 4.3 Still open

- Live smoke test in a dedicated empty test Set (ADR-0004 "Verification plan").
- Whether envelope writing and browser loading work from our own Remote Script **[unverified]**.
- Whether third-party plug-ins follow Live's tuning system **[unverified]**.
