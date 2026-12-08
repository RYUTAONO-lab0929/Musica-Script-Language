# 07 — Shallows (chamber piece after Takemitsu's documented principles)

An original, unmetred chamber piece for five synthesised parts (flute-like, clarinet-like,
harp-like, string-like, and a faint noise colour), rendered by the standalone runtime only
(own DSP: subtractive, additive, pluck and noise synthesis; no samples, no plugins). It applies
principles documented in the profile `composer.takemitsu`; it does not imitate or quote any of
his works. No motive, chord or row is taken from a work.

Files: `chamber.msc` (source), `ir.json`, `validation.json`, `analysis.json`.

## Four panels

| panel | time (s) | pitch collection (pitch classes, C = 0) | material |
|---|---|---|---|
| A | 0–13 | OCT(0,1) = {0 1 3 4 6 7 9 10} | an ordered (016) cell of our own, C5–F#4–G4 (flute); a five-note harp sonority; a string (016) sonority |
| B | 13–31 | WT(0) = {0 2 4 6 8 10} | a whole-tone clarinet line; string (046) C–E–F#, then (026) D–E–G#; harp (046) G#–F#–D |
| C | 31–46 | OCT(1,2) = {1 2 4 5 7 8 10 11} | the cell transposed (T7) and reordered D–C#–G (flute); (016) E–F–B (clarinet) |
| D | 46–60 | OCT(1,2) | a last string sonority C#3–G#3–F4–B4–E5, which contains the major triad C#–F–G#; one held flute note |

Each panel ends in a written-out silence of 4–6 s with no new pitched attack: only the release
of the last sounds and the reverberation are heard. The one exception to "no attack at all" is
the faint noise colour that enters at 30.8 s, 0.2 s before the end of panel B's silence, as an
upbeat to the flute and harp entries of panel C.

Set-class labels: (026) and (046) are the two inversionally related forms named in
`composer.takemitsu#shared-trichords`; a trichord is labelled by the form it is a
transposition of (C–E–F# and G#–F#–D are transpositions of (046), D–E–G# of (026)).

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.takemitsu#octatonic-and-whole-tone` | every attack of a panel belongs to that panel's octatonic or whole-tone collection (checked by `tests/test_demos.py`) |
| `composer.takemitsu#shared-trichords` | the (026) trichord D–E–G# lies in WT(0) and in OCT(1,2); it closes panel B and leads into panel C |
| `composer.takemitsu#sea-motive` | only the principle: one (016) cell restated transposed and reordered. The published SEA pitches (E-flat, E, A) are not used as a cell (a test checks that no three consecutive notes of any line form that set and that no set of notes sounding together contains it) |
| `composer.takemitsu#unmetred-fluid-time` | no metre: every entry is placed in seconds, phrases have irregular lengths |
| `composer.takemitsu#ma` | the written-out silences at the end of each panel |
| `composer.takemitsu#sawari` | a faint pink-noise colour at the flute and harp entries, as an inspiration for mixing noise into tone; it is not a model of the biwa or of any instrument |
| `composer.takemitsu#late-tonal-turn` | the last sonority contains a major triad inside the octatonic collection |

**Our own modelling choices**: the cell, all pitches, durations and entry times, the panel
order, the instrument timbres (simple synthesis, not models of real instruments), the
instrument ranges given in `meta` for the range check, the reverb.

## Checks

`validation.json`: `generic.ranges` (tuning- and style-neutral; each part checked against the
range given for it in `meta`) — passed, hard 0, soft 0. No common-practice ruleset applies to
this post-tonal piece (`meta.style = "post_tonal"`); the collection membership of every attack
is checked by the test suite instead.

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 60.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -5.65 dBFS |
| true peak (4x oversampled) | -5.65 dBFS |
| integrated loudness (BS.1770) | -17.9 LUFS |
| loudness range | 13.5 LU |
| onsets detected | 7 |
| spectral centroid | 2858 Hz |
| silence ratio | 0.126 |
| structure boundaries | 13.0, 30.8, 46.4 s |
<!-- measured:end -->

## Limitations

- The synthesised parts are generic subtractive/additive/pluck tones; there is no breath,
  bowing or extended technique.
- Apart from the harp, every attack is slow (0.25–2 s) and quiet, so the onset detector can be expected to
  find few onsets; that is a property of the material, not a fault of the render.
- "Panel" and the collection labels are our analytical description of this piece, not terms
  taken from the profile.
