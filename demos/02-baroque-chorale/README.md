# 02 — Chorale in G (four-part chorale)

An original four-part chorale in G major: four two-bar phrases, each ending on a half-note
fermata (half cadence, authentic cadence, half cadence on V of E minor, authentic cadence).
Organ-like additive voices, standalone runtime. Neither the melody nor the harmony is taken
from a chorale.

Files: `chorale.msc` (source), `sketch.py` (prints `chorale.msc` exactly: soprano and chords
by hand, alto/tenor/bass found by a small voice-leading search — see its docstring),
`ir.json`, `validation.json`, `analysis.json`.

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.bach.chorales#parallels-rare` | parallel (and contrary) fifths/octaves are excluded by the search and checked by `common_practice.chorale` |
| `composer.bach.chorales#voice-ranges` | voices stay inside the conventional SATB ranges the ruleset uses (a classroom convention; the profile's measured ranges are wider) |
| `composer.bach.chorales#chord-vocabulary` | tertian triads and one dominant seventh, major key with one tonicised minor (V/vi → vi) |
| `composer.bach.chorales#cadences-at-fermatas` | every fermata is an authentic or half cadence |
| `composer.bach.chorales#soft-conventions-are-tendencies` | the soft rules (spacing, overlap, leading tone) are treated as tendencies; here none is violated |

**Our own modelling choices**: the melody, the chord of each beat, the search costs (least
total motion, root doubling preferred, missing fifth and first inversion penalised), the tempo
(56 beats/min, fermatas written as half notes rather than held longer), the organ-like timbres.

## Checks

`validation.json`: `common_practice.chorale` — passed, hard 0, soft 0 (with `meta.key = G
major`, so the leading-tone rule is active).

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 37.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -2.67 dBFS |
| true peak (4x oversampled) | -2.67 dBFS |
| integrated loudness (BS.1770) | -13.2 LUFS |
| loudness range | 1.6 LU |
| onsets detected | 243 |
| spectral centroid | 540 Hz |
| silence ratio | 0.035 |
| structure boundaries | none |
<!-- measured:end -->

## Limitations

- Note-against-note texture only (no passing notes or suspensions), so it is plainer than
  the chorale style it refers to; the search optimises motion, not musical interest.
- The fermata is only a notated long note; no ritardando or hold.
- 12-EDO at A4 = 440 Hz is a modelling convention (`composer.bach#temperament-debated`).
