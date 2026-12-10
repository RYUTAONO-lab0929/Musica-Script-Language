# Changelog

All notable changes to MusicaScript are recorded here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Numbers in parentheses are
pull requests (or, where noted, issues) on GitHub.

## [Unreleased]

### Added

- Ableton Live adapter (issue #25, ADR-0004, accepted 2026-12-10 after the live smoke test on
  Live 12.4.16 — docs/evidence/15-ableton-live.md). `integrations/ableton/MusicaScript/` is
  a minimal Remote Script: 127.0.0.1 only (default port 9201), newline-delimited JSON, a fixed
  command allow-list, a per-session 32-byte token written with mode 0600 to
  `~/.musicascript/ableton/session-token` and compared in constant time, request and response
  size limits, and a server-side Test Set guard (`MusicaScript-Test.als` + sentinel track
  `__MUSICASCRIPT_TEST_SET__`) re-checked before every write. `musicascript.runtime.ableton`
  adds the pure `plan_from_ir` (seconds to beats through the IR tempo map; notes within ±1 cent of
  the 12-semitone grid become MIDI notes, anything else is a recorded Degradation, never rounded),
  `BridgeBackend` / `FakeBackend` and a runner that checks the guard before every write batch.
  New commands: `musica ableton check`, `musica ableton build FILE`, and
  `musica ableton install-script --dest DIR` (no default destination). Render and save stay
  manual in Live. The Remote Script ships in the sdist and wheel.

### Changed

- DoD 13 is done by user decision: the user's FM8 VST3 (Native Instruments) rendered sound that
  follows the notes in the sandboxed VST3 path. Whether it ran licensed or in demo mode is not
  known. No AU instrument has rendered (issue #211). The v1.0.0 known limitation for DoD 13 is
  resolved on these terms.
- DoD 15 is done: the Ableton bridge was verified on Live 12.4.16 in the dedicated test Set
  (token and guard refusals, scripted smoke test, `musica ableton build` of a 12-EDO piece).
  The local smoke test now routes to `Main` (Live 12's name for the main output) and checks the
  parameter read-back with a value different from the current one.

### Security

- Starlette 1.10.0 (pinned directly) and FastAPI 0.141.1, clearing GHSA-82w8-qh3p-5jfq,
  GHSA-wqp7-x3pw-xc5r, GHSA-x746-7m8f-x49c and GHSA-86qp-5c8j-p5mr (issue #202). The one new
  dependency is `typing-inspection` 0.4.5 (MIT). The OpenAPI 422 item still documents only
  `loc` and `msg`.

## [1.0.0] - 2026-12-10

### Known limitations

- **Commercial instruments are not verified (DoD 13).** No owned commercial AU instrument has
  rendered through MusicaScript, because no installed AU instrument is sandbox-safe (declares
  `sandboxSafe = true`), and AudioToolbox will not open the others under `sandbox-exec`
  ([evidence](docs/evidence/13-14-licensed-plugins.md); issues #48, #211).
- **The Ableton Live integration is not implemented or verified (DoD 15).** It waits for a
  dedicated empty Live 12 test Set from the user (issues #24, #25).
- **Commercial effects are verified (DoD 14).** An owned (user-licensed) commercial AU effect
  rendered a MusicaScript piece through the sandboxed plugin worker, with no fallbacks
  ([evidence](docs/evidence/13-14-licensed-plugins.md)).
- **The plugin sandbox is macOS-only; on Linux the VST3 backend runs without a write or
  network sandbox.** On macOS each plugin job runs under `sandbox-exec`; on Linux it gets only an
  allow-listed environment and a temporary HOME. The AU backend needs macOS, and every measured
  plugin run was on macOS ([user guide §7](docs/USER_GUIDE.md#7-local-samples-and-plugins)).
- The plugin sandbox protects against accidents, not against malicious plugins: a plugin is
  native code running as you. Some licensed third-party plugins hang under the sandbox
  (issue #211).
- Exports have format limits ([user guide §6](docs/USER_GUIDE.md#6-exports-and-their-limits)):
  MIDI carries notes only, with no program changes; MusicXML is quantised to a 32nd-note grid
  with no tuplets; MEI covers only pieces on the 12-semitone grid; PDF needs an engraver you
  installed yourself (MuseScore, or LilyPond with musicxml2ly). Sounds that are not notes are
  never in a score.

### Added

- Language and compiler: the v0.1 vertical slice, MusicaScript to Music IR to WAV (#34);
  language v0.2 with sections and form, seeded `choose`, pure `def`s and per-note
  parameters (#70); continuous control of instrument and bus-effect parameters (#43).
- Music IR: JSON Schema 0.1, fixtures and a migration scaffold (#38); spatial audio with
  speaker layouts, 2-D VBAP, distance attenuation and 8-channel WAV, IR 0.3.0 (#51); audio
  material processing, IR 0.4.0 (#64).
- Theory engine: rule model and violation reports (#37); common-practice chorale rules and
  roman-numeral analysis (#50); post-tonal and non-12 tools (#55, #127); canon and fugue
  construction (#84).
- Knowledge profiles: profile format, loader and provenance (#45); Machaut and Bach profiles
  with derived chorale statistics (#65); Hindustani rag/tal profile with JI tuning and
  grammar/tal checkers (#79); Stockhausen, Takemitsu and Sakamoto (late period) (#83).
- Local asset registry with a read-only scanner (#35), sample analysis and descriptor-based
  natural-language search (#53).
- Plugin runtime: render IR through a macOS-bundled AU instrument and effect (#46); plugin IR
  through the HTTP API (#183); installed-plugin discovery and local smoke evidence (#186).
- Local-only backend API (FastAPI) and `musica serve` (#42), with persistent job history (#56).
- AI composition agent: real LLM compose via the `claude-code` provider (#39); a multi-role
  agent (#77); `musica repair` for compile errors (#184); dossier-grounded composition with
  provenance and an anti-copy check (#197).
- Reference research: ADR-0008 and the reference dossier store (#162); a local corpus
  index (#164); `musica ref build` (#175); `musica ref export-obsidian` (#169).
- Export to MIDI, MusicXML, MEI, PDF score and a provenance report (#71); MEI 5.0 RelaxNG
  validation of the MEI export (#234).
- Audio evaluation engine v2 and revise-loop stop criteria (#87).
- UI: Composition Studio with editor, preview, timeline and spectrogram (#76); composer
  library, history explorer, assets, analysis, settings and diagnostics (#140); a compose
  job's dossier items and anti-copy result (#226).
- TextMate grammar for `.msc` and formatter line wrapping (#139).
- Resumable, robots-compliant IMSLP metadata collector (#47).
- Demonstration works 01-13 (#96, #98).
- Hypothesis property tests (#66).
- Documentation: a task-oriented user guide (#241) and release-readiness evidence for DoD
  24-28 (#237).
- Evidence: an owned (user-licensed) commercial AU effect rendered through the sandboxed plugin
  path (DoD 14, #242); commercial instruments (DoD 13) not yet verified.
- Knowledge sources record how much of each was read (`consulted`, and `read_parts` for a
  partial reading). A `confidence: high` claim whose sources were all recorded but not read is
  an error (capped at `medium`); a `status: established` claim like that gets a warning
  (#252, #258). Range and mixed locators count as record-only for a partial source; the agent
  context gives each cited source `consulted_at_locator`, and each partial source its
  `read_parts` (#260).
- `musica --version` and `musicascript.__version__`, read from the package metadata (issue #250).

### Changed

- The package version is 1.0.0; `musica --version` prints `musica 1.0.0` (issue #33).
- The sdist now carries only the package source, tests, schemas, examples, demos, docs and
  licences; agent state, CI config and the `ui/` app are left out (issue #250).
- Provider `auto` never picks a paid API (#244).
- CLI output flags create missing parent folders; `-o -` writes to stdout (#213, #220, #247).
- Documentation: stale DoD rows 20, 25 and 27 and the README status refreshed (#254).

### Fixed

- Language and diagnostics: event positions, size limits, identifier and value echoes, meta
  lists and scalars, pitch bounds (#89, #94, #101, #106, #117, #118, #121, #122, #128, #135,
  #138, #145).
- Export: file modes, tempo maps, metre-aware rhythm spelling, XML-invalid characters and
  per-format crash isolation (#105, #116, #125, #132, #136, #150, #180, #215, #225).
- Runtime: denormal frequencies, tuning bounds and Nyquist guard (#143, #151, #163); no hanging
  notes or channel-1 bends in plugin MIDI (#203, #209, #216).
- UI, API and CLI: Studio races, render warnings and spectrogram retries (#126, #148, #152, #168,
  #172, #177, #179, #182); invalid IR reported as location and reason only (#224, #231).
- Tests: two failures outside CI's setup fixed, and the music21 tests now run in CI (#253).

### Security

- IR ids restricted to names, hardened stem export (#195); case-only duplicate ids and Windows
  reserved names rejected (#204); IR limits on loaded IR and a render memory budget (#199).
- PDF engravers confined like the plugin worker (#200, #221, #238); sandbox scope and shared
  deny list (#206).
- FastAPI 0.120.1 / Starlette 0.49.3 for CVE-2025-62727 (#201); malformed Host values refused
  (#233); exact CORS origins and an isolated `claude-code` CLI (#219, #227); low-severity
  hardening (#214).
- 422 bodies never echo input (#213).
