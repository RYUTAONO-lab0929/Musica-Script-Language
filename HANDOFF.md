# HANDOFF

_Last updated: 2026-12-09 00:10 JST by the orchestrator (Claude Code session, /loop 5m)._

## Merged so far
- PR #34: bootstrap + vertical slice (#1, #2, #3, #8) incl. review fixes (limits, curve cost, repeat timing, stems).
- PR #35: local asset registry (#20) — read-only scanner, SQLite registry in `~/.musicascript`, symlink/FIFO safety.
- PR #36: Ableton integration design notes (#24) — test-Set guard; Live verification still pending.
- PR #38: Music IR JSON schema, fixtures, migration registry, `musica schema`, CI drift check (#4).
- PR #39: real LLM compose via `claude-code` provider (#9); evidence in `docs/evidence/9-real-llm-compose.md`.

## In flight (4 agents, each in its own worktree)
- #12 theory core (PR #37): fixing REQUEST_CHANGES — microtonal notes rounded into 12-EDO, O(N²) slice building, voice-crossing checks, layering test; plus cli.py conflict with main.
- #10 continuous parameter control (feat/10-param-control).
- #23 plugin runtime (feat/23-plugin-runtime) — must keep GPL host libs optional, no plugin data in repo.
- #28 FastAPI backend (feat/28-backend-api), localhost only.

## Blocked / needs user
- #24/#25: open Ableton Live 12 with a new, empty Set reserved for MusicaScript tests. Existing projects must not be touched.
- Optional: update the local `claude` CLI (2.0.37 is old).

## Next
#13/#16 after #12; #11 after #10 (renderer overlap); #21, #22, #6, #31, #7.

## Notes for the next agent
- Python 3.12 via uv; run `uv sync` first.
- Grammar does not accept fractions like `9/8` as values; ratio tunings use decimals.
- `musicascript.ir.migrate` name refers to the function; import the module via importlib.
- `musica render x.json` still uses `MusicIR.from_json` (could switch to `load_ir`).
