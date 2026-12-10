# Evidence: multi-role composition agent, real provider (Issue #26)

Date: 2026-12-09. Runtime: standalone (numpy DSP). Platform: macOS / Apple Silicon.
Provider: `claude-code` (local `claude -p` 2.0.37, the user's existing login, no tools, strict
empty MCP config, default model `claude-sonnet-5-5`). No API key was used. This was a real
run, not the scripted fake provider.

## Command

```bash
uv run musica compose-team "A short original piece of about 30 seconds, 2/4 or 4/4 at about 84 BPM, with two-voice imitative counterpoint informed by Bach's fugal practice: a subject, an answer at the fifth and a short sequential episode. Soft FM keyboard voice, plucked bass voice, quiet pink-noise air, small hall reverb." \
  -o out/team26 --provider claude-code --profile composer.bach.fugue \
  --max-calls 12 --max-iters 4 --review-rounds 1 --max-wall-s 1500
```

Asset registry: none exists on this machine, so the orchestrator got
`asset_search.consulted = false` (no assets used).

> Note (2026-12-10, #259): since PR #258 (#255) this key is named
> `asset_search.consulted_material_search`; the record above keeps the name used at the time.

## Result (report.json)

| Field | Value |
|---|---|
| ok / ai_generated | true / true |
| stop_reason | `completed` (critic asked for a revision, the one review round was used) |
| LLM calls | 9 (cap 12) |
| program versions | 3 (cap 4): composer v1, arranger v2, arranger v3 after critique |
| compile errors | none: every version compiled on its first attempt, so no compile-error revision loop ran in this real run (that path is covered by the fake-provider tests) |
| wall time | 527.3 s for the agent (`time -p` real 529.0 s incl. `uv run`) |
| estimated tokens | 26 509 in / 7 704 out (`ceil(chars/4)`, not a tokenizer count); cost `null` (subscription CLI, no per-call price) |

Calls and measured durations:

| # | role | s | notes |
|---|---|---|---|
| 1 | historian | 17.6 | used 3 claims of `composer.bach.fugue`; 0 rejected claim ids |
| 2 | theorist | 36.9 | chose `common_practice.basic`, style `baroque`, 4/4, 84 BPM, 15 constraints; stated which constraints the ruleset does not enforce |
| 3 | orchestrator | 12.9 | **parse error**: a `pitch_register` string was over the 100-char limit, so the hand-off was recorded as `null` (limit widened afterwards, regression test added) |
| 4 | sound_designer | 13.1 | 0 device/param problems |
| 5 | performance_designer | 32.7 | |
| 6 | composer | 241.6 | v1 |
| 7 | arranger | 101.8 | v2 |
| 8 | critic | 25.1 | verdict `revise`, confidence `low`, 10 observations, 5 revision requests; all evidence keys were present in its inputs |
| 9 | arranger | 42.0 | v3 (applied the critique) |

Theory validation (`common_practice.basic`): passed, 0 hard / 0 soft violations, 0
not-analysed, for all three versions. That ruleset checks only basic common-practice rules;
it does not check imitation, answers at the fifth or episodes (the critic noted this too).

### Final version (v3), standalone render

| Metric | v1 composer | v2 arranger | v3 arranger (final) |
|---|---|---|---|
| duration | 32.0 s | 32.0 s | 34.0 s |
| peak | -1.00 dBFS | -1.00 dBFS | **-1.21 dBFS** |
| true peak | -0.94 dBFS | -0.92 dBFS | **-1.20 dBFS** |
| RMS | -13.48 dBFS | -14.81 dBFS | -14.85 dBFS |
| spectral centroid | 4164 Hz | 4474 Hz | 2033 Hz |
| onsets | 59 | 53 | 62 |
| silence ratio | 0.044 | 0.048 | 0.104 |
| stereo correlation | 0.912 | 0.922 | 0.922 |

v3 render report: 48 000 Hz, 2 channels, pre-ceiling peak -1.21 dBFS, safety gain 0.0 dB,
render 0.81 s, **`midi_used: false`**. Dominant frequencies 392.0, 440.0, 494.0, 523.6, 587.3,
1320.2, 1481.2, 1570.0 Hz.

IR summary (v3): "Fugato in A minor", 4/4, 84 BPM, 12-EDO; instruments `synth.fm`,
`synth.pluck`, `synth.noise`; buses `small_hall` (lowpass → reverb with a mix curve) and
`air_bus` (highpass → lowpass → gain); tracks keys (54 notes, 349–659 Hz), bass (43 notes,
131–247 Hz, enters at 5.714 s), air (1 tone); 98 events.

The critic's requests (less FM brightness, true peak at or below -1 dBFS, a later air fade)
match the measured change from v2 to v3: centroid 4474 → 2033 Hz and true peak -0.92 →
-1.20 dBFS. This is a measurement, not a claim that v3 sounds better.

The final source is committed as `examples/ai/fugato_multi_role.msc` and passes
`musica check`. Audio and the report are not committed. Regenerate with `musica render`.

## Limits

- One recorded run; LLM output is not deterministic across runs.
- The "subject / tonal answer / episode" labels in the source comments are the LLM's own;
  no implemented tool checks them, and no claim of stylistic fidelity to Bach is made.
- Local CLI configuration can influence provider output (e.g. reply language: some
  arranger `summary` text was not in English). The JSON hand-offs and programs were
  unaffected.
- The orchestration hand-off was lost in this run (see call 3); later roles worked from the
  theory plan alone for part layout.
