# 11 — Drift ring (8-channel spatial piece)

An original piece for an 8-loudspeaker ring (`speakers ring8`, channel k at k × 45°), rendered
by the standalone runtime only (own DSP: FM and pluck synthesis, 2-D VBAP panning, a shared
reverb). It is deliberately short (34 s).

Files: `ring.msc` (source), `ir.json`, `validation.json`, `analysis.json`.

## Construction

| source | position | material |
|---|---|---|
| `s0` … `s7` | fixed, one per loudspeaker (azimuth k × 45°, 1.5 m) | a two-note figure repeated with period 3.0 + 0.1 k s (3.0, 3.1, …, 3.7 s); FM bells on even, plucks on odd loudspeakers |
| `spiral` | two counter-clockwise turns (−360° → +360°) while approaching from 5 m to 1 m | a low FM tone (D2) whose modulation index rises and falls |

All eight loops start together and drift apart, so which loudspeakers sound together changes
continuously and moves around the ring. All pitches are in D dorian; which pair belongs to
which loudspeaker is our own choice.

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.stockhausen#space-as-parameter` | the position of every source is composed: eight fixed sources defined by place, one moving source defined by its path |

Nothing else is taken from a profile. **Our own modelling choices**: the loop periods (a
fixed 0.1 s increment per loudspeaker), the figures, the spiral path, the timbres, the
1.5 m / 5 m → 1 m distances, the reverb; 8 loudspeakers at 45° steps.

## Checks

No theory ruleset beyond `generic.ranges` applies (range 40–2000 Hz given in `meta`): passed,
hard 0, soft 0. The tests check that the IR declares `ring8` with 8 channels and that every one
of the 8 rendered channels carries signal (RMS above −60 dBFS).

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 34.00 s |
| channels / sample rate | 8 / 48000 Hz |
| sample peak | -1.97 dBFS |
| true peak (4x oversampled) | -1.97 dBFS |
| integrated loudness (BS.1770) | -12.0 LUFS |
| loudness range | 3.8 LU |
| onsets detected | 80 |
| spectral centroid | 3297 Hz |
| silence ratio | 0.075 |
| structure boundaries | 3.1, 6.2, 28.9 s |
<!-- measured:end -->

## Limitations

- 2-D VBAP on a horizontal ring with 1/r distance attenuation; no Doppler, no elevation, no
  room model beyond one shared reverb (panned per track like the dry signal).
- The integrated loudness uses the default channel weights of `analysis.loudness` for 8
  channels, not a standard for this layout.
- No binaural or stereo reduction is provided.
