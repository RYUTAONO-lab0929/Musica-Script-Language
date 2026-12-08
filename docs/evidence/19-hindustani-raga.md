# Evidence: Hindustani rāg/tāl profile and JI example (Issue #19)

Date: 2026-12-09. Runtime: standalone (numpy DSP). Platform: macOS / Apple Silicon.

## Command

```bash
uv run musica render examples/raga_yaman.msc -o out/yaman.wav --stems out/stems --report out/report.json
```

The piece declares `tuning ratios([...12 5-limit ratios...], a4: 440hz, tonic: 220hz)`
(tuning key `ratios12`, not `edo12`), `meta.style: "hindustani"`, Sā = 220 Hz.
Audio files are not committed.

## Render report (measured)

| Field | Value |
|---|---|
| duration / sr / channels | 45.0 s / 48000 Hz / 2 |
| render time | 0.92 s |
| peak / true peak | -9.82 dBFS / -9.76 dBFS (safety gain 0 dB) |
| RMS | -23.9 dBFS |
| silence ratio | 0.04 |
| onset count | 65 |
| spectral centroid | 4116 Hz |
| stereo correlation | 0.85 |
| dominant frequencies | 206.27, 220.0, 247.74, 274.93, 440.0, 550.05, 660.0, 742.68 Hz |
| MIDI used | no |

## Fundamental of sustained melody notes (melody stem, FFT peak, 2^22-point, Hann)

| Svara | measured Hz | 5-limit JI Hz | 12-EDO Hz | measured − JI (cents) | measured − 12-EDO (cents) |
|---|---|---|---|---|---|
| N. (15/16) | 206.26 | 206.25 | 207.65 | +0.06 | −11.67 |
| Sa (1/1) | 220.00 | 220.00 | 220.00 | +0.01 | +0.01 |
| Ga (5/4) | 275.00 | 275.00 | 277.18 | +0.01 | −13.68 |
| Dha (5/3) | 366.68 | 366.67 | 369.99 | +0.06 | −15.58 |

So the example renders in its own tuning, not 12-EDO. (The JI ratios are MusicaScript's
model, not a claim about how Yaman is intoned; see `culture.hindustani` tuning claims.)

## Analysis tools on the compiled example

- `raga_grammar_from_track(ir, "melody", "yaman")`: conforms (0 issues, 0 off-grid notes),
  41 notes, vādī Ga rank 1 (share 0.232 by duration), saṃvādī Ni share 0.143 (rank 4),
  pakaḍ occurrences 6.
- `tala_check_track(ir, "tal", "tintal", sam_beat=24)`: 32 onsets, 2 on sam, all on mātrās,
  8 onsets in each vibhāg (x, 2, 0, 3), no problems; khālī pulses are softer than tālī pulses.

Both are asserted in `tests/test_hindustani.py` (which also renders the piece at 22.05 kHz and
checks the sustained Ga within 2 cents of 275 Hz and > 10 cents from 12-EDO).
