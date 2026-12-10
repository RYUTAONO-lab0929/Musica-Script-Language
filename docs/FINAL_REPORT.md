# MusicaScript v1.0.0: final report

Issue #33. Date: 2026-12-10. This report only summarises results that are already recorded in
[docs/evidence/](evidence/), in [DEFINITION_OF_DONE.md](DEFINITION_OF_DONE.md) and on GitHub. It makes no new
measurements.

> **Update after v1.0.0:** this report describes the state at the v1.0.0 release. Since then
> DoD 13 was accepted by the user (FM8 VST3) and DoD 15 was verified on Live 12.4.16
> ([evidence](evidence/15-ableton-live.md)); the current status is in
> [DEFINITION_OF_DONE.md](DEFINITION_OF_DONE.md). The tables below are not rewritten.

## What MusicaScript is

MusicaScript is an AI-native music programming language and composition system. People and AI agents write
`.msc` source, which compiles to a versioned Music IR. The built-in standalone runtime (its own numpy/scipy DSP)
renders the IR to WAV and stems, without MIDI. Around this core there are a theory engine, six knowledge profiles,
symbolic exports (MIDI, MusicXML, MEI, PDF), audio analysis, AI compose and repair agents, a local asset registry,
an optional VST3/AU plugin runtime, a loopback-only HTTP API and a Nuxt UI (Composition Studio). See the
[README](../README.md) and the [user guide](USER_GUIDE.md).

## Definition of Done (v1.0.0)

Status as in [DEFINITION_OF_DONE.md](DEFINITION_OF_DONE.md). Rows 13 and 15 are not done. Row 30 is done when the
GitHub Release v1.0.0 exists. Every other row is done. Where a row has no evidence file, the evidence is the PRs and
tests named in the DoD table.

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | Formal grammar spec | done | [LANGUAGE_SPEC](LANGUAGE_SPEC.md); PR #70, #89 |
| 2 | Parser and compiler | done | PR #70 |
| 3 | Music IR | done | [MUSIC_IR_SPEC](MUSIC_IR_SPEC.md); PR #38, #64, #70 |
| 4 | Notes and continuous sound in one language | done | DoD table (`seq`/`chord` + `tone` + curves) |
| 5 | WAV without MIDI | done | `test_no_midi_sound_art_granular` |
| 6 | Theory validation | done | [15-canon-fugue](evidence/15-canon-fugue.md), [19-hindustani-raga](evidence/19-hindustani-raga.md); PR #37, #50, #55, #79, #84 |
| 7 | Six knowledge profiles | done | [18-20c-profiles](evidence/18-20c-profiles.md), [19-hindustani-raga](evidence/19-hindustani-raga.md); PR #65, #79, #83 |
| 8 | Sources and analysis evidence viewable | done | [DATA_PROVENANCE](DATA_PROVENANCE.md); PR #140, #226 |
| 9 | AI generates MusicaScript | done | [9-real-llm-compose](evidence/9-real-llm-compose.md), [26-multi-role-compose](evidence/26-multi-role-compose.md) |
| 10 | AI fixes compile errors | done | [10-real-llm-repair](evidence/10-real-llm-repair.md) (scope: name errors MS202/MS203, one real run) |
| 11 | Local sample libraries | done | PR #35, #53, #64 |
| 12 | Free/own-DSP standalone runtime | done | v0.1 (PR #34) |
| 13 | Owned commercial instrument on a real machine | **not done** | [13-14-licensed-plugins](evidence/13-14-licensed-plugins.md) |
| 14 | Owned audio effect on a real machine | done | [13-14-licensed-plugins](evidence/13-14-licensed-plugins.md) |
| 15 | Ableton link on a real machine | **not done** (blocked) | #24, #25 |
| 16 | Audio analysis and iterative revision | done | [27-eval-v2](evidence/27-eval-v2.md); PR #87 |
| 17–19 | UI: compose, listen, edit and re-render | done | PR #76, #126, #140 |
| 20 | WAV and stems export | done | [26-reproducible-install](evidence/26-reproducible-install.md) step 4 |
| 21 | Score export | done | PR #71 |
| 22 | All 13 demo works | done | `demos/01`–`13`; PR #96, #98 |
| 23 | Automated tests pass | done | [29-final-review](evidence/29-final-review.md); CI on `main` |
| 24 | Security review | done | [24-security-review](evidence/24-security-review.md) |
| 25 | No critical bugs | done | [25-no-critical-bugs](evidence/25-no-critical-bugs.md) |
| 26 | Reproducible install | done | [26-reproducible-install](evidence/26-reproducible-install.md) |
| 27 | README and user docs | done | [27-docs-review](evidence/27-docs-review.md) |
| 28 | Issue consistency | done | [28-issue-consistency](evidence/28-issue-consistency.md) |
| 29 | Independent final review | done | [29-final-review](evidence/29-final-review.md) |
| 30 | GitHub Release v1.0.0 | done at release | #33 |

## Tests and CI

From [29-final-review](evidence/29-final-review.md), the re-check of `main` at 7dfcf98 on 2026-12-10:

- Full `pytest` with the `corpus` extra: 3477 passed, 10 skipped, 20 deselected.
- `ruff` and `mypy` are clean (140 files), and all 13 demos validate.
- The sdist and wheel contain no agent or state files.
- CI on `main` is green.

The fresh-clone install of 2026-12-09 (`uv sync`, `musica check`/`render`, `pytest`, `musica serve`, UI
`pnpm install`/`pnpm build`) passed ([26-reproducible-install](evidence/26-reproducible-install.md)).

## Security review

From [24-security-review](evidence/24-security-review.md): a review of `main` at 3654c2b raised one high, four
medium and a group of low findings (#187–#192). All are fixed and merged, together with the follow-ups found while
reviewing the fixes. No high or medium finding is open. Two items stay open:

- #202 task 3: the upgrade to starlette >= 1.3.1 is deferred, because no FastAPI release allows it without a new
  dependency. The issue records the current exposure as none, and a scan test keeps the API off the affected
  features.
- #211: plugin sandbox hardening with licensed plugins (P2).

## Known limitations

- **Commercial instruments are not verified (DoD 13).** No installed AU instrument is sandbox-safe, and
  AudioToolbox will not open the others under `sandbox-exec`
  ([evidence](evidence/13-14-licensed-plugins.md); #48, #211).
- **The Ableton Live integration is not implemented or verified (DoD 15).** It waits for a dedicated empty Live 12
  test Set from the user (#24, #25).
- **Commercial effects are verified (DoD 14).** An owned (user-licensed) commercial AU effect rendered a
  MusicaScript piece through the sandboxed plugin worker, with no fallbacks
  ([evidence](evidence/13-14-licensed-plugins.md)).
- **The plugin sandbox is macOS-only; on Linux the VST3 backend runs without a write or network sandbox.** On
  macOS each plugin job runs under `sandbox-exec`. The AU backend needs macOS, and every measured plugin
  run was on macOS ([user guide §7](USER_GUIDE.md#7-local-samples-and-plugins)).
- The plugin sandbox protects against accidents, not against malicious plugins. Some licensed third-party plugins
  hang under the sandbox (#211).
- Exports have format limits ([user guide §6](USER_GUIDE.md#6-exports-and-their-limits)): MIDI carries notes only;
  MusicXML is quantised to a 32nd-note grid with no tuplets; MEI covers only the 12-semitone grid; PDF needs an
  engraver you installed yourself.

## Open issues

From `gh issue list --state open` on 2026-12-10:

| Issue | Title (short) | Labels |
|---|---|---|
| #24 | Ableton integration research and ADR | priority:P1, status:blocked, needs-user-action |
| #25 | Ableton runtime adapter | priority:P1, status:blocked |
| #33 | Release v1.0.0 | priority:P0, status:in-progress |
| #48 | Plugin runtime follow-ups: API worker support, VST3 validation, sandbox-exec deprecation | priority:P2, status:ready |
| #202 | Track starlette 1.x advisories | priority:P2, status:ready |
| #211 | Plugin sandbox: verify with licensed plugins | bug, priority:P2, status:in-progress |

No open `bug` issue has priority P0 or P1 ([25-no-critical-bugs](evidence/25-no-critical-bugs.md)).
