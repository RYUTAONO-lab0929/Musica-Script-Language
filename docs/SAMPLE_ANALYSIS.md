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
- Files larger than 512 MiB are not read; at most the first 60 s are analysed
  (`truncated: true`, `duration_s` still reports the full length). Material above 48 kHz is
  resampled to 48 kHz (or 44.1 kHz for 88.2/176.4 kHz) before analysis.
- A file that cannot be read is stored with an `error` and no features; the batch continues.
  Unchanged files (same analysis version, size and mtime) are skipped unless `--force`.
  Results for assets removed by a rescan are dropped on the next `analyze`.

## Descriptors (exact definitions)

Signal: channels averaged to mono (peak/RMS use all channels). Frames: Hann, 2048 samples,
hop 512. *Active* frames are within 40 dB of the loudest frame; *sounding* frames within 60 dB.

| Descriptor | Definition |
|---|---|
| `duration_s`, `sample_rate`, `channels` | from the file header |
| `analyzed_s`, `analysis_sr`, `truncated` | span and rate actually analysed |
| `peak_dbfs`, `rms_dbfs`, `crest_db` | sample peak and RMS over all channels; crest = peak − RMS |
| `dynamic_range_db` | 95th − 10th percentile of frame RMS level over sounding frames |
| `attack_s` | 10 % → 90 % rise time of a 20 ms RMS envelope (hop 5 ms), relative to its 99th percentile |
| `decay_s` | time from the loudest frame until the frame level is 20 dB lower; `null` if that never happens in the analysed span |
| `sustain_ratio` | fraction of the sounding span (first..last sounding frame) within 12 dB of the loudest frame |
| `onset_count`, `onset_rate_hz` | 1024/256 frames whose energy rises ≥ 9 dB above the minimum of the previous 50 ms, within 50 dB of the loudest frame; first frame of each rise only; ≥ 50 ms apart; the file is preceded by silence |
| `tempo_bpm`, `tempo_confidence`, `rhythmic` | autocorrelation of the onset-strength curve (rectified frame-to-frame dB rise, mean removed) over 50–220 BPM lags, parabolic peak refinement. confidence = AC(best lag) / AC(0). `tempo_bpm` only when ≥ 4 onsets **and** confidence ≥ 0.3 (`rhythmic`), otherwise `null` |
| `spectral_centroid_hz`, `spectral_bandwidth_hz`, `spectral_rolloff_hz` | on the mean power spectrum of active frames: centroid, standard deviation around it, 85 % rolloff |
| `spectral_flatness` | mean over active frames of geometric/arithmetic mean of power, restricted to the frame's occupied band (5 %..95 % cumulative power, ≥ 8 bins, ≥ 20 Hz). Band-limited noise ≈ 0.5–0.6, partials ≈ 0 |
| `harmonicity`, `hnr_db` | YIN (de Cheveigné & Kawahara, JASA 2002) on ≤ 200 active frames, 40–2000 Hz, window 2048: d′ = minimum of the cumulative-mean-normalised difference. harmonicity = 1 − median d′ (periodicity; 1 = periodic, ≈ 0 = noise). hnr_db = 10·log10(h / (1 − h)), clipped to [−20, 40] |
| `pitch`, `f0_hz`, `f0_midi`, `pitch_confidence` | voiced frame: d′ < 0.25. confidence = voiced fraction × (1 − median d′ of voiced frames). If confidence < 0.5 → `pitch: "unpitched"`, `f0_hz: null`. Else f0 = median voiced f0. `f0_midi` uses A4 = 440 Hz only as a numeric scale (no tuning system implied) |
| `inharmonicity`, `spectral_peaks` | peaks of the mean active spectrum (≥ 40 Hz, within 30 dB of the strongest, ≥ 3 bins apart, ≤ 12). Reference = lowest peak, or the YIN f0 when the lowest peak is within 3 % of a multiple of it. inharmonicity = 2 × power-weighted mean of \|f/f0 − round(f/f0)\| over the other peaks (0 harmonic, ≈ 0.5 random). Single pitched partial → 0; otherwise < 2 peaks → `null` |

Why both harmonicity and inharmonicity: a bell-like tone is *periodic enough* for YIN to find
a pitch (our synthetic bell: harmonicity 0.90), yet its partials are off the harmonic series
(inharmonicity 0.53 vs 0.002 for a harmonic tone). "Metallic" is defined on the latter.

## Search vocabulary

A query is lower-cased and split into words; `rain like` → `rain-like`, `non periodic` →
`non-periodic`, `X-like` falls back to `X`. `not` / `no` / `without` / `non` negate the next
term (score → 1 − score). Stop words (a, and, but, with, sound, sample, …) are ignored; other
unknown words are returned in `unknown_terms` and lower `coverage` — never guessed.

Each rule is a range with a linear soft margin: membership 1 inside, falling to 0 at `soft`
outside (in octaves for frequency rules). A missing value (e.g. `decay_s: null`) uses the
rule's `missing` membership (0 unless stated). Term score = weighted mean of its rules
(weight 1 unless stated). Sample score = mean over the query's terms. A rule counts as
*matched* in the explanation when membership ≥ 0.5.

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
| sine 440 Hz | 440.02 | 1.0 | 0.0 | 440.0 | 0.003 | 0.0 | – | 1.0 | 0.5 | – (0.0) |
| harmonic 220 Hz (11 partials) | 220.0 | 0.999 | 0.002 | 426.4 | 0.002 | 0.0 | – | 1.0 | 0.5 | – (0.001) |
| noise LP 600 Hz | unpitched | 0.237 | 0.348 | 315.1 | 0.570 | 0.17 | – | 1.0 | 0.33 | – (0.02) |
| noise HP 4 kHz | unpitched | 0.081 | 0.483 | 13053 | 0.562 | 0.0 | – | 1.0 | 0.33 | – (0.004) |
| bell partials, τ 0.6 s | 496.9 | 0.897 | 0.526 | 1316 | 0.0005 | 0.0 | 1.23 | 0.29 | 0.4 | – (0.0) |
| same, 80 ms attack, −18 dBFS, τ 1.2 s | 480.4 | 0.829 | 0.526 | 1311 | 0.0 | 0.060 | 2.39 | 0.61 | 0.4 | – (0.0) |
| click train 120 BPM | unpitched | 0.384 | 0.428 | 12372 | 0.646 | 0.0 | 0.012 | 0.10 | 2.0 | 120.18 (0.875) |
| Poisson "rain" drops, 25/s | unpitched | 0.244 | 0.389 | 4761 | 0.522 | 0.85 | 0.07 | 0.53 | 10.25 | – (0.135) |

Search on that set (top 3 with scores):

- *dark sustained granular texture* → LP noise 1.000, HP noise 0.750, harmonic 0.625
- *metallic but soft resonance* → soft bell 1.000, bell 0.667, LP noise 0.636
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
  not handled. Octave errors are possible on real loops (lag range 50–220 BPM).
- `attack_s` is not meaningful for textures without a clear initial rise (e.g. rain: 0.85 s).
- No timbre embeddings. CLAP (and other learned audio-text models) is a follow-up that needs
  a licence review of the code *and* model weights and a decision on model download size;
  see ADR-0006.
- The local HTTP API (`GET /assets?q=`) still searches by name; wiring descriptor search
  into it is a follow-up.
