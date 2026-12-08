# HANDOFF

_Last updated: 2026-12-08 23:20 JST by the orchestrator (Claude Code session, /loop 5m)._

## Done this cycle
- Bootstrap: spec persisted verbatim (docs/PRODUCT_SPEC.md), governance docs, 3 ADRs, agent definitions, CI.
- GitHub: 21 labels, 9 milestones, 33 issues (#1–#33) with dependencies; see docs/ROADMAP.md.
- Vertical slice working: grammar → parser → compiler/type checker → Music IR → standalone DSP → WAV/stems → analysis; `musica` CLI; compose loop with provider abstraction.
- Evidence: 68 tests pass; ruff/mypy clean; examples/hello.msc renders 12 s in 0.16 s, RMS −19.1 dBFS, no MIDI.

## In flight
- Branch `chore/bootstrap` → PR closing #1, #2, #3, #8.

## Blocked
- #9 (MS-021) real-LLM compose: local `claude` CLI login revoked (401). Needs the user to run `claude` → `/login` (or set an API key).

## Next (dependency-free, can run in parallel, max 4 agents)
1. #4 MS-012 IR schema file, fixtures, migration scaffold.
2. #12 MS-030 theory engine core.
3. #20 MS-040 asset registry (read-only scanner).
4. #24 MS-051 Ableton integration research/ADR.
Then #10/#11 runtime features, #6 property tests.

## Notes for the next agent
- Python 3.12 via uv; run `uv sync` first. Package installs from `src/` (hatchling).
- Grammar keywords (`at`, `repeat`, `curve`, `interp`, …) cannot be used as names.
- Instrument-parameter curves are sampled at note onset in v0.1 (#10 makes them continuous).
