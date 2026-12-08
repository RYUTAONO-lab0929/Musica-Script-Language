# Evidence — #15 canon and fugue construction

Date: 2026-12-09 (re-measured after the review fixes of PR #84) · Machine: Apple Silicon (arm64), macOS · Python 3.12 (uv) · standalone runtime.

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
| `musica validate ... --ruleset common_practice.chorale` | **passed**: hard 0, soft 12, statistical 0, aesthetic 0, excepted 0, not analysed 0 |
| Note events per track | soprano 38, alto 48, tenor 31, bass 20 (137 in total) |
| Search nodes (beam 24, one shared budget) | 17,162 in total; countersubject 2,076 (complementary rhythm, no rest after the 2-beat tonal head); free voices 1,703–3,224 each, all on the first attempt; 8 single-note rests in free voices (at most 2 per line, cap = a quarter of the notes); no voice rests for a whole entry |
| Generation wall clock (`/usr/bin/time -p`, whole script incl. interpreter start) | 0.29 s real |
| Determinism | two runs → identical IR JSON (SHA-256 `9b259b2e25cb2f24764c44197bfce7e71d745a39bc059de0a07b203939a4b600`) |

## Render (standalone runtime, 48 kHz stereo)

| Measure | Value |
|---|---|
| Duration | 37.667 s |
| Peak | −1.00 dBFS (true peak −0.99 dBFS); pre-ceiling peak +4.26 dBFS → safety gain −5.26 dB |
| RMS | −13.99 dBFS |
| Onset count (analysis) | 185 |
| Finite samples | yes |
| Render time (reported) | 0.18 s |

The onset count is the audio analyser's estimate, not a count of IR events (the IR has 137
note events); the two are not expected to match and the difference was not investigated.

## Tests

`tests/test_fugue_canon.py` (61 tests), including the acceptance test
`test_four_voice_exposition_passes_all_hard_constraints` (4-voice exposition, both hard rules
of `common_practice.chorale` applied, 0 hard violations, independently re-validated with
`common_practice.basic`), minor-key tonal expositions with episodes for three seeds, canons
(3 voices, inversion, augmentation), a canon that *fails* and reports
`common_practice.chorale.parallel_fifths` with location/rule/reason, node-cap and time-limit
errors, and scope refusals (styles serialism/medieval/ars_nova/spectral; tunings
edo19/edo31/ratios7; loader errors for medieval and `edo19` profile scopes). Added after the
review: a sweep over all 24 SATB entry orders (16 succeed with a countersubject that sounds
throughout after the tonal head, 8 raise `SearchFailed`; for the minor test subject 10
succeed and 14 raise), a node cap that is above every single search but below the call's
total (raises), argument validation, chromatic notes in a minor canon, `subject_from_track`
rests/grid, and the pinned G A B C → C E F# G answer.

Shared budget, measured: a 128-beat subject (the example subject ×16) with
`SearchLimits(max_seconds=1.0, max_nodes=150000)` and with `max_nodes=5000000` raised
`SearchLimitError` ("time limit 1s reached") after 1.0 s wall clock in both cases (before
the fix the same call ran 4.1 s and 278,325 nodes, as measured by the reviewer).

Not measured: listening quality. Passing the hard rules says nothing about artistic value.
