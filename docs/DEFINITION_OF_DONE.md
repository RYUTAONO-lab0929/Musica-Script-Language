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
| 1 | Formal grammar spec exists | done (v0.1 grammar + LANGUAGE_SPEC) |
| 2 | Working parser and compiler | done (v0.1, tested) |
| 3 | Music IR implemented | done (schema 0.2.0) |
| 4 | Notes and continuous sound in one language | done (`seq`/`chord` + `tone` + curves) |
| 5 | WAV generation without MIDI | done (standalone runtime, test_no_midi_sound_art_granular) |
| 6 | Theory validation works | not started |
| 7 | Six knowledge profiles | not started |
| 8 | Sources and analysis evidence viewable | not started |
| 9 | AI generates MusicaScript | implemented; real-LLM run **blocked** (claude CLI login revoked) |
| 10 | AI fixes compile errors | implemented + tested with scripted provider; real-LLM run blocked |
| 11 | Local sample libraries usable | not started (sampler device exists, registry missing) |
| 12 | Free/own-DSP standalone runtime | done (v0.1) |
| 13 | ≥1 owned commercial instrument on real machine | not started |
| 14 | ≥1 owned audio effect on real machine | not started |
| 15 | Ableton link verified on real machine | not started |
| 16 | Audio analysis + iterative revision | partial (analysis + objective checks in loop) |
| 17–19 | UI: compose, listen, edit & re-render | not started |
| 20 | WAV and stems export | done |
| 21 | Score export where applicable | not started |
| 22 | All 13 demo works generated | not started |
| 23 | Automated tests pass | yes (current scope) |
| 24–30 | Security review, no critical bugs, reproducible install, docs, Issue consistency, final review, Release | not started |
