# HANDOFF

_Last updated: 2026-12-09 02:05 JST by the orchestrator (Claude Code session, /loop 5m)._

## Merged so far
- PR #34: bootstrap + vertical slice (#1, #2, #3, #8) incl. review fixes.
- PR #35: local asset registry (#20).
- PR #36: Ableton integration design notes (#24) — Live verification still pending.
- PR #38: Music IR JSON schema, fixtures, migration registry, CI drift check (#4).
- PR #39: real LLM compose via `claude-code` provider (#9).
- PR #37: theory engine core (#12). Follow-ups in #41.
- PR #45: composer knowledge profiles framework (#16).
- PR #42: FastAPI backend, localhost only (#28). Follow-up #44 (persistent job history).
- PR #43: continuous parameter control (#10); IR schema 0.2.0 with 0.1.0 migration.
- PR #46: plugin runtime (#23): system AU via isolated worker (sandbox-exec, allow-listed env, timeouts, fallback). Follow-up #48 (API worker support, VST3 validation, sandbox-exec deprecation).
- PR #47 + #54: IMSLP metadata collector (robots-compliant, external SSD only; #54 avoids MediaWiki's extension-guard redirect). Follow-up #52.
- PR #50: common-practice chorale ruleset + roman-numeral analysis (#13). Off-grid notes are never rounded.
- PR #51: spatial audio (#11): IR 0.3.0 speakers (stereo, ring8), 2-D VBAP, 1/r distance, 30° gap crossfade, plugin tracks spatialized. Follow-up #57.
- PR #53: sample analysis + natural-language asset search (#21), numpy/scipy only (ADR-0006).
- PR #55: post-tonal tools (#14): pcset, serial, modes, isorhythm, tuning intervals. Follow-up #59.
- PR #56: persistent job history (#44): server lock, retention, redaction. Follow-up #61.
- PR #66: Hypothesis property tests (#6) + 4 bug fixes (tempo ramp precision, EDO tie rounding half-up, compiler range diagnostics, non-finite IR floats). Follow-up #68; grammar bugs #60/#63 pinned as strict xfails.
- PR #64: audio material processing F2 (#22): slicing, loop xfade, varispeed, phase-vocoder stretch/pitch; IR 0.4.0.
- PR #65: Machaut + Bach profiles (#17), 13 verified sources, Bach chorale stats from music21 (opt-in `corpus` extra, ADR-0007).
- PR #72: fixed flaky test_one_server_per_home (#69).

## In flight
- #7 language v0.2 (PR #70): fixes for adversarial-program findings pushed; IR re-versioned to 0.5.0; in re-review.
- #31 exports (PR #71): fixing review (schema-version test after main merge, tempo ramp clamp + onset warning, PDF/symlink hardening). Don't run MuseScore/LilyPond in tests (they write app settings under HOME).
- #61 (PR #67): approved; needs main merged for green CI.
- #29 UI Composition Studio (Nuxt, feat/29-ui-studio), #26 multi-role AI agent (feat/26-multi-role-agent, one capped real claude-code run), #19 Hindustani raga profile (feat/19-hindustani-raga).

## IMSLP dataset (user request)
- Data lives only on the external SSD `MusicaScript-Datasets/IMSLP/` (`imslp_state.sqlite3`); nothing from it goes into git.
- robots.txt disallows `/images/`, `/wiki/File:`, `Special:` etc.; only `/api.php` metadata is collected. File bodies: manual download + `import-file`.
- Collection finished (exit 0): 1,278 works, 24,491 file records, 0 fetch failures, 9 file pages missing on IMSLP, 0 files stored; verify bad=0, integrity_check ok. Command: `uv run python -m musicascript.datasets.imslp --root <SSD>/MusicaScript-Datasets/IMSLP collect --composer "Bach, Johann Sebastian" --composer "Machaut, Guillaume de" --max-works 0`.
- A pre-existing `catalog.sqlite3` from an unknown earlier run sits next to it; left untouched.

## Blocked / needs user
- #24/#25: open Ableton Live 12 with a new, empty Set reserved for MusicaScript tests.
- Optional: update the local `claude` CLI (2.0.37 is old).

## Next
#15 canon/fugue (after #7), #18 profiles, #27 evaluation v2, #30 UI, #32 demo works, #5, #60, #63, #68, #59, #57, #52, #48, #41.

## Notes for the next agent
- Python 3.12 via uv; run `uv sync` first.
- Never load third-party plugins outside a temp HOME; a VST3 load once wrote a settings file under ~/Documents.
- Grammar does not accept fractions like `9/8` as values; ratio tunings use decimals.
- `musica render x.json` still uses `MusicIR.from_json` (could switch to `load_ir`).
