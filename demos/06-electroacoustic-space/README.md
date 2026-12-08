# 06 — Moments in a ring (electroacoustic, 8 channels)

An original electroacoustic piece for an 8-loudspeaker ring (`speakers ring8`, channel k at
k × 45°), made only with the standalone runtime's own synthesis (sine, noise, FM, pluck) — no
samples, no plugins. It applies documented principles of Stockhausen's electronic and spatial
work; it does not imitate or reconstruct any of his pieces.

Files: `space.msc` (source; v0.2 sections and `form`), `ir.json`, `validation.json` (no ruleset
applies, so it only records that), `analysis.json`.

## Four moments

| moment | time (s) | material |
|---|---|---|
| continuum | 0–15 | 480 noise clicks, one every 1/8 beat while the tempo falls linearly from 1000 to 22 beats/min: the rate falls from ~133 to ~3 clicks/s, crossing ~16/s after about 8 s; one clockwise turn |
| spectra | 15–30 | six sine-tone spectra with inharmonic partials written in Hz (e.g. 110, 264, 429, 616, 781 Hz), two sources that swap opposite positions (0°/180°, then 90°/270°) |
| rotation | 30–45 | filtered pink-noise band turning twice (slow, then fast) with a cutoff sweep; an FM chime jumping between loudspeakers in the fixed order 0°, 135°, 270°, 45°, 180°, 315°, 90°, 225° |
| contact | 45–60 | plucked tones in front; FM tones on the same pitch classes approach from behind (6 m → 1 m) |

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.stockhausen#electronic-sound-synthesis` | "spectra": timbres composed from individual sine tones |
| `composer.stockhausen#space-as-parameter`, `composer.stockhausen.space-and-moment#loudspeaker-groups` | position and movement on a loudspeaker ring are composed in every moment |
| `composer.stockhausen.space-and-moment#rotation-and-movement` | continuous rotation, sounds set against each other at opposite points, a loop between loudspeakers in a fixed order |
| `composer.stockhausen.space-and-moment#time-continuum` | "continuum": one impulse series passes from pitch (>16/s) into rhythm |
| `composer.stockhausen.space-and-moment#moment-form` | four self-contained sections; their order is a free choice, not a development |
| `composer.stockhausen.space-and-moment#contacts` | "contact": electronic tones approach instrument-like plucked tones, with distance strengthening the contact |

**Our own modelling choices**: every frequency, duration, trajectory and the moment order;
the linear tempo ramp as the way to make the click rate glide; 8 loudspeakers at 45° steps
(the profile documents 4 × 2 loudspeakers in a different geometry for the historical works).

## Checks

No theory ruleset applies. The test checks the IR declares `ring8` with 8 channels and that
every one of the 8 rendered channels carries signal (RMS above −60 dBFS).

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 63.00 s |
| channels / sample rate | 8 / 48000 Hz |
| sample peak | -3.31 dBFS |
| true peak (4x oversampled) | -3.30 dBFS |
| integrated loudness (BS.1770) | -15.7 LUFS |
| loudness range | 16.8 LU |
| onsets detected | 255 |
| spectral centroid | 2410 Hz |
| silence ratio | 0.098 |
| structure boundaries | 15.0, 30.0 s |
<!-- measured:end -->

The structure analysis places boundaries at 15.0 s and 30.0 s, the first two moment joins; the
join at 45 s (rotation → contact) is not detected.

## Limitations

- 2-D VBAP on a horizontal ring with 1/r distance attenuation; no Doppler, no elevation, no
  room model beyond a shared reverb (which, like the dry signal, is panned per track).
- The integrated loudness uses the default channel weights of `analysis.loudness` for 8
  channels, not a standard for this layout.
- Loudness and onset figures describe the 8-channel file; a binaural or stereo reduction is
  not provided.
