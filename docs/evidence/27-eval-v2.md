# Evidence: audio evaluation engine v2 and revise-loop limits (Issue #27)

Date: 2026-12-09. Platform: macOS / Apple Silicon, Python 3.12 via uv, numpy 2.2.3 /
scipy 1.15.2 only. No new dependency, no model or dataset downloaded. All numbers below were
measured by running the code in this branch; they are not copied from any document.

## Documents relied on (read from the published PDFs)

| Document | What is used |
|---|---|
| Recommendation ITU-R BS.1770-5 (11/2023), Annex 1 | K-weighting stage 1 (Table 1) and stage 2 (Table 2) coefficients for 48 kHz; channel weights (Table 3: L/R/C 1.0, Ls/Rs 1.41, LFE excluded); `-0.691` constant; 400 ms gating blocks, 75 % overlap; absolute gate -70 LKFS; relative gate -10 dB; "a 0 dB FS, 1 kHz (997 Hz to be exact) sine wave applied to the left, centre, or right channel input" reads -3.01 LKFS. |
| EBU Tech 3341 V4 (Nov 2023), §2.1-2.2 and §2.9 Table 1 | Momentary = 0.4 s sliding window, Short-term = 3 s sliding window; minimum-requirements test signals 1-6, 9, 12 (levels are per-channel *peak* levels, stereo signals in phase on both channels). |
| EBU Tech 3342 V4 (Nov 2023), §2-§4 incl. Table 1 and the reference MATLAB function | LRA from 3 s short-term loudness at >= 10 Hz, absolute gate -70 LUFS, relative gate -20 LU, 10th-95th percentile range; test signals 1-4. |
| J. Foote, "Automatic audio segmentation using a measure of audio novelty", Proc. IEEE ICME 2000 | checkerboard-kernel novelty on a self-similarity matrix. |

Note on the issue text: a 1 kHz sine at -23 dBFS on **one** channel does **not** read
-23 LUFS. BS.1770-5 gives -3.01 LKFS for a 0 dBFS sine in one channel, so a -23 dBFS sine
in one channel reads -26.01 LUFS. The Tech 3341 case 1 signal (-23.0 LUFS) is a **stereo**
sine at -23 dBFS per channel. Both are tested.

Not used: Tech 3341 cases 7/8 and Tech 3342 cases 5/6 (authentic programme files, not
available offline), and the ITU-R BS.2217 test set. No reference library (pyloudnorm,
libebur128, ...) was installed, so the acceptance criterion "within 0.5 LU of a reference
implementation" is checked against the analytic / documented expectations above, which are
much tighter (±0.1 LU in Tech 3341).

## K-weighting at other sample rates

BS.1770-5 publishes 48 kHz coefficients only ("Implementations at other sampling rates will
require different coefficient values"). The biquads are re-derived with the bilinear
transform from the analog-prototype parameters used by libebur128 (shelf f0 1681.97 Hz,
+4.00 dB, Q 0.7072; high-pass f0 38.135 Hz, Q 0.5003). At 48 kHz they reproduce Tables 1/2:
largest coefficient difference 8.9e-16. Magnitude response vs. the 48 kHz filter, 20 Hz to
min(0.45 fs, 20 kHz), 400 log-spaced points:

| fs (Hz) | max deviation <= 10 kHz | max deviation, whole range | top frequency checked |
|---|---|---|---|
| 8 000 | 0.501 dB (at 2.37 kHz) | 0.501 dB | 3 600 Hz |
| 11 025 | 0.292 dB (at 2.52 kHz) | 0.292 dB | 4 961 Hz |
| 16 000 | 0.152 dB (at 2.60 kHz) | 0.152 dB | 7 200 Hz |
| 22 050 | 0.082 dB | 0.082 dB | 9 922 Hz |
| 32 000 | 0.032 dB | 0.032 dB | 14 400 Hz |
| 44 100 | 0.005 dB | 0.005 dB | 19 845 Hz |
| 88 200 | 0.026 dB | 0.026 dB | 20 000 Hz |
| 96 000 | 0.028 dB | 0.028 dB | 20 000 Hz |

(The deviation comes from bilinear frequency warping; it is not zero. Rates down to 8 kHz
are accepted, but below 22.05 kHz the error exceeds 0.1 dB, so loudness there is less
accurate.)

## Loudness test signals (measured)

1 kHz sines synthesised in the test (`tests/test_eval_v2.py`), 48 kHz unless stated.

| Signal | Expected (document) | Measured |
|---|---|---|
| BS.1770-5: mono, 997 Hz, 0 dBFS | -3.01 LKFS | I = -3.010 |
| 3341 #1 stereo -23 dBFS, 20 s @ 44.1 kHz | M, S, I = -23.0 ±0.1 | M -22.99, S -22.99, I -22.99 |
| 3341 #1 @ 48 kHz | M, S, I = -23.0 ±0.1 | M -22.99, S -22.99, I -22.99 |
| 3341 #1 @ 96 kHz | M, S, I = -23.0 ±0.1 | M -23.01, S -23.01, I -23.01 |
| 3341 #2 stereo -33 dBFS (44.1 / 48 / 96 kHz) | M, S, I = -33.0 ±0.1 | -32.99 / -32.99 / -33.01 |
| 3341 #3 (-36/-23/-36 dBFS, 10/60/10 s) | I = -23.0 ±0.1 | -23.01 |
| 3341 #4 (-72/-36/-23/-36/-72 dBFS) | I = -23.0 ±0.1 | -23.01 |
| 3341 #5 (-26/-20/-26 dBFS, 20/20.1/20 s) | I = -23.0 ±0.1 | -22.98 |
| 3341 #6 5.0: L,R -28 / C -24 / Ls,Rs -30 dBFS | I = -23.0 ±0.1 | -23.02 |
| 3341 #9 (1.34 s -20 / 1.66 s -30) x5 | S = -23.0 ±0.1 | max S -22.99 |
| 3341 #12 (0.18 s -20 / 0.22 s -30) x25 | M = -23.0 ±0.1 | max M -22.96 |
| 3342 #1 (-20 then -30 dBFS, 20 s each) | LRA 10 ±1 | 10.00 |
| 3342 #2 (-20 / -15) | LRA 5 ±1 | 5.00 |
| 3342 #3 (-40 / -20) | LRA 20 ±1 | 20.00 |
| 3342 #4 (-50/-35/-20/-35/-50) | LRA 15 ±1 | 15.00 |

Cases 9 and 12 are checked as the *maximum* S / M value only, not "constant after 3 s / 1 s".

## Rendered examples (`musica analyze --v2`, 48 kHz)

| Example | duration | integrated | max M | max S | LRA | true peak | boundaries |
|---|---|---|---|---|---|---|---|
| `examples/hello.msc` | 12.0 s | -15.0 LUFS | -11.61 | -13.30 | 3.31 LU | -3.14 dBTP | 7.97 s |
| `examples/form_and_chance.msc` | 29.1 s | -19.46 LUFS | -14.70 | -17.52 | 7.02 LU | -6.03 dBTP | none |
| `examples/raga_yaman.msc` | 45.0 s | -20.81 LUFS | -19.12 | -20.03 | 1.32 LU | -9.76 dBTP | none |

`--png` wrote a 256 x 96 8-bit greyscale PNG of 14 KB for `hello.msc` (stdlib zlib writer);
a 60 s noise excerpt gave 11.6 KB. `form_and_chance.msc` has sections A / B / coda but no
boundary was detected: the features describe spectral envelope (timbre/register), and the
sections there differ mainly in pitch content with the same instruments.

## Runtime and memory (10 min stereo white noise, 48 kHz; input array 461 MB)

| Call | time | peak extra allocation (tracemalloc) |
|---|---|---|
| `loudness` | 0.50 s | 92 MB |
| `structure` (<= 512 frames) | 0.24 s | 235 MB |
| `true_peak` before / after block-wise oversampling | 3.31 s / 2.74 s | 3 686 MB / 34 MB |
| `evaluate` (= v1 `analyze` + the above) | 5.1 s (analyze part) | 3 690 MB, dominated by v1 `onsets` (2 537 MB) and full-length FFT/STFT in `analyze` |

## Revise-loop stop criteria

`agent/stopping.py`: `StopPolicy` (max iterations, `min_improvement`, `patience`, target
deficit, optional wall-time and estimated-cost caps) and a deterministic `StopTracker`
fed with the **objective-check deficit** (`analysis.evaluate.objective_deficit`: 0 iff the
same checks as `agent.loop.audio_checks` pass, larger = bigger violation; labelled "NOT a
quality score"). Time and cost are passed in, so decisions are a pure function of the
observations.

* `agent.loop.compose`: stops on `target_reached`, `no_improvement` (default patience 2,
  min improvement 0.05), `max_iterations`, `max_wall_time`, `max_est_cost` (when prices
  are given) or `provider_error`; exports the version with the lowest deficit and records
  each decision, estimated tokens and cost in `report.json`.
* `agent.team` (`Budget.min_improvement`, `Budget.patience`; CLI `--min-improvement`,
  `--patience`): critic -> arranger rounds end with `no_improvement` when revisions stop
  lowering a non-zero deficit. Passing checks never skip the critic (the deficit says
  nothing about musical quality). If no version is clean, the rendered version with the
  lowest deficit (earliest on ties) is exported, not the last one. Equal or non-finite
  deficits always count as no improvement. Existing caps (calls, wall time, tokens, cost) unchanged.

Tests (`tests/test_revise_stopping.py`) use only scripted, non-AI providers. Measured
example: replies with `vel 0.003, 0.001, 0.001` gave deficits 1.25, 4.04, 4.04, stop
`no_improvement` after 3 calls, and `piece.msc` is the first (lowest-deficit) version.

## Checks

`uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src`,
`uv run pytest -q -m "not local_only"` — results in the PR description.

## Limitations

* No comparison against an independent loudness implementation (none installed, by
  constraint); conformance is against the documents' own test signals, synthesised here.
  Authentic-programme test files were not run.
* K-weighting at rates other than 48 kHz is a re-derivation (deviation table above), as
  BS.1770-5 leaves it to the implementer. Block length is `4 * round(0.1 fs)` samples (equal
  to `round(0.4 fs)` for fs divisible by 10, within 2 samples otherwise).
* Channel weights: 1-3 channels = L/R/C (1.0), 5 = L,R,C,Ls,Rs, 6 = 5.1 with LFE at index 3
  excluded; any other count uses 1.0 per channel and says so (`channel_layout`). Callers can
  pass weights. Mono is measured as one channel (no dual-mono +3 dB).
* True peak is still the v1 4x-oversampled approximation (BS.1770 Annex 2 style), not a
  conformance-tested true-peak meter.
* The v1 `analyze` measurements inside `evaluate` are not memory-bounded for long files
  (about 3.7 GB extra for 10 min stereo at 48 kHz, see above), so `evaluate` (and
  `musica analyze --v2`, checked with `sf.info` before reading) refuses input longer than
  600 s. `loudness` / `structure` alone accept up to 3 h (a runtime cap; the caller still
  holds the whole array). Bounding `analyze` itself is left as a follow-up.
* Signed integer arrays are scaled to full scale 1.0 (int16 / 32768, ...); unsigned
  integer arrays are rejected.
* Structure: timbre-like cepstral features only (no pitch-class/chroma, to avoid assuming
  12-EDO); pitch-only section changes may go undetected, as in `form_and_chance.msc`.
* Timbral similarity: only a hook. No embedder ships, it is off by default, and its results
  are labelled and asserted as not a quality score and never used by the stop criteria.
