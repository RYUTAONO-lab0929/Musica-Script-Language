# Sample analysis and descriptor search (MS-041)

`musicascript.assets.analysis` measures registered audio samples; `musicascript.assets.search`
ranks them for a descriptive query (e.g. *dark sustained granular texture*) and explains every
ranking with the measured values. Plain numpy/scipy DSP, no learned model (ADR-0006).

```bash
musica assets scan                      # register samples in allow-listed roots (#20)
musica assets analyze [--id ID] [--force] [--limit N]
musica assets search "metallic but soft resonance" [--limit 10] [--json]
musica assets vocabulary                # the words search understands, with their rules
musica assets show <id>                 # includes the stored analysis
```

## Storage, privacy and bounds

- Results go to the local registry only (`~/.musicascript/registry.sqlite`, table
  `sample_analysis`: id, analysis version, file size + mtime, features JSON, error). Nothing
  is written to the repository or into the sample roots. Features contain no paths.
- Files are opened exactly like the sample loader opens them: allow-listed root, no symlinks,
  regular files only, read-only.
- Bounds on disk and in memory: files larger than 512 MiB are not read; sample rates outside
  8 kHz..384 kHz and more than 256 channels are rejected (recorded as an error). Files are
  decoded block-wise (≤ 1 Mi samples per block, all channels) straight into a mono buffer;
  at most the first 60 s **and** at most 8,000,000 frames are kept (`truncated: true`;
  `duration_s` still reports the full length). Peak and RMS are accumulated over all
  channels per block. Worst case (8 ch, 384 kHz): 64 MB mono + 32 MB channel-0 buffer +
  one 8 MB block, instead of decoding the whole file.
- Material above 48 kHz is resampled to ≈ 48 kHz with a polyphase filter whose ratio is
  approximated by a fraction with denominator ≤ 256 (FIR ≤ ~5k taps even for prime rates);
  the exact resulting rate is reported as `analysis_sr`.
- Non-finite samples (NaN/Inf) make the file an error; nothing is silently replaced.
- A file that fails for any reason is stored with an `error` and no features; the batch
  continues. Each file's result is committed on its own (an interrupted run keeps what it
  finished; Ctrl-C still stops the run). Unchanged files (same analysis version, size and
  mtime) are skipped unless `--force`. Results for assets removed by a rescan are dropped
  on the next `analyze`. `--id` with an id that is not a registered audio asset is an error.

## Descriptors (exact definitions)

Signal: channels averaged to mono (peak/RMS use all channels of the raw signal). If the
average cancels out (mono energy ≤ 1e-6 × mean channel energy, e.g. a phase-inverted
stereo pair) channel 0 is analysed instead (`mono_source: "channel0"`, else `"mix"`). The
mono signal's mean is removed first (`dc_offset`); if nothing above 1e-7 remains the sample
is `silent` (a constant/DC-only file is silent, not "pitched"). Envelope frames: plain
RMS (rectangular), 2048 samples, hop 512; spectral frames: Hann, 8192 samples, hop 2048. *Active* frames
are within 40 dB of the loudest frame; *sounding* frames within 60 dB.

| Descriptor | Definition |
|---|---|
| `duration_s`, `sample_rate`, `channels` | from the file header |
| `analyzed_s`, `analysis_sr`, `truncated`, `mono_source`, `dc_offset` | span and rate actually analysed, see above |
| `peak_dbfs`, `rms_dbfs`, `crest_db` | sample peak and RMS over all channels; crest = peak − RMS |
| `dynamic_range_db` | 95th − 10th percentile of frame RMS level over sounding frames |
| `attack_s` | 10 % → 90 % rise time of a 20 ms RMS envelope (hop 5 ms), relative to its 99th percentile |
| `decay_s` | time from the loudest frame until the frame level is 20 dB lower; `null` if that never happens in the analysed span |
| `sustain_ratio` | fraction of the sounding span (first..last sounding frame) within 12 dB of the loudest frame |
| `onset_count`, `onset_rate_hz` | 1024/256 frames whose energy rises ≥ 9 dB above the minimum of the previous 50 ms, within 50 dB of the loudest frame; first frame of each rise only; ≥ 50 ms apart; the file is preceded by silence |
| `tempo_bpm`, `tempo_confidence`, `rhythmic` | autocorrelation of the onset-strength curve (rectified frame-to-frame dB rise, Gaussian-smoothed with σ = max(10 ms, 1 frame), mean removed) over 50–220 BPM lags (lag ≥ 1 frame). Among local AC maxima ≥ 0.85 × the best, the shortest lag is taken; parabolic refinement. confidence = AC(lag) / AC(0). `tempo_bpm` only when ≥ 4 onsets **and** confidence ≥ 0.3 (`rhythmic`), otherwise `null` |
| `spectral_centroid_hz`, `spectral_bandwidth_hz`, `spectral_rolloff_hz` | on the mean power spectrum of active spectral frames: centroid, standard deviation around it, 85 % rolloff |
| `spectral_flatness` | mean over active frames of geometric/arithmetic mean of power, restricted to the frame's occupied band (5 %..95 % cumulative power, ≥ 8 bins, ≥ 20 Hz). Band-limited noise ≈ 0.5–0.6, partials ≈ 0 |
| `harmonicity`, `hnr_db` | YIN (de Cheveigné & Kawahara, JASA 2002) on ≤ 200 active frames, 40–2000 Hz, window 2048: d′ = minimum of the cumulative-mean-normalised difference (frames with ~zero energy or an all-zero difference function: d′ = 1, unvoiced). harmonicity = 1 − median d′ (periodicity; 1 = periodic, ≈ 0 = noise). hnr_db = 10·log10(h / (1 − h)), clipped to [−20, 40] |
| `pitch`, `f0_hz`, `f0_midi`, `pitch_confidence` | voiced frame: d′ < 0.25. confidence = voiced fraction × (1 − median d′ of voiced frames). If confidence < 0.5 → `pitch: "unpitched"`, `f0_hz: null`. Else f0 = median voiced f0. `f0_midi` uses A4 = 440 Hz only as a numeric scale (no tuning system implied) |
| `inharmonicity`, `spectral_peaks` | peaks of the mean active spectral-frame spectrum (8192-point; ≥ 40 Hz, within 30 dB of the strongest, ≥ 3 bins apart, ≤ 12). Reference = lowest peak, or the YIN f0 when the lowest peak is within 3 % of a multiple of it. inharmonicity = 2 × power-weighted mean of \|f/f0 − round(f/f0)\| over the other peaks (0 harmonic, ≈ 0.5 random). Single pitched partial → 0; otherwise < 2 peaks → `null` |

Why both harmonicity and inharmonicity: a bell-like tone is *periodic enough* for YIN to find
a pitch (our synthetic bell: harmonicity 0.90), yet its partials are off the harmonic series
(inharmonicity 0.54 vs 0.001 for a harmonic tone). "Metallic" is defined on the latter.

## Search vocabulary

A query is lower-cased and split into words; `rain like` → `rain-like`, `non periodic` →
`non-periodic`, `X-like` falls back to `X`. `not` / `no` / `without` / `non` negate the next
term (score → 1 − score). Stop words (a, and, but, with, sound, sample, …) are ignored; other
unknown words are returned in `unknown_terms` and lower `coverage` — never guessed.

Each rule is a range with a linear soft margin: membership 1 inside, falling to 0 at `soft`
outside (in octaves for frequency rules). A missing value (e.g. `decay_s: null`) uses the
rule's `missing` membership (0 unless stated). Term score = weighted mean of its rules
(weight 1 unless stated). Sample score = mean over the query's terms. A rule counts as
*matched* in the explanation when membership ≥ 0.5 and the value was actually measured (a `missing` membership affects the score but is never shown as matching evidence). For a negated term the explanation shows the inverted condition, e.g. `+spectral_centroid_hz=13051 (not (<= 800 Hz))`, and the membership of the negation.

| Term (aliases) | Rules |
|---|---|
| dark (dull, murky, muffled) | centroid ≤ 800 Hz (±1 oct); rolloff ≤ 2000 Hz (±1 oct, w 0.5) |
| bright (brilliant, crisp, airy) | centroid ≥ 3000 Hz (±1 oct); rolloff ≥ 6000 Hz (±1 oct, w 0.5) |
| warm | centroid 250..1200 Hz (±0.5 oct) |
| deep (bass) | centroid ≤ 300 Hz (±1 oct) |
| high | centroid ≥ 4000 Hz (±1 oct) |
| sustained (sustain, sustaining, held, pad, drone, steady) | sustain_ratio ≥ 0.7 (±0.3); onset_rate ≤ 1/s (±1, w 0.5) |
| percussive (punchy, hit, struck, plucked) | attack ≤ 0.01 s (±0.03); sustain_ratio ≤ 0.35 (±0.25); decay ≤ 1.5 s (±1, w 0.5) |
| granular (grainy, grain, grains) | flatness ≥ 0.3 (±0.2); harmonicity ≤ 0.5 (±0.25) |
| noisy (noise, hiss, hissy, breathy) | flatness ≥ 0.4 (±0.2); harmonicity ≤ 0.4 (±0.25) |
| tonal (pitched, melodic) | harmonicity ≥ 0.8 (±0.2); pitch_confidence ≥ 0.5 (±0.3); flatness ≤ 0.1 (±0.2, w 0.5) |
| harmonic | inharmonicity ≤ 0.15 (±0.15); flatness ≤ 0.1 (±0.2, w 0.5) |
| metallic (metal, bell, bell-like, clangy, inharmonic) | inharmonicity ≥ 0.35 (±0.2); flatness ≤ 0.1 (±0.15) |
| soft (gentle, delicate, fragile, smooth) | attack ≥ 0.03 s (±0.03); peak ≤ −12 dBFS (±6, w 0.5) |
| resonant (resonance, ringing, ring) | flatness ≤ 0.1 (±0.15); decay ≥ 0.5 s (±0.4; no measurable decay → 1) |
| loud / quiet | rms ≥ −18 dBFS / rms ≤ −30 dBFS (±6) |
| rain-like (rain, rainy, crackle, crackling, dripping) | onset_rate ≥ 5/s (±3); tempo_confidence ≤ 0.3 (±0.2); flatness ≥ 0.3 (±0.2) |
| non-periodic (aperiodic, irregular, nonperiodic, chaotic) | tempo_confidence ≤ 0.3 (±0.2); harmonicity ≤ 0.5 (±0.25) |
| rhythmic (beat, pulse, pulsing, loop, groove) | tempo_confidence ≥ 0.5 (±0.25); onset_rate ≥ 1/s (±0.75) |
| clicky (click, clicks, transient, transients, ticking) | attack ≤ 0.005 s (±0.02); sustain_ratio ≤ 0.3 (±0.2); flatness ≥ 0.3 (hard) |
| texture (textural, atmosphere, ambience) | pitch_confidence ≤ 0.5 (±0.3); sustain_ratio ≥ 0.5 (±0.3) |
| short / long | duration ≤ 1 s (±1) / duration ≥ 4 s (±2) |
| dynamic | dynamic_range ≥ 20 dB (±10) |

The source of truth is `VOCABULARY` in `src/musicascript/assets/search.py`
(`musica assets vocabulary` prints it). The thresholds were set from the synthetic test
signals below and from the definitions above; they are not calibrated against a labelled
corpus of real samples.

## Measured on the synthetic test set (44.1 kHz, `tests/test_sample_analysis.py`)

| sample | f0 Hz | harmonicity | inharm. | centroid Hz | flatness | attack s | decay s | sustain | onsets/s | BPM (conf.) |
|---|---|---|---|---|---|---|---|---|---|---|
| sine 440 Hz | 440.02 | 1.0 | 0.0 | 440.0 | 0.005 | 0.0 | – | 1.0 | 0.5 | – (0.0) |
| harmonic 220 Hz (11 partials) | 220.0 | 0.999 | 0.001 | 426.4 | 0.0 | 0.0 | – | 1.0 | 0.5 | – (0.0) |
| noise LP 600 Hz | unpitched | 0.237 | 0.549 | 319.6 | 0.534 | 0.17 | – | 1.0 | 0.33 | – (0.02) |
| noise HP 4 kHz | unpitched | 0.081 | 0.523 | 13051 | 0.560 | 0.0 | – | 1.0 | 0.33 | – (0.005) |
| bell partials, τ 0.6 s | 496.9 | 0.897 | 0.536 | 1247 | 0.0004 | 0.0 | 1.23 | 0.29 | 0.4 | – (0.0) |
| same, 80 ms attack, −18 dBFS, τ 1.2 s | 480.4 | 0.829 | 0.535 | 1297 | 0.0 | 0.060 | 2.39 | 0.61 | 0.4 | – (0.0) |
| click train 120 BPM | unpitched | 0.384 | 0.428 | 12366 | 0.654 | 0.0 | 0.046 | 0.10 | 2.0 | 120.27 (0.82) |
| Poisson "rain" drops, 25/s | unpitched | 0.244 | 0.258 | 4761 | 0.519 | 0.85 | 0.07 | 0.53 | 10.25 | – (0.129) |

Also tested: harmonic tones at 41 / 55 / 82.4 Hz read as f0 ±1 %, flatness < 0.05,
inharmonicity < 0.05; click trains at 60, 90, 120, 150, 174, 200 and 217 BPM within ±2 BPM
(a 56–220 BPM sweep in 2 BPM steps had no errors); a 120 BPM click train at 8 kHz; a 1 kHz
sine at a prime rate of 200,003 Hz (analysed at ≈ 48 kHz).

Search on that set (top 3 with scores):

- *dark sustained granular texture* → LP noise 1.000, HP noise 0.750, harmonic 0.625
- *metallic but soft resonance* → soft bell 1.000, bell 0.667, LP noise 0.638
- *percussive metallic* → bell 1.000, clicks 0.750, soft bell 0.511
- *non-periodic rain-like texture* → rain 1.000, HP noise 0.889, LP noise 0.889
- *rhythmic clicks* → clicks 1.000, rain 0.416, bell 0.384

## Limitations

- Descriptor rules are hand-set; ranking quality on real libraries is unmeasured. Terms that
  name sources or instruments (*acoustic*, *piano*, *voice*) are not understood and are
  reported as unknown.
- YIN reports a pitch for inharmonic-but-periodic-ish material (bells); its f0 for such
  sounds is a compromise (497 Hz for a 520 Hz lowest partial). Polyphonic material yields at
  best one f0. `f0_midi` is a numeric convenience, not a note name.
- Tempo is one global estimate; tempo changes, swing and very sparse loops (< 4 onsets) are
  not handled. On real loops, octave errors (×2, ×½) and third errors (×3, ×⅓, e.g. a
  triplet feel) are possible: the shortest strong lag is preferred, so busy subdivisions
  can read as double or triple tempo. Only click trains were tested.
- Spectral frames are 8192 samples (~0.17 s at 48 kHz): partials closer than ~25 Hz are not
  resolved (tones below ~25 Hz f0 would read as less harmonic), and very short samples
  (< 1 frame) are analysed as one zero-padded frame. `decay_s` has 2048/512-frame
  resolution (~10–46 ms), so it is coarse for clicks.
- Inharmonicity uses the lowest strong spectral peak as reference (or the YIN f0 when the
  lowest peak is near one of its multiples); for noise it is meaningless (~0.25–0.55).
- `attack_s` is not meaningful for textures without a clear initial rise (e.g. rain: 0.85 s).
- The onset detector is also exposed as `assets.analysis.detect_onsets(mono, sr)` (onset sample
  positions, refined to the start of the energy rise in 32-sample sub-frames) and drives onset
  slicing of audio events (MUSIC_IR_SPEC "Audio material"). On abrupt synthetic bursts it is
  0.5 ms early at 48/96 kHz and 1.0–1.3 ms early at 22.05 kHz; onsets less than ~50 ms after
  the start of the analysed signal merge with the start.
- No timbre embeddings. CLAP (and other learned audio-text models) is a follow-up that needs
  a licence review of the code *and* model weights and a decision on model download size;
  see ADR-0006.
- The local HTTP API (`GET /assets?q=`) still searches by name; wiring descriptor search
  into it is a follow-up.
