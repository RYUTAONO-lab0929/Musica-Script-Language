# 05 — Row in four voices (twelve-tone chamber piece)

A chamber piece for four synthesised players (FM "violin", odd-partial additive "clarinet",
filtered-saw "cello", plucked "piano"), standalone runtime. Row
P0 = C G C# A# E D# A B F D G# F# (pitch classes 0 7 1 10 4 3 9 11 5 2 8 6), written for this
demo. `tests/test_demos.py` checks that it is none of the 48 forms of nine well-known rows
(Webern Op.21/24/27/28, Schoenberg Op.25/31/33a, Berg Violin Concerto and Lyric Suite); an
earlier draft of this demo had, by accident, a transposition of the Op.24 row and was replaced.

Files: `serial.msc` (source), `ir.json`, `validation.json`, `analysis.json`.

## Construction

One 11-beat line `p0` (the row in mixed registers and durations) is the only material; every
statement is `p0` transformed with `transpose`, `invert`, `retrograde` and `augment`, so rhythm
travels with the row. 15 statements (labels checked with `theory.serial.identify_row_form`):

| part | statements (start beat) |
|---|---|
| violin | P0 (0), R5 (14), I7 (30), RI0 (46) |
| clarinet | I3 (6), P8 (22), R3 (40) |
| cello | I5 (3), R0 (18), P5 (34), RI10 ×1.5 slower (50) |
| piano | RI5 ×2 faster (10), P2 (27), R11 (43), I0 (55) |

## Profile claims applied

| claim | how it is used |
|---|---|
| `composer.stockhausen.serial#series-in-pitch` | pitch is organised by one row and its P/I/R/RI forms (the 48-form model the profile names as a simplification) |
| `composer.stockhausen.serial#set-classes-not-functions` | no functional harmony is intended; verticals arise from the overlapping row statements |

The piece is not modelled on any work by Stockhausen; the profile is used for its serial
tool bindings. **Our own modelling choices**: the row, `p0`'s registers and rhythm, the
instrumentation, the statement plan, tempo (72 beats/min) and the per-statement velocities.

## Checks

`validation.json`: `serial.twelve_tone` with `meta.row` — passed, 0 violations (every part is a
succession of complete row forms).

## Measured (48 kHz render, `python demos/build.py --render`)

<!-- measured:begin (written by demos/build.py --render) -->
| measurement | value |
|---|---|
| duration | 58.00 s |
| channels / sample rate | 2 / 48000 Hz |
| sample peak | -2.63 dBFS |
| true peak (4x oversampled) | -2.62 dBFS |
| integrated loudness (BS.1770) | -14.6 LUFS |
| loudness range | 10.1 LU |
| onsets detected | 157 |
| spectral centroid | 1831 Hz |
| silence ratio | 0.034 |
| structure boundaries | 2.5, 28.3 s |
<!-- measured:end -->

## Limitations

- Only the pitch dimension is serial; durations, dynamics and registers are freely chosen
  (no serial organisation of other parameters).
- Per-note dynamics are not rendered by the standalone runtime, so only `vel` per statement
  shapes loudness.
- One row stream per part; rows distributed across parts are not checked by the ruleset.
