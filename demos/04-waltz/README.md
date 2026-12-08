# 04 — Waltz in F (waltz in 3/4)

An original waltz in F major, 3/4 at 168 beats/min: intro (4 bars), A (8 bars, ending on the
dominant), A' (ending on the tonic), B (D minor, returning through C7), A', coda. FM lead,
plucked chords on beats 2 and 3, a short bass note on beat 1. Standalone runtime.

Files: `waltz.msc` (source; uses v0.2 sections, `form` and a `def` for the accompaniment),
`ir.json`, `validation.json`, `analysis.json`.

## Profile claims applied

None. No knowledge profile in this repository covers the waltz, so every choice here — form,
harmony, the "bass on 1, chord on 2 and 3" accompaniment, tempo, timbres — is our own
modelling, not a historical claim.

## Checks

`validation.json`: `common_practice.basic` (parallel fifths/octaves, voice crossing between
melody, chords and bass) — passed, hard 0, soft 0. While writing, the first draft had five
parallels (melody vs. bass and vs. the chord's top note); they were removed by changing two
bass notes, the cadence of A', the coda melody and the final chord voicing.

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 44.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -3.61 dBFS |
| true peak (4x oversampled) | -3.60 dBFS |
| integrated loudness (BS.1770) | -14.5 LUFS |
| loudness range | 4.5 LU |
| onsets detected | 114 |
| spectral centroid | 3045 Hz |
| silence ratio | 0.056 |
| structure boundaries | 0.4, 42.4 s |
<!-- measured:end -->

## Limitations

- Strictly in time: no rubato or the anticipated second beat sometimes heard in dance
  performance (the language has tempo ramps, but none is used here).
- The ruleset sees only the top note of each chord, so inner chord voices are not checked.
