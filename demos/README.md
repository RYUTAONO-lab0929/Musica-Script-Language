# Demonstration works (issue #32)

Original works made with MusicaScript and rendered by the standalone runtime only (own DSP:
no commercial plugins, no samples). Works 1–6 of `docs/PRODUCT_SPEC.md` §13 are here; works
7–13 will be added the same way.

Each directory `NN-slug/` holds:

| file | content |
|---|---|
| `demo.toml` | number, slug, title, source, theory rulesets and isorhythm tracks to check |
| `*.msc` or `generate.py` | the source (a `.py` source defines `build_ir()` and is used only where the language cannot express the method, e.g. a counterpoint search) |
| `sketch.py` (optional) | a drafting aid that prints the `.msc` source exactly (checked by a test) |
| `ir.json` | compiled Music IR |
| `validation.json` | theory ruleset reports and isorhythm analyses |
| `analysis.json` | render report + evaluation v2 of the 48 kHz render (v1 measurements, BS.1770 loudness / LRA, self-similarity structure) — same code as `musica analyze --v2` |
| `README.md` | intent, profile claims used (by claim id), own modelling choices, measured numbers, limitations |

WAV files are not committed. Reproduce everything with:

```bash
uv run python demos/build.py                       # compile + validate, compare with committed files
uv run python demos/build.py --write               # rewrite ir.json / validation.json
uv run python demos/build.py --render --wav-dir /tmp/musica-demos [--keep-wav] [01 05 ...]
```

`--render` writes one WAV at a time into `--wav-dir`, measures it, deletes it (unless
`--keep-wav`), writes `analysis.json`, refreshes the measured tables below and in each README,
and checks the claims every work makes: 30–90 s, the declared channel count with signal in
every channel, sample and true peak ≤ −1 dBFS, a measurable integrated loudness, at least one
onset. It refuses to start when less than 1.2 GiB is free on the WAV directory's disk.
A single work can also be rendered with the CLI, e.g.
`uv run musica render demos/05-serial-chamber/serial.msc -o /tmp/serial.wav` and
`uv run musica analyze --v2 /tmp/serial.wav`.

Tests (`tests/test_demos.py`): sources compile to the committed IR, sketches reproduce their
sources, validations pass, committed measurements meet the claims and match the READMEs, and
every work is re-rendered at 22.05 kHz in CI and checked against the same claims. A full
48 kHz re-render compared with `analysis.json` is marked `local_only`.

## Index (measured at 48 kHz)

<!-- measured:begin (written by demos/build.py --render) -->
| # | work | source | duration | ch | true peak | LUFS | onsets | checks |
|---|---|---|---|---|---|---|---|---|
| 01 | [Talea in three voices (isorhythmic motet)](01-isorhythmic-motet/README.md) | `motet.msc` | 54.0 s | 2 | -3.51 dBFS | -14.7 | 335 | isorhythm(tenor) - passed |
| 02 | [Chorale in G (four-part chorale)](02-baroque-chorale/README.md) | `chorale.msc` | 37.0 s | 2 | -2.67 dBFS | -13.2 | 243 | common_practice.chorale - passed |
| 03 | [Fugue in D minor with inversion (four-voice fugue)](03-four-voice-fugue/README.md) | `generate.py` | 77.4 s | 2 | -1.65 dBFS | -16.3 | 182 | common_practice.chorale - passed |
| 04 | [Waltz in F (waltz in 3/4)](04-waltz/README.md) | `waltz.msc` | 44.0 s | 2 | -3.60 dBFS | -14.5 | 114 | common_practice.basic - passed |
| 05 | [Row in four voices (twelve-tone chamber piece)](05-serial-chamber/README.md) | `serial.msc` | 58.0 s | 2 | -2.62 dBFS | -14.6 | 157 | serial.twelve_tone - passed |
| 06 | [Moments in a ring (electroacoustic, 8 channels)](06-electroacoustic-space/README.md) | `space.msc` | 63.0 s | 8 | -3.30 dBFS | -15.7 | 255 | - |
<!-- measured:end -->

Profile claims are cited as `<profile id>#<claim id>` (see `musica profiles show <id>`); a
README says explicitly where a choice is our own and not a claim of any profile.
