# 13 — Two voices at dusk (wordless recitative and duet)

An original, wordless opera-like scene: an orchestral introduction in E minor, a recitative for
baritone over held chords, an arioso for soprano in G major, and a duet that closes with a
cadence. Standalone runtime only (own DSP: additive and subtractive synthesis, reverb).

**There is no singing synthesis.** MusicaScript has no vocal, formant or text-to-singing
synthesis (the standard library offers sine, additive, subtractive, FM, noise, granular, pluck
and sampler instruments; a test keeps this sentence true). The two "voices" are additive tones
with hand-set harmonic weights and a slow attack, chosen so that they are distinguishable from
the strings. They sing no text, have no vibrato, no consonants and no formants that stay fixed
when the pitch changes. Calling them soprano and baritone describes their range and role in
the scene, not their sound: this is a modelling choice, not a model of a voice.

Files: `scene.msc` (source), `ir.json`, `validation.json`, `analysis.json`.

## Form

| time (s) | section | material |
|---|---|---|
| 0–8 | introduction | strings and cello, i iv V7 i in E minor |
| 8–22 | recitative | baritone on repeated notes in speech-like rhythm, with pauses; held chords i VI iv V |
| 22–36 | arioso | soprano alone, G major, I V6 vi IV I6 ii V |
| 36–58 | duet | baritone and soprano together, I IV ii V I IV V7 I, last chord held 6 s |

## Profile claims applied

None. No profile in `src/musicascript/knowledge/data/profiles/` covers opera or vocal music,
and this README makes no historical claim about either.

**Our own modelling choices**: everything — the melody, the harmony, the speech-like rhythm of
the recitative, the harmonic weights of the two "voice" timbres, the conventional voice ranges
given in `meta` (soprano C4–C6 = 261.6–1046.5 Hz, baritone G2–G4 = 98–392 Hz), the
orchestration, the tempo (60 beats/min), `meta.style = "romantic"` (the scope tag of the
common-practice ruleset).

## Checks

`validation.json`:

- `common_practice.basic` (every track one voice, chords reduced to their top note): passed,
  hard 0, soft 0 — no parallel fifths or octaves between any two of soprano, baritone, string
  top line and cello, no voice crossing;
- `generic.ranges` with the ranges above: passed, hard 0, soft 0.

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 58.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -2.35 dBFS |
| true peak (4x oversampled) | -2.33 dBFS |
| integrated loudness (BS.1770) | -14.5 LUFS |
| loudness range | 3.7 LU |
| onsets detected | 386 |
| spectral centroid | 1038 Hz |
| silence ratio | 0.007 |
| structure boundaries | none |
<!-- measured:end -->

## Limitations

- No text, no singing voice, no vowel or consonant sounds (see above).
- The strings are one additive pad playing block chords; only their top note is checked by
  the voice-leading rules.
