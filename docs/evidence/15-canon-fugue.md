# Evidence — #15 canon and fugue construction

Date: 2026-12-09 · Machine: Apple Silicon (arm64), macOS · Python 3.12 (uv) · standalone runtime.

## Commands

```bash
uv run python examples/fugue_exposition.py -o out/fugue_exposition.ir.json
uv run musica validate out/fugue_exposition.ir.json --ruleset common_practice.chorale
uv run musica render out/fugue_exposition.ir.json -o out/fugue_exposition.wav --report out/report.json
```

(`out/` was a temporary directory and has been deleted; nothing generated is committed.)

## Generated exposition (seed 0)

Subject: a test subject written for the example (G4 C5 B4 A4 B4 C5 D5 E5 D5 C5, 8 beats, C
major). It opens 5̂–1̂, so the answer is tonal: C G F# E F# G A B A G (head of 2 notes
mutated, the rest a fifth up). Entries: alto subject (beat 0), soprano answer (8), tenor
subject (16), bass answer (24), then a 12-beat episode (subject's first 4 beats in the alto,
three times, each one step lower). 72 bpm.

| Check | Measured |
|---|---|
| `musica validate ... --ruleset common_practice.chorale` | **passed**: hard 0, soft 24, statistical 0, aesthetic 0, excepted 0, not analysed 0 |
| Note events per track | soprano 38, alto 50, tenor 30, bass 20 |
| Search nodes (beam 24) | countersubject 2,379; free voices 1,950–3,211 each; all on the first attempt; 7 short rests (single notes) in free voices; no voice rests for a whole entry |
| Generation wall clock (`/usr/bin/time -p`, whole script incl. interpreter start) | 0.30 s real |
| Determinism | two runs → identical IR JSON (SHA-256 `3849a45269fc2df958cdf11c95c4dfdfde4dd5d12c5d0dfe13e65c2e1b2da2b0`) |

## Render (standalone runtime, 48 kHz stereo)

| Measure | Value |
|---|---|
| Duration | 37.667 s |
| Peak | −1.00 dBFS (true peak −0.99 dBFS); pre-ceiling peak +4.79 dBFS → safety gain −5.79 dB |
| RMS | −14.40 dBFS |
| Onset count (analysis) | 166 |
| Finite samples | yes |
| Render time (reported) | 0.2 s |

The onset count is the audio analyser's estimate; the IR has 138 note events, and onsets of
simultaneous notes in different voices are not separated by the analyser.

## Tests

`tests/test_fugue_canon.py` (33 tests), including the acceptance test
`test_four_voice_exposition_passes_all_hard_constraints` (4-voice exposition, both hard rules
of `common_practice.chorale` applied, 0 hard violations, independently re-validated with
`common_practice.basic`), minor-key tonal expositions with episodes for three seeds, canons
(3 voices, inversion, augmentation), a canon that *fails* and reports
`common_practice.chorale.parallel_fifths` with location/rule/reason, node-cap and time-limit
errors, and scope refusals (styles serialism/medieval/ars_nova/spectral; tunings
edo19/edo31/ratios7; loader errors for medieval and `edo19` profile scopes).

Not measured: listening quality. Passing the hard rules says nothing about artistic value.
