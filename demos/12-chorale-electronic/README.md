# 12 — Chorale and circuits (four-part chorale with live-electronic treatment)

An original four-part chorale in A minor, played by organ-like additive voices and treated
electronically: a feedback delay, saturation and a sweeping low-pass filter on the voices' bus,
plus unpitched noise and grain layers between and under the phrases. Standalone runtime only
(own DSP; no samples, no plugins). Neither the melody nor the harmony is taken from a chorale.

Files: `hybrid.msc` (source), `sketch.py` (prints `hybrid.msc` exactly: soprano and chords by
hand, alto/tenor/bass found by demo 02's voice-leading search, which it imports; see its
docstring), `ir.json`, `validation.json`, `analysis.json`.

## Form

| time (s) | chorale | electronics |
|---|---|---|
| 0–8 | — | a pink-noise sweep alone (filter 200 Hz → 5 kHz → 900 Hz) |
| 8–16 | phrase 1, i V i iv i iv V (half cadence) | dry |
| 16–24 | phrase 2, i VII III VI VII VII III (cadence in C major) | feedback delay (375 ms) and saturation fade in on the voices |
| 24–32 | — | an unpitched sine-grain cloud; the delay tail dies away |
| 32–40 | phrase 3, iv V i V7 i iv V (half cadence) | low-pass on the voices opening from 300 Hz to 8 kHz |
| 40–48 | phrase 4, i iv VI V i V i (ends V6–i, bass G#3–A3: not a root-position authentic cadence) | dry voices over a thinning grain cloud |
| 48–56 | — | noise sweep closing down, then room |

The electronic layers contain no pitched notes (pitchless `tone` events), so the chorale rules
see exactly the four voices; the processing acts on the bus, not on the notes.

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.bach.chorales#parallels-rare` | parallel (and contrary) fifths/octaves are excluded by the search and checked by `common_practice.chorale`, also across the electronic interlude |
| `composer.bach.chorales#voice-ranges` | voices stay inside the conventional SATB ranges the ruleset uses (a classroom convention; the profile's measured ranges are wider) |
| `composer.bach.chorales#soft-conventions-are-tendencies` | the soft rules are treated as tendencies; here none is violated |
| `composer.bach#temperament-debated` | 12-EDO at A4 = 440 Hz is a modelling convention |

**Our own modelling choices**: the melody, the chord of each beat, the A-minor chord table of
the search, the whole electronic part (which effects, when, how much), the timbres, the tempo
(60 beats/min), `meta.style = "baroque"` (the scope tag of the chorale ruleset; the piece as a
whole is a hybrid, not a baroque piece).

## Checks

`validation.json`: `common_practice.chorale` with `meta.key = A minor` — passed, hard 0,
soft 0.

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 56.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -1.91 dBFS |
| true peak (4x oversampled) | -1.91 dBFS |
| integrated loudness (BS.1770) | -12.1 LUFS |
| loudness range | 18.2 LU |
| onsets detected | 267 |
| spectral centroid | 856 Hz |
| silence ratio | 0.003 |
| structure boundaries | 31.9, 48.0 s |
<!-- measured:end -->

## Limitations

- Note-against-note texture, as in demo 02; the search optimises motion, not musical
  interest.
- The rules check the written notes; the delay and saturation add echoes and harmonics that no
  ruleset sees (that is the point of the hybrid, but it means the check says nothing about the
  processed sound).
- "Live electronics" here means bus processing automated by control curves in an offline
  render; nothing reacts to the voices' audio.
