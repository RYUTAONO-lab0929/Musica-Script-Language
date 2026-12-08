# HANDOFF

_Last updated: 2026-12-09 00:55 JST by the orchestrator (Claude Code session, /loop 5m)._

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

## In flight (4 agents, each in its own worktree)
- #13 common-practice rules (feat/13-common-practice-rules).
- #11 spatial audio / 8-ch rendering (feat/11-spatial-audio) — may bump IR schema.
- #21 sample analysis + text search (feat/21-sample-analysis-search) — synthetic test signals only.
- PR #47 IMSLP metadata collector — fixing independent review (redirect robots bypass, circuit breaker, JSON/HTML error wrapping, exFAT fallback, realpath/internal-disk check, opt-in downloads, decompression cap, schema migration for parser_version). Re-review then merge.

## IMSLP dataset (user request)
- Data lives only on the external SSD `MusicaScript-Datasets/IMSLP/` (`imslp_state.sqlite3`); nothing from it goes into git.
- robots.txt disallows `/images/`, `/wiki/File:`, `Special:` etc.; only `/api.php` metadata is collected. File bodies: manual download + `import-file`.
- Collection was stopped safely mid-imageinfo (~19,700 files still lack size/sha1). Resume only after PR #47 fixes are merged: `uv run python -m musicascript.datasets.imslp --root <SSD>/MusicaScript-Datasets/IMSLP collect --composer "Bach, Johann Sebastian" --composer "Machaut, Guillaume de" --max-works 0`.
- A pre-existing `catalog.sqlite3` from an unknown earlier run sits next to it; left untouched.

## Blocked / needs user
- #24/#25: open Ableton Live 12 with a new, empty Set reserved for MusicaScript tests.
- Optional: update the local `claude` CLI (2.0.37 is old).

## Next
#22 (F2 audio material, after #11 to avoid renderer overlap), #7 (language v0.2), #6, #31, #17–#19 (profiles; can use IMSLP metadata), #14/#15 after #13, #44, #48.

## Notes for the next agent
- Python 3.12 via uv; run `uv sync` first.
- Never load third-party plugins outside a temp HOME; a VST3 load once wrote a settings file under ~/Documents.
- Grammar does not accept fractions like `9/8` as values; ratio tunings use decimals.
- `musica render x.json` still uses `MusicIR.from_json` (could switch to `load_ir`).
