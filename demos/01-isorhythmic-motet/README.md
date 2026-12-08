# 01 — Talea in three voices (isorhythmic motet)

An original three-voice piece in the manner of an ars nova motet, for synthesised voices
(standalone runtime, `synth.additive`). Nothing is quoted: the tenor color, the talea and the
upper voices were written for this demo.

Files: `motet.msc` (source), `sketch.py` (drafting aid that prints `motet.msc` exactly; see its
docstring), `ir.json`, `validation.json`, `analysis.json`.

## Intent and construction

- **Tenor**: an invented 10-pitch color (F3 E3 D3 G3 A3 F3 G3 C3 E3 D3) against a talea of four
  notes and one rest (3 + 2 + 1 + 3 beats, rest 1 beat). Color and talea have different
  lengths, so the color restarts in the middle of the third talea statement; ten talea
  statements = four colors. Statements 1–5 are at full values, 6–10 in diminution (halved).
- **Motetus / triplum**: fixed rhythms repeated with every tenor talea (also halved in the
  second section); pitches chosen by `sketch.py` under consonance rules (see below). The last
  statement is a hand-written cadence E3 / G#4 / C#5 → D3 / A4 / D5.
- **Tuning**: Pythagorean ratios for the 12 note names (`ratios([...])`, A4 = 440 Hz), so
  fifths are 3:2 and thirds are not pure.

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.machaut.motets#tenor-talea-color`, `composer.machaut#isorhythm` | tenor built from talea × color with unequal lengths; checked with `theory.posttonal.isorhythm_from_track` |
| `composer.machaut.motets#diminution-sections` | statements 6–10 repeat the talea in halved values |
| `composer.machaut.motets#upper-voice-isorhythm` | motetus and triplum repeat their rhythm with each talea statement (except the final cadence) — by construction, not checked |
| `composer.machaut#perfect-consonance-framework` | each talea statement starts on a perfect consonance with the tenor; long notes are consonant |
| `composer.machaut#double-leading-tone-cadence` | final cadence with two rising semitones into the octave and the fifth |
| `composer.machaut#pythagorean-frame` | tuning of the note names |

**Our own modelling choices** (not taken from a profile): the note-choice rules of `sketch.py`
(consonance set, passing-note rule, step-cost weights), the talea, the color, the voice ranges,
the tempo (90 beats/min), the timbres and the reverb. The color is *not* a chant segment, so
`composer.machaut.motets#chant-tenor` is deliberately not applied; there is no text, so
`#polytextual-layers` is not applied either.

## Checks

`validation.json`: `isorhythm_from_track(ir, "tenor")` reports color period 10, talea period 5
(four notes + rest), talea factors 1 ×5 then 1/2 ×5 — `isorhythmic: true`. The file's `passed`
flag only requires a talea to be found; the color period (10) and the talea factors are asserted
separately by `test_declared_checks` in `tests/test_demos.py`. No voice-leading
ruleset applies (the common-practice rulesets refuse the `ars_nova` style by design).

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 54.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -3.52 dBFS |
| true peak (4x oversampled) | -3.51 dBFS |
| integrated loudness (BS.1770) | -14.7 LUFS |
| loudness range | 2.6 LU |
| onsets detected | 335 |
| spectral centroid | 676 Hz |
| silence ratio | 0.006 |
| structure boundaries | none |
<!-- measured:end -->

## Limitations

- Upper voices follow simplified rules of our own (no mensural notation, no musica ficta
  except the final cadence, fourths between upper voices allowed); no medieval
  counterpoint checker exists yet, so they are not validated beyond the construction rules.
- The motetus's rhythmic repetition stops at the final cadence, so only the tenor is checked.
- Synthetic "voices" (additive partials) are a stand-in, not vocal synthesis.
