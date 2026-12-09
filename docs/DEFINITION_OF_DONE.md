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
| 8 | Sources and analysis evidence viewable | partial (`musica profiles` CLI + docs/DATA_PROVENANCE.md + docs/evidence/; UI view pending in #30) |
| 9 | AI generates MusicaScript | done (real `claude-code` provider runs recorded; PR #39, #77) |
| 10 | AI fixes compile errors | done (`musica repair` from a hand-seeded broken draft: real `claude-code` run fixed MS202/MS203 in 1 call, compiles and renders — docs/evidence/10-real-llm-repair.md; multi-call repair path covered by scripted tests. Scope: only name errors (MS202/MS203), one real run) |
| 11 | Local sample libraries usable | done (local asset registry, sample analysis/search, sampler + F2 processing; PR #35, #53, #64) |
| 12 | Free/own-DSP standalone runtime | done (v0.1) |
| 13 | ≥1 owned commercial instrument on real machine | not done (plugin runtime verified with system AU only; PR #46, follow-up #48) |
| 14 | ≥1 owned audio effect on real machine | not done (see #13 row) |
| 15 | Ableton link verified on real machine | blocked (#24/#25 need a dedicated empty Live 12 test Set from the user) |
| 16 | Audio analysis + iterative revision | done (BS.1770 loudness, structure, stop criteria; PR #87) |
| 17–19 | UI: compose, listen, edit & re-render | done (Nuxt Composition Studio with e2e; PR #76; follow-ups #81, remaining screens #30) |
| 20 | WAV and stems export | done |
| 21 | Score export where applicable | done (MIDI, MusicXML 4.0, MEI 5.0, PDF via engraver; PR #71) |
| 22 | All 13 demo works generated | done (demos/01–13: source, IR, validation, 48 kHz analysis; PR #96, #98) |
| 23 | Automated tests pass | yes (CI python/ui/ui-e2e green on main) |
| 24–30 | Security review, no critical bugs, reproducible install, docs, Issue consistency, final review, Release | not started |
