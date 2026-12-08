# 08 — Diary page (piece after Sakamoto's documented late-period principles)

An original piece for a synthesised piano, a synthesizer drone and synthesised environmental
noise, rendered by the standalone runtime only (own DSP: additive, subtractive, granular and
noise synthesis). It applies principles documented in the profile `composer.sakamoto`; it does
not imitate any recording, and the melody, loops and detunings are our own.

Files: `diary.msc` (source), `ir.json`, `validation.json`, `analysis.json`.

## Form

| time (s) | material |
|---|---|
| 0–30 | a synthesizer drone (D2, with A2 and E3 slightly detuned) whose filter opens and closes; rain-like noise grains; from 6 s three piano loops with periods 4.7 s, 6.3 s and 8.9 s |
| 30–47 | the drone fades out (gain curve to −24 dB by 44 s); the piano plays one sparse melodic line |
| 47–64 | a last low piano note (D3) decays while a brown-noise layer rises past it and fades; then room only |

Every piano note has its own fixed detuning between −19 and +21 cents (e.g. A3 −17 c, G4
+21 c); a note keeps the same detuning wherever it returns.

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.sakamoto#twelve-piano-and-synth` | opening synthesizer drone, piano notes decaying into it, the synthesizer receding as the piano becomes melodic |
| `composer.sakamoto#not-in-sync` | three piano loops of unrelated periods that never line up the same way twice within the piece |
| `composer.sakamoto#piano-tuned-by-nature` | a "piano" whose notes are each out of tune by a fixed amount. The amounts are our choice; nothing here models the instrument the claim describes |
| `composer.sakamoto#fewer-notes-more-space` | few notes, long decays (6.5 s) and long gaps between attacks |
| `composer.sakamoto#decay-into-noise` | the last piano tone is left to sink into a rising noise layer |
| `composer.sakamoto#sound-noise-music` | noise layers (rain-like grains, brown noise) used as material beside the pitched sounds |

Not applied: `composer.sakamoto#field-recordings-and-objects` — this piece uses no recordings;
the "environmental" sounds are synthesised noise, which is our own substitute, not a field
recording.

**Our own modelling choices**: all pitches, loop periods, detunings and times; the additive
"piano" (inharmonic partials with an exponential decay, not a piano model); the drone
voicing; the noise colours and their curves; the reverb.

## Checks

`validation.json`: `generic.ranges` (tuning-neutral; the detuned notes are fine for it) —
passed, hard 0, soft 0. No common-practice ruleset applies: the detuned notes lie off the
12-EDO grid that those rulesets analyse, and the piece is not written as tonal voice leading.

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 64.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -6.19 dBFS |
| true peak (4x oversampled) | -6.19 dBFS |
| integrated loudness (BS.1770) | -21.1 LUFS |
| loudness range | 7.8 LU |
| onsets detected | 472 |
| spectral centroid | 1749 Hz |
| silence ratio | 0.037 |
| structure boundaries | none |
<!-- measured:end -->

## Limitations

- The additive "piano" has no hammer noise, no sympathetic resonance and no pedal model.
- The noise layers are generic coloured noise and noise grains; they do not imitate any
  particular place or object.
