# 09 — Talea of grains (granular isorhythm, no MIDI)

An original granular piece whose time structure is a medieval isorhythm. Every sound is a cloud
of Hann-windowed grains made by the standalone runtime's own `synth.granular` (sine or noise
grains; no samples, no plugins). There is no MIDI anywhere: the source has no note names, no
MIDI note numbers and no 12-EDO degrees — every pitch is written as a frequency in Hz — and the
render report records `midi_used: false`.

Files: `grains.msc` (source), `ir.json`, `validation.json`, `analysis.json`.

## Construction

| layer | color (Hz) | talea (beats; tempo 50) | statements |
|---|---|---|---|
| tenor cloud (sine grains, 90–120 ms) | 146.667, 123.75, 165, 110, 139.219, 185.625 — ratios 4/3, 9/8, 3/2, 1, 81/64, 27/16 over 110 Hz | 3, 2, rest 1, 1, 2 (four clouds, one rest) | 6 taleas = 4 colors; statements 4–6 in halved values |
| motetus cloud (sine grains, 18–40 ms) | 586.667, 495, 660, 440 — ratios 4/3, 9/8, 3/2, 1 over 440 Hz | 1, 1, 2, 1, rest 1, 1, 2 (six clouds, one rest) | the same 9-beat talea length as the tenor, also halved in statements 4–6 |
| bed (noise grains) | unpitched | one 50 s cloud | its density thins from 60 to 4 grains/s |

Talea and color have different lengths (tenor: 4 clouds against 6 frequencies; motetus: 6
against 4), so each color restarts in the middle of a talea. Grain length, density and pitch
jitter change between the full-value and the diminished section (continuous control curves).
The frequencies are written to three decimals, so the ratios are approximate at that
precision.

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.machaut#isorhythm`, `composer.machaut.motets#tenor-talea-color` | a lower voice built from a talea and an independent color of a different length; checked with `theory.posttonal.isorhythm_from_track` |
| `composer.machaut.motets#diminution-sections` | statements 4–6 repeat the talea in halved values |
| `composer.machaut.motets#upper-voice-isorhythm` | the upper cloud is isorhythmic too, with a talea of the tenor's length; checked like the tenor |
| `composer.machaut#pythagorean-frame` | the frequencies are 3-limit (Pythagorean) ratios over 110 Hz and 440 Hz |

Not applied: `composer.machaut.motets#chant-tenor` (the color is not a chant segment),
`#polytextual-layers` (no text), `composer.machaut#perfect-consonance-framework` (the
vertical sonorities were not chosen by consonance rules).

**Our own modelling choices**: carrying isorhythm into granular synthesis at all (each talea
note becomes a grain cloud of that duration and centre frequency); the colors, taleas, tempo,
grain parameters and their curves; the noise bed; `meta.style = "isorhythmic"` (the scope tag
of the isorhythm analysis).

## Checks

`validation.json`:

- isorhythm(tenor): isorhythmic, talea period 5 events (4 clouds + 1 rest), color period 6,
  talea factors 1, 1, 1, 1/2, 1/2, 1/2;
- isorhythm(motetus): isorhythmic, talea period 7 events (6 clouds + 1 rest), color period 4,
  same factors;
- `generic.ranges` (default audible band, as no instrument range applies): passed, hard 0,
  soft 0.

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 54.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -3.40 dBFS |
| true peak (4x oversampled) | -3.40 dBFS |
| integrated loudness (BS.1770) | -16.7 LUFS |
| loudness range | 2.7 LU |
| onsets detected | 419 |
| spectral centroid | 2662 Hz |
| silence ratio | 0.070 |
| structure boundaries | none |
<!-- measured:end -->

## Limitations

- Grain onsets are random (Poisson, seeded), so the clouds have no internal rhythm; the
  talea is heard as the succession of cloud entries and centre frequencies.
- The analysis layer derives a nearest 12-EDO reference for each note internally (for its own
  reports); nothing of it enters the render.
- The isorhythm check reads the IR (durations and frequencies), not the audio.
