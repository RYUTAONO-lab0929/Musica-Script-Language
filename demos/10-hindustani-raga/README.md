# 10 — Bhimpalasi in jhaptal (Hindustani rag, 5-limit svara tuning)

An original short piece in Rag Bhimpalasi and jhaptal, using the Hindustani profiles of
MusicaScript: an unmetred alap-like opening over a tanpura-like drone, then three cycles of
jhaptal with a melodic line, a pulse on every matra and a low stroke on the tali vibhags. It is
rendered by the standalone runtime only (own DSP: pluck and additive synthesis). The melody is
ours; it is not a bandish or any recorded performance. It is a demonstration of the profile
data and checkers, not a claim to represent how the rag is performed.

Files: `raga.msc` (source), `ir.json`, `validation.json`, `analysis.json`.

## Construction

- **Tuning**: `ratios([...], tonic: 196hz)` with the 5-limit just-intonation model of the twelve
  svara classes (ratios 1, 16/15, 9/8, 6/5, 5/4, 4/3, 45/32, 3/2, 8/5, 5/3, 9/5, 15/8); degree
  pitch `^k` is svara class k above Sa = 196 Hz.
- **Alap** (beats 0–36 at 96 beats/min, track `alap`): n. S g m g R S n. S m P m g m g R S,
  with Ma and Sa held longest.
- **Gat** (beats 36–68, track `gat`): three jhaptal cycles (10 matras, 2+3+2+3), one matra =
  one beat, sam at beats 36, 46, 56 and a closing Sa on the sam at beat 66. The third cycle is
  the pakad phrase n. S m g P m g m g R S.
- **Tal** (tracks `theka`, `bayan`): a high pluck on every matra; a low pluck added on the first
  matra of each tali vibhag (matras 1, 3, 8) and none on the khali vibhag (matra 6).
- **Drone** (track `tanpura`): P. S S S. repeated, one pluck per beat.

## Profile claims applied

| claim | how it is used |
|---|---|
| `culture.hindustani#svara-gamut`, `culture.hindustani#ji-svara-model` | twelve named svara classes, tuned by MusicaScript's own 5-limit model (a modelling choice of the profile itself, not a claim about performance) |
| `culture.hindustani#rag-beyond-scale` | the line follows the rag's ascent/descent constraints and pakad, not only its pitch set |
| `culture.hindustani.raga.bhimpalasi#aroh-avroh` | ascending steps land only on n S g m P, descending steps on S n D P m g R; Re and Dha appear only in descent (checked) |
| `culture.hindustani.raga.bhimpalasi#vadi-samvadi`, `culture.hindustani#vadi-samvadi` | Ma (vadi) and Sa (samvadi) carry the most duration in both alap and gat (checked: ranks 1 and 2) |
| `culture.hindustani.raga.bhimpalasi#pakad` | the third gat cycle is the pakad phrase (checked: one occurrence) |
| `culture.hindustani#tanpura-drone` | a drone on Pa and Sa in two octaves (Pa is in the rag) |
| `culture.hindustani#tal-cycle`, `culture.hindustani#common-tals` | jhaptal, 10 matras in vibhags 2+3+2+3, sam as the cycle's start; onsets located on the cycle by `tala_check_track` |
| `culture.hindustani#clap-not-stress` | tali and khali are marked by the presence or absence of the low stroke, not by louder and softer beats |

Not applied: `culture.hindustani.raga.bhimpalasi#mind-and-kan` and
`culture.hindustani#ornament-classes` (no ornaments or glides are rendered),
`culture.hindustani.raga.bhimpalasi#komal-ni-inflection` (not modelled),
`culture.hindustani#lay-and-theka` (the pulse is not a tabla theka).

**Our own modelling choices**: Sa = 196 Hz; the melody; the tempo (96 beats/min); the pulse
and low-stroke marking of the tal, which is not a tabla theka and makes no claim about tabla
playing; the timbres (an additive tone for the melody, plucks for drone and pulse — not models
of any Indian instrument or of a voice); the reverb.

## Checks

`validation.json`:

- rag Bhimpalasi (`raga_grammar_from_track`) on `alap` and `gat`: conforms (no foreign svara,
  no ascent/descent issue), no off-grid notes; vadi Ma rank 1, samvadi Sa rank 2 in both;
  pakad occurrences: 1 in `gat`;
- tal jhaptal (`tala_check_track`, sam at beat 36) on `gat`, `theka` and `bayan`: no problems
  (no onset before sam, every note has a source beat); `gat` is only located on the cycle.
  Expectations declared in `demo.toml` and evaluated by `demos/build.py`: `theka` has all its
  onsets on a matra (`all_on_matra`), four of them on sam; `bayan` has all its onsets on a
  matra and none in the khali vibhag (`all_on_matra`, `no_onsets_in = ["0"]`);
- `generic.ranges` (default audible band): passed, hard 0, soft 0.

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 47.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -7.91 dBFS |
| true peak (4x oversampled) | -7.90 dBFS |
| integrated loudness (BS.1770) | -18.1 LUFS |
| loudness range | 1.6 LU |
| onsets detected | 80 |
| spectral centroid | 3583 Hz |
| silence ratio | 0.064 |
| structure boundaries | 46.4 s |
<!-- measured:end -->

## Limitations

- `culture.hindustani#intonation-varies`: real intonation varies with rag, performer and
  context; one fixed 5-limit tuning is a simplification.
- No mind, kan, andolan or gamak: every note is a fixed pitch.
- The grammar check is the small model of `theory.hindustani` (per pitch class, no vakra or
  phrase-level rules); passing it does not make the line idiomatic.
