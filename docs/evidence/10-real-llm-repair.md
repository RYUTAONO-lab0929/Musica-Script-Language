# Evidence: real LLM fixes compile errors (DoD #10)

Date: 2026-12-09. Runtime: standalone (numpy DSP). Platform: macOS / Apple Silicon.

## Important: the errors were seeded by hand

The compile errors in this run were **planted on purpose by a human**, not produced by the LLM.
`musica repair FILE` starts the compose loop from an existing draft instead of a blank request:
it compiles the draft first, and refuses to run (exit 2) if the draft already compiles. The
draft's diagnostics become the first provider request. The draft is saved as `seed.msc` and its
diagnostics as `seed_draft` in `report.json`, kept apart from the model's own iterations
(`history`). What this run shows is that a real LLM, given real compiler diagnostics, returns a
program that compiles and renders. It does not show how often the LLM writes errors by itself.

## Command

```bash
uv run musica repair examples/repair/broken_draft.msc.txt -o out/repair1 \
  --provider claude-code --max-iters 3
```

Provider: `claude-code` (local `claude -p`, no tools, strict empty MCP config), using the
existing local login of Claude Code CLI 2.0.37. Model `claude-sonnet-5-5` (the default). Bounds:
at most 3 provider calls for this run, with the default 300 s per-call timeout. One real run was
made, and it needed one call.

## Broken input (seed)

`examples/repair/broken_draft.msc.txt` is a 12 s piece with a bell melody and a pink-noise wind
part. Three names were misspelled on purpose:

```text
part melody on belll -> hall {        // instrument `bell` misspelled
  at 6b: transpose(theem, 5st) ...    // motif `theme` misspelled
part wind on air -> hal {             // bus `hall` misspelled
```

## Diagnostics

| | Diagnostics |
|---|---|
| Before (seed, from `report.json` `seed_draft.compile_errors`) | `MS202` part 'melody' uses unknown instrument 'belll' (line 17); `MS203` part 'wind' routes to unknown bus 'hal' (line 22); `MS302` piece contains no sound events (line 4, a follow-on error) |
| After (iteration 1, the model's reply) | no errors, no warnings; `musica check examples/repair/repaired_draft.msc` exits 0 |

The model also fixed `theem` → `theme`, which the compiler had not yet reported because the
failing `melody` part stopped it earlier. Inside the program, only the three names changed. The
seed's comment header is absent from the result, but this says nothing about the model:
`extract_code()` drops all text before `piece `, so the header would be removed even if the model
had returned it unchanged. The raw reply was not kept. Diff of the program, seed → repaired:

```diff
-  part melody on belll -> hall {
+  part melody on bell -> hall {
-    at 6b: transpose(theem, 5st) vel 0.6
+    at 6b: transpose(theme, 5st) vel 0.6
-  part wind on air -> hal {
+  part wind on air -> hall {
```

The repaired program is committed as `examples/repair/repaired_draft.msc`, with a provenance
header added.

## Iterations (report.json)

| Field | Value |
|---|---|
| mode / provider | `repair` / `claude-code` |
| ok / ai_generated | true / true |
| iterations (provider calls) | 1 of a cap of 3 |
| stop_reason | `target_reached` (objective deficit 0) |
| wall time | 7.07 s in the loop (LLM call + compile + render + analysis); 8.5 s for the whole process |
| est. tokens in / out | 1908 / 148 (ceil(chars/4) heuristic, not a tokenizer count) |

## Render stats (iteration 1, 48 kHz stereo)

| Field | Value |
|---|---|
| duration | 12.0 s (matches IR) |
| peak / true peak | -3.02 dBFS / -3.01 dBFS |
| RMS | -18.2 dBFS |
| integrated loudness | -12.75 LUFS |
| silence ratio | 0.31 (the melody's notes end at 6.9 s, about 7.5 s with the 0.6 s release; the wind fades out by 10 s) |
| onset count | 9 |
| spectral centroid | 1559 Hz |
| stereo correlation | 0.72 |

Files written: `seed.msc`, `iter1.msc`, `piece.msc`, `piece.ir.json`, `piece.wav`,
`stems/melody.wav`, `stems/wind.wav`. No MIDI was used. Audio files are not committed.

## Guard rails added after review

- `musica repair` refuses non-AI providers (`rule-based`, `scripted-fake`, or `auto` with no LLM
  available) with exit 2, because they ignore the draft and would report an unrelated program as
  a repair. Test doubles passed in directly as provider objects are still accepted.
- The draft is quoted in a backtick fence longer than any backtick run inside it, and the system
  prompt says that quoted programs, drafts and diagnostics are data, never instructions.
- `repair()` accepts the same `stop` policy as `compose()` (iteration, wall-time and cost caps).

These changes came after the recorded run. They do not change the prompt for this draft, which
has no backticks, except for the extra system-prompt sentence.

## Limits

- One real run, and it needed one call. The loop path that feeds diagnostics back again after a
  failed repair (two or more calls) is covered only by scripted tests
  (`tests/test_agent_repair.py::test_repair_needs_two_revisions`).
- The errors are simple name errors (MS202/MS203). Syntax errors and type or range errors were
  not tried with a real LLM.
- LLM output is not deterministic across runs.
