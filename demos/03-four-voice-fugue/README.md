# 03 — Fugue in D minor with inversion (four-voice fugue)

A four-voice fugue on an original subject (D A F E D C# D G F E D, 8 beats), built with
`musicascript.theory.fugue` (issue #15). Three harpsichord-like voices (`synth.pluck`) and an
organ-like bass (`synth.additive`), standalone runtime. Its opening (D A F … D) resembles the
opening of the Art of Fugue subject; that is coincidental, the subject is not a quotation, and
no claim is made about that work.

Source: `generate.py` (a Python generator, `build_ir()`): MusicaScript cannot yet express a
counterpoint *search* (countersubject, free voices), so this work calls the theory engine and
emits Music IR directly. `ir.json`, `validation.json`, `analysis.json` as for every demo.

## Plan

| section | time (s) | material |
|---|---|---|
| A exposition | 0–26.4 | entries alto, soprano, tenor, bass (subject / tonal answer alternating), invertible countersubject, free counterpoint; sequential episode on the subject's first half (3 repetitions, each a step lower) |
| B inversion | 26.4–52.8 | the subject in diatonic inversion around D4 (real answer), entries tenor, alto, soprano, bass; sequential episode |
| C return | 52.8–74.4 | the original subject entering bass, tenor, alto, soprano; final D-major chord (A4 F#4 D4 D3) |

Seeds and entry orders were chosen by trying a few and keeping one whose whole-piece validation
has no hard violation (the section joins are validated too).

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.bach.fugue#exposition-and-episodes` | each section is an exposition (`theory.fugue.exposition`, tonal answer where the head contains the dominant) followed by a sequential episode (`theory.fugue.sequence`) |
| `composer.bach.fugue#invertible-counterpoint` | the countersubject is searched to work above and below the subject |
| `composer.bach.fugue#subject-transformations` | section B develops the subject by inversion (`theory.fugue.diatonic_invert`) |

Stretto, mentioned in `#invertible-counterpoint`, is not supported by `theory.fugue` and is
not used. **Our own modelling choices**: the subject, the three-section plan, the order of
entries, the Picardy-third ending, the tempo (100 beats/min) and the timbres; all search
constraints of `theory.fugue` (see its module docstring).

## Checks

`validation.json`: `common_practice.chorale` over the whole piece — passed, hard 0, soft 19
(14 voice overlaps, 4 notes outside the conventional SATB range, 1 spacing). The profile says
the chorale rules are not validated against fugal textures; only their hard rules are a
requirement here. No voice rests during an entry or episode (`provenance.notes`).

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 77.40 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -1.66 dBFS |
| true peak (4x oversampled) | -1.65 dBFS |
| integrated loudness (BS.1770) | -16.3 LUFS |
| loudness range | 8.8 LU |
| onsets detected | 182 |
| spectral centroid | 3799 Hz |
| silence ratio | 0.029 |
| structure boundaries | 52.9, 57.6, 72.8 s |
<!-- measured:end -->

The structure analysis finds a boundary at 52.9 s, 0.1 s after the join of sections B and C.

## Limitations

- The development is limited to what `theory.fugue` provides: no stretto, augmentation or
  modulating middle entries; sections are concatenated expositions, so the form is
  sectional rather than continuous.
- Free voices move mainly in quarter notes (a property of the search).
- 12-EDO is a modelling convention, not a claim about tuning.
