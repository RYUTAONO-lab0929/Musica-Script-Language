# Definition of Done

## Per Issue / PR

- Acceptance criteria in the Issue are met and demonstrated (test output, measured audio values, screenshots for UI).
- Unit tests added; `ruff check`, `ruff format --check`, `mypy src`, `pytest` pass locally and in CI.
- No mocks presented as working integrations; local-only tests are marked `local_only` and their real run output is pasted in the PR.
- Docs/specs updated when behaviour or interfaces change; ADR for significant decisions.
- Reviewed by an agent/person other than the implementer. CI green before merge.
- No secrets, commercial binaries, sample content, absolute local paths or personal data in the diff.

## v1.0.0 (from PRODUCT_SPEC §15) — status is tracked with evidence in DEVELOPMENT_STATE.json

| # | Criterion | Status |
|---|---|---|
| 1 | Formal grammar spec exists | done (v0.2 grammar + LANGUAGE_SPEC; PR #70, #89) |
| 2 | Working parser and compiler | done (v0.2 with sections/form/choose/def and resource limits; PR #70) |
| 3 | Music IR implemented | done (schema 0.6.0 with migrations from 0.1.0; PR #38, #64, #70) |
| 4 | Notes and continuous sound in one language | done (`seq`/`chord` + `tone` + curves) |
| 5 | WAV generation without MIDI | done (standalone runtime, test_no_midi_sound_art_granular) |
| 6 | Theory validation works | done (common-practice, post-tonal, canon/fugue, rāg/tāl checkers with style/tuning scopes; PR #37, #50, #55, #79, #84) |
| 7 | Six knowledge profiles | done (Machaut, Bach, Stockhausen, Takemitsu, Sakamoto, Hindustani; PR #65, #79, #83) |
| 8 | Sources and analysis evidence viewable | done (`musica profiles` CLI + docs/DATA_PROVENANCE.md + docs/evidence/; UI composer library with sources, derived data and evidence reports, PR #140 (#30); dossier items and anti-copy result of a compose job, PR #226 (#196)) |
| 9 | AI generates MusicaScript | done (real `claude-code` provider runs recorded; PR #39, #77) |
| 10 | AI fixes compile errors | done (`musica repair` from a hand-seeded broken draft: real `claude-code` run fixed MS202/MS203 in 1 call, compiles and renders — docs/evidence/10-real-llm-repair.md; multi-call repair path covered by scripted tests. Scope: only name errors (MS202/MS203), one real run) |
| 11 | Local sample libraries usable | done (local asset registry, sample analysis/search, sampler + F2 processing; PR #35, #53, #64) |
| 12 | Free/own-DSP standalone runtime | done (v0.1) |
| 13 | ≥1 owned commercial instrument on real machine | done, by user decision 2026-12-10 (the user's FM8 **VST3** (Native Instruments) rendered sound that follows the notes under `sandbox-exec` with a temp HOME; whether it ran licensed or in demo mode cannot be seen and was not checked; no AU instrument rendered, because none installed is sandbox-safe (#211) — [evidence](evidence/13-14-licensed-plugins.md#4-dod-13-fm8-vst3-accepted-by-the-user), [run](evidence/48-plugin-smoke.md)) |
| 14 | ≥1 owned audio effect on real machine | done (owned (user-licensed) Audio Damage reverb AU rendered an 8 s MusicaScript piece through the sandboxed plugin worker, no fallbacks; differs from the bypass render by −19.7 dBFS RMS and adds a stereo side signal (−24.3 dBFS) to a mono source; the SecurityServer deny (#211 item 2) did not affect it — docs/evidence/13-14-licensed-plugins.md. Licensed vs. demo state not observable from the sandbox) |
| 15 | Ableton link verified on real machine | done (2026-12-10, Live 12.4.16 on the development Mac, dedicated test Set only: token and Test Set guard refusals, scripted smoke test (tracks, arrangement MIDI clip, Operator, parameter read-back, routing, undo) and `musica ableton build` of a 12-EDO piece with read-backs; audio clips, automation, effects and non-12-EDO notes stay Degradations; not listened to — [evidence](evidence/15-ableton-live.md)) |
| 16 | Audio analysis + iterative revision | done (BS.1770 loudness, structure, stop criteria; PR #87) |
| 17–19 | UI: compose, listen, edit & re-render | done (Nuxt Composition Studio with e2e; PR #76; follow-ups #81 (PR #126); further screens #30 (PR #140)) |
| 20 | WAV and stems export | done (`musica render -o … --stems <dir>` writes the mix and one WAV per track: `tests/test_audio.py::test_stems_match_tracks`, `tests/test_cli_output_dirs.py`, API job stems in `tests/test_api.py`; fresh-clone run, step 4 of [evidence](evidence/26-reproducible-install.md); [user guide](USER_GUIDE.md#render-audio-and-stems)) |
| 21 | Score export where applicable | done (MIDI, MusicXML 4.0, MEI 5.0, PDF via engraver; PR #71) |
| 22 | All 13 demo works generated | done (demos/01–13: source, IR, validation, 48 kHz analysis; PR #96, #98) |
| 23 | Automated tests pass | yes (CI python/ui/ui-e2e green on main) |
| 24 | Security review | done (review of main 3654c2b; all high/medium findings fixed and merged; open: #202 task 3 deferred, no current exposure, and #211 — [evidence](evidence/24-security-review.md)) |
| 25 | No critical bugs | done (0 open `bug` issues at P0/P1; the only open `bug` issue is #211, P2; #248 was closed by PR #253 (checked 2026-12-10) — [evidence](evidence/25-no-critical-bugs.md)) |
| 26 | Reproducible install | done (fresh clone 2026-12-09: `uv sync`, `musica check`/`render`, `pytest` 3323 passed, `musica serve`, UI `pnpm install`/`pnpm build` all pass — [evidence](evidence/26-reproducible-install.md)) |
| 27 | README and user docs | done (README, ARCHITECTURE, LANGUAGE_SPEC, MUSIC_IR_SPEC match the code after fixes; user guide PR #241, #235 — [evidence](evidence/27-docs-review.md)) |
| 28 | Issue consistency | done (status labels, follow-up references, ROADMAP checked and fixed — [evidence](evidence/28-issue-consistency.md)) |
| 29 | Independent final review | done (first review 2026-12-10 found #248–#251, fixed by PR #252, #253, #254, #257 with follow-ups #258, #260; re-check of main 7dfcf98 passed; doc fixes #261 — [evidence](evidence/29-final-review.md)) |
| 30 | GitHub Release v1.0.0 | done ([v1.0.0](https://github.com/RYUTAONO-lab0929/Musica-Script-Language/releases/tag/v1.0.0), tag at 302a62a, PR #263; released with DoD 13 and 15 as known limitations — [evidence](evidence/30-github-release.md)) |
