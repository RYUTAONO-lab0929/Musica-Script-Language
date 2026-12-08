# Evidence: real LLM composition (Issue #9)

Date: 2026-12-08. Runtime: standalone (numpy DSP). Platform: macOS / Apple Silicon.

## Command

```bash
uv run musica compose "A short waltz in 3/4 at 138 BPM using Bach-like imitative counterpoint between two voices: a soft FM electric piano and a plucked bass, with a quiet pink-noise air texture and a hall reverb. About 30 seconds." \
  -o out/compose_waltz --provider claude-code --max-iters 3
```

Provider: `claude-code` (local `claude -p`, no tools, strict empty MCP config), model
`claude-sonnet-5-5` (default; override with `MUSICASCRIPT_CLAUDE_MODEL`).
The model only writes MusicaScript text; compile, validation, render and analysis are deterministic.

## Result (report.json)

| Field | Value |
|---|---|
| ok / ai_generated | true / true |
| iterations | 1 (compiled without errors on first try; no audio problems) |
| wall time | 68.95 s (LLM call + compile + render + analysis) |
| duration / sr / channels | 30.0 s / 48000 Hz / 2 |
| peak / true peak | -1.00 dBFS / -0.99 dBFS |
| RMS | -16.5 dBFS |
| silence ratio | 0.0 |
| onset count | 55 |
| spectral centroid | 3269 Hz |
| stereo correlation | 0.72 |
| dominant frequencies | 415.9, 440.3, 493.6, 523.0, 587.6, 879.9, 987.6, 1046.5 Hz (G#4, A4, B4, C5, D5, A5, B5, C6) |

Stems written: `haze`, `keys`, `low`. No MIDI was used.

The generated source is committed as `examples/ai/waltz_bach_imitation.msc` and passes `musica check`.
Audio files are not committed (see `.gitignore`); regenerate with `musica render`.

## Limits

- "Bach-like imitative counterpoint" here means the LLM wrote a subject, a transposed answer,
  a countersubject and an episode. It has not yet been checked by the theory engine (#12),
  and no claim is made about stylistic fidelity.
- A single run was recorded; LLM output is not deterministic across runs.
