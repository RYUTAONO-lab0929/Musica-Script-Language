# Evidence: Stockhausen, Takemitsu and late-Sakamoto profiles and examples (Issue #18)

Date: 2026-12-09. Runtime: standalone (numpy DSP). Platform: macOS / Apple Silicon.
Audio files are not committed. The three examples use only our own material; they are
written from principles documented in the profiles and are not imitations or
reconstructions of any work or recording.

## Commands

```bash
uv run musica profiles validate
uv run musica validate --ruleset serial.twelve_tone examples/stockhausen_principles.msc
uv run musica validate --ruleset common_practice.basic examples/stockhausen_principles.msc
uv run musica render examples/stockhausen_principles.msc -o out/stockhausen.wav --report out/stockhausen.json
uv run musica render examples/takemitsu_principles.msc  -o out/takemitsu.wav  --report out/takemitsu.json
uv run musica render examples/sakamoto_principles.msc   -o out/sakamoto.wav   --report out/sakamoto.json
```

Windowed RMS values below are mono-mix RMS over the given time span of the rendered WAV
(computed with numpy/soundfile; not part of the render report).

## Validation (measured)

| Check | Result |
|---|---|
| `musica profiles validate` | `profiles: ok (15 profiles, 44 sources, 0 errors, 0 warnings)` |
| `serial.twelve_tone` on the Stockhausen-principles example | passed; hard 0, soft 0 (every track states complete row forms) |
| same check after changing one note (scratch copy) | 3 soft violations, one per group, at the changed note |
| `common_practice.basic` on that example | refused: scoped to common-practice styles, piece declares `serial` (exit 2) |
| two renders of each example | byte-identical WAVs (SHA-256 equal) |

## Render reports (measured)

| Field | stockhausen_principles | takemitsu_principles | sakamoto_principles |
|---|---|---|---|
| duration / sr / channels | 20.0 s / 48000 / 8 (`ring8`) | 38.0 s / 48000 / 2 | 36.0 s / 48000 / 2 |
| render time | 0.59 s | 0.54 s | 0.84 s |
| peak / true peak (dBFS) | -6.39 / -6.37 | -9.13 / -9.13 | -6.72 / -6.71 |
| safety gain | 0 dB | 0 dB | 0 dB |
| RMS | -32.3 dBFS | -25.0 dBFS | -24.3 dBFS |
| silence ratio (50 ms frames < -60 dBFS) | 0.02 | 0.33 | 0.12 |
| onset count | 142 | 141 | 147 |
| spectral centroid | 1579 Hz | 788 Hz | 1934 Hz |
| spectral flux | 0.0053 | 0.0030 | 0.0060 |
| dominant frequencies (Hz) | 82.4, 130.55, 293.52, 327.03, 348.91, 880.0, 932.19, 2200.01 | 138.61, 196.01, 233.09, 392.03, 415.37, 554.35, 1663.06, 2771.85 | 55.02, 218.54, 333.89, 440.0, 499.79, 548.49, 672.0, 1005.43 |
| MIDI used | no | no | no |

### Stockhausen principles: series in space

Per-channel RMS (ring8, channel k at k·45°): 0°: -27.2, 45°: -39.1, 90°: -17.2,
135°: -43.2, 180°: -45.1, 225°: -43.6, 270°: -18.0, 315°: -40.2 dBFS. The two side groups
(placed at +90° and -90°) dominate channels 2 and 6, the front group channel 0; the remaining
channels carry the rotating drone (two turns in 19 s) and the panning spill. The three groups
state P0, I6 (transposed inversion) and R3 of our own row at tempo factors 1, 2^(-4/12) and
2^(-8/12) (tempo 60 / 75.6 / 95.2 on an equal-step 60-120 scale).

### Takemitsu principles: collections and silence

| Window | RMS |
|---|---|
| 1-6.5 s (first phrase) | -21.1 dBFS |
| 8.5-13 s (written silence) | -63.7 dBFS |
| 21.5-24 s (written silence) | -67.6 dBFS |
| 34-38 s (end) | -105.2 dBFS |

The dominant frequencies are the C#3, G3, A#3, G4, G#4, C#5 of the first sonority and cell
(all in OCT(1,2)). A test checks that every phrase stays inside one octatonic collection and
that each melodic cell is set class (016).

### Sakamoto principles: not in sync

| Window | RMS |
|---|---|
| 0-26.5 s (loops, drone, weather) | -23.0 dBFS |
| 27-31 s (after the last note) | -42.9 dBFS |
| 31-36 s (resonance tail) | -66.2 dBFS |

The piano notes are detuned by -14, +19, -22, +17 and +12 cents; the 218.54 Hz and
548.49 Hz peaks lie near A3 -14 c (218.2 Hz) and C#5 -22 c (547.4 Hz) at the FFT's
resolution (about 0.03 Hz over 36 s, but peaks are broadened by decay and inharmonicity).
`theory.posttonal.pitch_classes` refuses these tracks (`OffGridError`), which a test checks:
pitch-class tools do not apply to this material. The three loop onsets never coincide
(periods 4.1, 5.3, 6.7 s), also checked by a test.

## Not measured / limitations

- No listening test was done; the metrics show level, spectrum, silence and channel
  distribution only, not musical quality or stylistic closeness (which is not the goal).
- `elevation` is not used; layouts are horizontal.
- No score or recording of the three composers was used, analysed or stored.
