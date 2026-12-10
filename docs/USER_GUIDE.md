# MusicaScript user guide

This guide is for people who want to make music with MusicaScript. It walks through the common
tasks in order. The specifications ([LANGUAGE_SPEC](LANGUAGE_SPEC.md),
[MUSIC_IR_SPEC](MUSIC_IR_SPEC.md), [ARCHITECTURE](ARCHITECTURE.md)) hold the full rules; this
guide links to them instead of repeating them.

Every command below was run on `main` while this guide was written, or is covered by a test or CI
job named next to it. Commands are run from the repository root. Output paths under `out/` are
ignored by git.

Contents:
[1. Install and first piece](#1-install-and-first-piece) ·
[2. The language by example](#2-the-language-by-example) ·
[3. Theory validation and knowledge profiles](#3-theory-validation-and-knowledge-profiles) ·
[4. AI composition and reference dossiers](#4-ai-composition-and-reference-dossiers) ·
[5. The Studio UI](#5-the-studio-ui) ·
[6. Exports and their limits](#6-exports-and-their-limits) ·
[7. Local samples and plugins](#7-local-samples-and-plugins) ·
[8. Troubleshooting](#8-troubleshooting)

## 1. Install and first piece

### Install

The steps are the same as in the [README](../README.md). You need [uv](https://docs.astral.sh/uv/)
and libsndfile (bundled with the `soundfile` wheel on macOS).

```bash
git clone https://github.com/RYUTAONO-lab0929/Musica-Script-Language.git
cd Musica-Script-Language
uv sync                                   # Python 3.12, pinned dependencies
```

CI runs the same install (`uv sync --frozen`) on every pull request.

### Check a piece

```bash
uv run musica check examples/hello.msc
```

A clean file prints nothing and exits 0. With errors, each diagnostic shows the file, line,
column, code and often a hint:

```text
examples/repair/broken_draft.msc.txt:17:3: error MS202: part 'melody' uses unknown instrument 'belll'
  hint: declared instruments: air, bell
```

`--json` prints the same diagnostics as a JSON list (useful for scripts and agents).

### Render audio and stems

```bash
uv run musica render examples/hello.msc -o out/hello.wav --stems out/hello_stems
```

This writes `out/hello.wav` and one WAV per part in `out/hello_stems/` (`melody.wav`,
`wind.wav`). It prints a JSON summary: the files written, the render report (sample rate,
channels, duration, `midi_used: false`) and measurements of the mix (peak, true peak, RMS,
onsets, dominant frequencies). Open the WAV files in any audio player or DAW.

Useful options (see `uv run musica render --help`):

| Option | Effect |
|---|---|
| `--sr 22050` | sample rate: 22050, 44100, 48000 (default) or 96000 |
| `--report out/hello.report.json` | write the render report and analysis to a file |
| `--ir-out out/hello.ir.json` | also write the Music IR |
| `--seed N` | seed for `choose(...)` (see below) |

The output is always limited to a −1 dBFS peak. Renders are offline; nothing is played back.

### Measure and format

```bash
uv run musica analyze out/hello.wav                          # peak, RMS, centroid, onsets, ...
uv run musica analyze out/hello.wav --v2 --png out/hello.png # + BS.1770 loudness, structure, spectrogram PNG
uv run musica fmt examples/hello.msc                         # print the formatted source; -w rewrites the file
```

## 2. The language by example

The examples in [`examples/`](../examples/) are the best starting point:

| File | Shows |
|---|---|
| `hello.msc` | notes, a continuous `tone`, curves, effects, a cents offset (`A4+50c`) |
| `form_and_chance.msc` | sections, `form`, `choose`, per-note parameters |
| `functions.msc` | recursive `def`, arithmetic, conditionals, 19-EDO |
| `param_control.msc` | instrument and bus parameters changing while a sound plays |
| `raga_yaman.msc` | a just-intonation `ratios(...)` tuning with scale degrees `^n` |
| `spatial_ring.msc` | an 8-channel ring layout |

The short piece below uses the main features together. Save it as `tour.msc`, then run
`uv run musica check tour.msc` and `uv run musica render tour.msc -o out/tour.wav`.

```text
piece "Guide tour" {
  meta { seed: 11 }
  tempo 72 -> 96 over 16b
  meter 4/4
  tuning cents([0, 200, 400, 500, 700, 900, 1100], a4: 440hz, tonic: 261.63hz)

  let cell = seq [^0:1b, ^2:1b, ^4:2b]
  def rise(s, n) = if n <= 1 then s else concat(s, rise(transpose(s, 200c), n - 1))

  instrument bell = synth.additive(partials: [1, 0.5, 0.25], release: 500ms)
  instrument pad = synth.subtractive(wave: "saw", cutoff: 400hz, attack: 1s, release: 2s)
  bus hall = fx.reverb(size: 0.8, mix: 0.3)

  part lead on bell -> hall {
    pan: curve(0s: -0.6, 20s: 0.6)
  }
  part drone on pad -> hall {
    at 0s: tone 20s at ^0
    cutoff: curve(0s: 300hz, 10s: 2kHz, 20s: 300hz) interp exp
    gain: -10dB
  }

  section A length 8b {
    lead {
      at 0b: rise(cell, 2) vel 0.7
    }
  }
  section B length 8b {
    lead {
      at 0b: choose([cell, retrograde(cell)]) vel 0.6
      at 4b: transpose(cell, choose([200c, 500c])) vel 0.6
    }
  }

  form [A, B * 2, A]
}
```

What each part does:

- **Tuning.** `cents([...])` defines one octave of steps from `tonic`; `^n` is step *n*. Other
  tunings are `edo(n, a4: 440hz)` (any equal division) and `ratios([...])` (just intonation).
  Transpositions are in cents (`200c`) or semitones (`7st`) and work in any tuning.
  Rules: LANGUAGE_SPEC "Pitch and tuning".
- **Time.** `b` is beats under the tempo map (`tempo 72 -> 96 over 16b` is a ramp); `s` and `ms`
  are seconds. Both can be mixed in one piece.
- **Sounds, not only notes.** `tone 20s at ^0` is one continuous sound. Its `cutoff` curve acts
  while it plays, because `cutoff` is a continuous parameter of `synth.subtractive`. Parameters
  that are only read at each note onset give warning MS285. Rules and the list of continuous
  parameters: LANGUAGE_SPEC "Controls".
- **Curves.** `curve(<time>: <value>, ...)` with `interp linear | exp | step | smooth`, on `gain`,
  `pan`, instrument parameters, and bus effects (`reverb.mix: curve(...)` inside the bus body).
- **Sections and form.** Times inside a section start at the section start. `form [A, B * 2, A]`
  sets the order. Without `form`, sections play once each, in order. Rules: LANGUAGE_SPEC
  "Sections and form".
- **`choose`.** Picks one candidate, optionally weighted (`choose([a, b], [3, 1])`). Each `B`
  instance draws again. The same source and seed always give the same Music IR. Change the seed
  with `meta { seed: n }` or `--seed n`:

  ```bash
  uv run musica compile examples/form_and_chance.msc --seed 3 -o out/fc3.ir.json
  ```

  Rules: LANGUAGE_SPEC "Stochastic choice".
- **`def`.** Pure functions with recursion and `if ... then ... else`. There is no file, network
  or clock access, and recursion depth and evaluation steps are limited (MS906, MS907). Rules:
  LANGUAGE_SPEC "User functions" and §5 "Limits".

`musica render` also accepts a Music IR file: `uv run musica render out/fc3.ir.json -o out/fc3.wav`.
`uv run musica schema -o out/music-ir.schema.json` writes the IR JSON Schema.

Editor support: a TextMate grammar for `.msc` files is in `editors/textmate/` (see LANGUAGE_SPEC §7).

## 3. Theory validation and knowledge profiles

### Validate a piece against a ruleset

```bash
uv run musica validate demos/02-baroque-chorale/chorale.msc --ruleset common_practice.chorale
```

```text
common_practice.chorale: passed (hard 0, soft 0, statistical 0, aesthetic 0, excepted 0, not analysed 0)
```

Built-in rulesets: `generic.ranges` (any tuning), `common_practice.basic`,
`common_practice.chorale` and `serial.twelve_tone` (12-EDO only). What each rule checks:
[THEORY_ENGINE](THEORY_ENGINE.md).

A hard violation fails validation (exit 1) and names the rule, voices and time. For a two-part
piece with `upper` G4–A4 over `lower` C4–D4:

```text
fifths.msc:6: error [common_practice.basic.parallel_fifths] parallel fifths between 'upper' and 'lower': C4/G4 -> D4/A4 at 0s -> 0.75s
common_practice.basic: FAILED (hard 1, soft 0, statistical 0, aesthetic 0, excepted 0, not analysed 0)
```

If the parallel is intended, add `meta { allow: "common_practice.basic.parallel_fifths" }`. The
violation is then listed as `excepted` and validation passes.

A ruleset refuses a piece outside its scope (exit 2). For example, `common_practice.basic` on the
19-EDO `examples/functions.msc` says the ruleset is scoped to `edo12`. Validation checks rule
conformance only; it says nothing about artistic value. `--json` prints the full report.

### Knowledge profiles

Profiles describe a composer, period, work group or musical culture as claims with cited
sources.

```bash
uv run musica profiles list                          # id, kind, number of claims, source, name
uv run musica profiles show composer.bach.chorales   # claims and their resolved sources (JSON)
uv run musica profiles validate                      # check all built-in and plugin profiles
```

The source column of `profiles list` says where each profile was loaded from:
`builtin:musicascript` for the profiles shipped with MusicaScript, `plugin:<name>` for a
profile pack installed as a Python plugin. `--json` gives the same value as `origin`.

Built-in profiles cover Machaut, Bach, Stockhausen, Takemitsu, Sakamoto (late period) and
Hindustani classical music (with three rāg work groups). A profile id can be passed to
`musica compose-team --profile` and recorded in a piece's `meta { profile: "..." }`. The
format, sources and how to add your own pack: [KNOWLEDGE_PROFILES](KNOWLEDGE_PROFILES.md).

## 4. AI composition and reference dossiers

### Providers and cost

| Provider | What it uses | Cost |
|---|---|---|
| `rule-based` | built-in template, no AI (`ai_generated: false`) | free, offline |
| `scripted-fake` | `compose-team` only: a deterministic non-AI dry run (its default) | free, offline |
| `claude-code` | the local `claude` CLI and its existing login, run without tools | your Claude plan; API key variables are not passed to the CLI |
| `anthropic` | the Anthropic API with `ANTHROPIC_API_KEY` | **paid** per token on your API account |
| `openai` | the OpenAI API with `OPENAI_API_KEY` | **paid** per token on your API account |

The default for `compose` and `repair` is `--provider auto`. It uses `claude-code` if the
`claude` CLI is installed, otherwise `rule-based`, and never a paid API, even when
`ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is set. To use a paid API, pass `--provider anthropic`
or `--provider openai`; naming it is the opt-in. When a key is set but `auto` leaves it unused,
a one-line note on stderr says so and shows the flag to pass.
If your `claude` CLI is logged in with an Anthropic Console (API) account instead of a Claude
subscription, `claude-code` (and so `auto`) is billed to that API account.

MusicaScript does not know your prices: reports estimate tokens (characters / 4) and leave
`est_cost_usd` as `null`. Calls are capped: `compose` and `repair` at most 6 provider calls
(`--max-iters`, default 3); `compose-team` at most 30 calls, 8 program versions and 3600 s.

The local server never uses an LLM provider unless you enable it when starting it:
`uv run musica serve --allow-provider anthropic` is the explicit opt-in for paid API use from the
UI. Without it, such a request is refused with 403.

### Compose from a prompt

```bash
uv run musica compose "a slow, dark ambient piece in 3/4" -o out/sketch --provider rule-based
```

The output directory holds `piece.msc`, `piece.wav`, `piece.ir.json`, `stems/`, one
`iterN.msc` per iteration and `report.json` (iterations, compiler diagnostics, audio
measurements, stop reason, usage). The loop feeds compiler errors and audio measurements back
to the provider until the result passes or a cap is reached. The printed JSON has `ok`; the exit
code is 0 when it is true and 1 otherwise.

With `--provider claude-code` the same command asks the local Claude Code CLI. Real runs are
recorded in [docs/evidence/9-real-llm-compose.md](evidence/9-real-llm-compose.md).

### Repair a draft that does not compile

```bash
uv run musica repair examples/repair/broken_draft.msc.txt -o out/repair --provider claude-code --max-iters 3
```

`repair` needs an AI provider: `rule-based` is refused (exit 2), and so is `auto` without the
`claude` CLI (it falls back to `rule-based`), and so is a draft that already
compiles. The draft's diagnostics become the first request; the draft is saved as `seed.msc`.
A real run, with the seeded errors and the diff, is in
[docs/evidence/10-real-llm-repair.md](evidence/10-real-llm-repair.md). This command was not
re-run for this guide; refusals and the loop are covered by `tests/test_agent_repair.py`.

### Multi-role composition

```bash
uv run musica compose-team "a short chorale-like piece" -o out/team --profile composer.bach.chorales
```

Roles (historian, theorist, composer, arranger, critic and others) write and review the piece.
With the default `scripted-fake` provider this is a free dry run that shows the workflow and
files (`versions/`, `report.json`). Pass `--provider claude-code` for real AI output. Roles,
budgets and stop rules: [AGENT_ROLES](AGENT_ROLES.md); a real run:
[docs/evidence/26-multi-role-compose.md](evidence/26-multi-role-compose.md).

### Reference dossiers (`musica ref`)

A dossier collects references for a request (composer, period, form) with their sources and
licence flags. It is given to the AI as data, and the result is checked against it so that it
does not copy the references. Dossiers live outside the repository, in
`~/.musicascript/references/` (or `$MUSICASCRIPT_REFERENCES`, or `--root`).

```bash
uv run musica ref new --composer "J. S. Bach" --form chorale          # prints the dossier id (dos-...)
uv run musica ref build --composer "J. S. Bach" --form chorale --file out/hello_export/hello.mid --offline
uv run musica ref list
uv run musica ref show --summary dos-a6c7e01dfd1c2812                 # use your own id
uv run musica compose "a short chorale" -o out/dossier_sketch --provider rule-based \
  --dossier dos-a6c7e01dfd1c2812 --reference-file out/hello_export/hello.mid
```

- `ref build` adds nearest pieces from a local corpus index (`--corpus-db` or
  `$MUSICASCRIPT_CORPORA_ROOT`), your own files (`--file`: stored as file name, sha256 and
  derived features only) and pages you name (`--url`). It never searches the web. `--offline`
  never touches the network. Review the dossier with `ref show --summary` before composing.
- The compose report then contains `dossier` (items, cited items, licence flags) and
  `anti_copy` (status `checked`, `partial`, `not_measured` or `not_checked`, and any flagged
  items with their measured overlap). The thresholds are engineering choices, not legal
  guarantees.

Fetching rules and limits: [SECURITY](SECURITY.md) "Local assets"; design:
[ADR-0008](adr/0008-reference-dossiers-instead-of-training.md) and [REFERENCES](REFERENCES.md).

## 5. The Studio UI

The Studio is a local web app for the loopback-only API. Start the API from the repository root,
then the UI in a second terminal (needs Node and pnpm):

```bash
uv run musica serve            # API on http://127.0.0.1:8765
cd ui && pnpm install
pnpm dev                       # Studio on http://127.0.0.1:3000
```

Open `http://127.0.0.1:3000`. Use `127.0.0.1` for both, or `localhost` for both; the API refuses
cross-site requests. The API only binds to `127.0.0.1` or `localhost` and only accepts the UI on
port 3000 unless you add an origin with `--allow-origin`. Other server options:
`uv run musica serve --help`.

What the screens do:

| Screen | Use it to |
|---|---|
| Studio | compose from an instruction (provider, iterations, sample rate, optional dossier id); edit MusicaScript with live diagnostics, format and re-render (Ctrl/⌘+Enter); listen to the mix and stems; see the measurements, a timeline of the Music IR and a spectrogram; open recent jobs |
| Composer library | read each profile's claims, cited sources, measured data and evidence reports |
| Music history | see profiles on a time axis and filter them |
| Audio assets | search your local sample registry (ids and public metadata, never paths) |
| Analysis | measure a finished job's mix or stems and read each compose iteration |
| Rendering settings | set the sample rate and see the limits the server enforces |
| History | list all jobs, filter them, reopen one in the Studio or Analysis |
| System diagnostics | versions, runtimes, plugin hosts, tools, profile validation, job storage and free disk |

Composer, era, meter, tuning, tempo and instrumentation have no separate fields: write them in
the instruction or the source. AI providers appear disabled unless the server was started with
`--allow-provider`. Details per screen: [ui/README.md](../ui/README.md). CI checks these screens
end to end against a real `musica serve` with the rule-based provider (`ui/e2e/`).

## 6. Exports and their limits

```bash
uv run musica export examples/hello.msc -o out/hello_export
uv run musica export examples/hello.msc --format midi,musicxml,report -o out/hello_export
uv run musica export examples/hello.msc --format musicxml -o -      # one text format to stdout
```

The default is every format: `midi`, `musicxml`, `mei`, `pdf` and `report`. A status line per
format goes to stderr (`written`, `skipped` with a reason, or `failed`), with warnings for
anything not represented. The input may be `.msc` or a Music IR `.json`.

| Format | Limits |
|---|---|
| MIDI (SMF 1) | notes only; microtones as per-note pitch bend, with a warning when channels run out; no program changes; tempo ramps as 1/8-beat tempo steps |
| MusicXML 4.0 | quantised to a 32nd-note grid (no tuplets; moved notes are counted in a warning); microtones as fractional `<alter>` at 1-cent resolution, which many notation programs show only approximately; tempo ramps as start tempo plus accel./rit.; a piece without `meter` is notated in 4/4 |
| MEI 5.0 | only pieces on the 12-semitone grid; a microtonal piece is skipped with a reason (use MusicXML) |
| PDF | only through an engraver you installed yourself (MuseScore, or LilyPond with musicxml2ly) on `PATH`; otherwise skipped. The engraver runs confined (see section 7); if confinement is unavailable the PDF fails and the other formats are still written |
| report | `*.export-report.json` and `.md`: what was written, skipped and left out, and why |

Sounds that are not notes (`tone` gestures, audio events, control curves) are never in a score.
A piece with no notes at all, such as a pure electronic piece, skips MIDI, MusicXML, MEI and PDF
with a reason instead of writing an empty score. Render it as audio instead. Exit code: 0 when
every requested format was written or deliberately skipped, 2 when one failed. Full rules:
[ARCHITECTURE](ARCHITECTURE.md) "Export".

## 7. Local samples and plugins

Everything here is local. Nothing is uploaded, and the repository never stores your sample
files, plugin binaries or paths.

### Samples

1. List the folders MusicaScript may read in `~/.musicascript/config.toml` (or
   `$MUSICASCRIPT_HOME/config.toml`). Only these folders are ever scanned or read:

   ```toml
   [[roots]]
   label = "samples"
   path = "~/Music/Samples"
   ```

2. Scan, list, analyse and search:

   ```bash
   uv run musica assets scan                      # read-only scan of the configured roots
   uv run musica assets list --kind audio         # id, kind, name
   uv run musica assets analyze                   # measure descriptors (stored in the registry)
   uv run musica assets vocabulary                # words that search understands
   uv run musica assets search "bright noisy"     # ranked matches with the measured evidence
   ```

3. Use a sample by its registry id (never a path; a path is error MS291):

   ```text
   instrument kit = sampler(asset: "audio_0123456789abcdef0123")
   part texture on kit {
     at 0b: audio(slice: 1, of: 8, dur: 2b, reverse: true)
     at 2b: audio(offset: 1s, length: 2s, stretch: 1.5, pitch: -2st)
   }
   ```

   Replace the id with one from `assets list`. Slicing, looping, stretch, pitch and fades:
   LANGUAGE_SPEC "Audio material".

The registry (`registry.sqlite`) and the analysis results stay in `~/.musicascript/`, outside
the repository.

### Plugins (VST3 / AU)

Plugin support is optional and local only. It needs an extra install (`uv sync --extra au` for
the macOS AU host, `--extra plugins` for the VST3 host; see ADR-0005). Plugins are registered by
scanning a root, then `musica plugins discover` lists installed plugins and `musica plugins params ID`
records the parameters a plugin reports. A `plugin.<registry id>` device only accepts those
parameters; none are invented. `musica render --plugin-fallback standalone` substitutes and
reports when a plugin is unavailable (the default is to fail).

Sandbox limits ([SECURITY](SECURITY.md), [ADR-0005](adr/0005-plugin-host.md)):

- Each plugin job runs in a fresh worker process with an allow-listed environment and a temporary
  HOME. On macOS it runs under `sandbox-exec`: no file writes outside the job directory and no
  outbound IP. If the sandbox is missing or fails its probe, plugin jobs are refused, never run
  unconfined. A request cannot turn this off.
- **The sandbox protects against accidents, not against malicious plugins.** A plugin is native
  code running as you; it can still read your files, open URLs or apps through LaunchServices,
  and start other programs. Install only plugins you trust.
- On Linux there is no write or network sandbox, only the allow-listed environment and temporary
  HOME.
- Support for licensed commercial plugins is only partly verified. An owned commercial AU effect
  rendered a piece through the sandboxed worker (DoD 14); owned commercial instruments are not
  verified (DoD 13), because no installed AU instrument is sandbox-safe
  ([docs/evidence/13-14-licensed-plugins.md](evidence/13-14-licensed-plugins.md)). Some licensed
  plugins hang under the sandbox. The keychain (SecurityServer) deny was exercised with two owned
  commercial AU effects (Audio Damage, DoD 14) and did not break them; other commercial plugins are
  untested ([evidence](evidence/13-14-licensed-plugins.md), [#211](https://github.com/RYUTAONO-lab0929/Musica-Script-Language/issues/211)). The earlier
  runtime runs used Apple's system AUs ([docs/evidence/23-plugin-runtime.md](evidence/23-plugin-runtime.md)).

### Ableton Live

`musica ableton` builds a piece in a **dedicated test Set** in Ableton Live 12 through a small
Remote Script, the MusicaScript bridge ([ADR-0004](adr/0004-ableton-control-path.md), #25). It was
verified on Live 12.4.16 on one Mac on 2026-12-10 ([evidence](evidence/15-ableton-live.md));
CI tests it with a fake Live only, and a Live update may break it (run `musica ableton check`
after updating Live). Render/export and saving the Set stay manual in Live; every
`musica ableton` command says so.

Setup, once per machine:

1. Copy the Remote Script into your User Library. `--dest` is required (nothing is written
   without it; running the command without `--dest` prints the default folder):
   `musica ableton install-script --dest "<User Library>/Remote Scripts"`. On macOS the
   default User Library is `~/Music/Ableton/User Library`, so this is usually
   `musica ableton install-script --dest "$HOME/Music/Ableton/User Library/Remote Scripts"`.
2. Restart Live.
3. In Preferences (Settings) → Link, Tempo & MIDI → Control Surface, choose **MusicaScript**
   (leave its Input and Output at None). When the script starts it writes a fresh session token
   to `~/.musicascript/ableton/session-token` (mode 0600) and listens on `127.0.0.1:9201`.
4. Save an empty Set as `MusicaScript-Test.als`. Use it only for MusicaScript; never a real
   project.
5. Rename track 1 of that Set to `__MUSICASCRIPT_TEST_SET__` (the sentinel track), and save.
6. Run `musica ableton check`. It prints the Test Set guard result and the capabilities the
   bridge found (exit 0 = guard passed, 1 = the open Set is refused, 2 = no bridge or bad token).

Then `musica ableton build piece.msc` (or a Music IR `.json`) compiles the piece, plans it and
builds it in the test Set: tempo, meter, one track per part, a native stand-in instrument for
some built-in synths (`synth.fm` / `synth.sine` / `synth.additive` → Operator,
`synth.subtractive` → Analog, `synth.pluck` → Tension; parameters are not transferred) and one
arrangement MIDI clip per part. It prints a JSON report with every operation, its read-back and
every Degradation, i.e. what was not done and why: microtonal notes more than ±1 cent off the
12-semitone grid (never rounded; the render-to-audio fallback is not implemented yet), synth
gestures, audio events, control curves (automation), buses and effects, tempo changes after the
first tempo.

Safety rules the bridge enforces itself, so a client bug cannot bypass them:

- It listens on 127.0.0.1 only and needs the session token on every request; a missing or wrong
  token closes the connection before anything runs. The token changes each time Live starts the
  script.
- It writes only when the open Set's file name is `MusicaScript-Test.als` **and** track 1 is
  named `__MUSICASCRIPT_TEST_SET__`, checked again before every write. Anything else fails closed.
- It runs a fixed list of commands only (no code evaluation, no arbitrary Live API calls), never
  modifies the sentinel track, and `set_param` accepts only parameter names the device reports.

Optional `~/.musicascript/ableton/bridge.json` changes the port or the test Set name, e.g.
`{"port": 9202, "test_set_name": "My-MS-Test.als"}`; restart Live after editing it. The ports
11000, 11001, 9877 and 9878 are refused because other bridges use them. (ADR-0004 speaks of
`~/.musicascript/config`; the implementation keeps the bridge's settings in this separate
`ableton/bridge.json` next to the token.)

`MUSICASCRIPT_HOME` and Live: a Live started from the Dock or Finder does not inherit
environment variables from your shell, so the Remote Script uses the default
`~/.musicascript` even if you set `MUSICASCRIPT_HOME` for `musica`. Leave `MUSICASCRIPT_HOME`
unset for `musica ableton ...`, or point it at `~/.musicascript`; otherwise the CLI looks for the
token in the wrong folder and reports "no session token".

The bridge closes a connection that sends no complete line within 3 seconds, or none for
2 minutes, so idle connections cannot block it (at most 4 connections at a time). It also
closes a connection that stops reading its replies: when nothing could be sent to it for
30 seconds. Any program on your Mac can still keep reconnecting and occupy the 4 slots, so
`musica ableton ...` may then report that the bridge closed the connection. This is accepted
because the bridge listens on 127.0.0.1 only; quit that program, or restart Live, to free the
slots.

The plugin commands were not run for this guide; plugin discovery and the runtime are covered
by `tests/test_plugin_discovery.py` and `tests/test_plugin_runtime.py`. The Ableton commands
above were run on Live 12.4.16 ([evidence](evidence/15-ableton-live.md)); in CI the adapter is
covered by `tests/test_ableton_runtime.py` and `tests/test_ableton_bridge.py` (fake Live).

## 8. Troubleshooting

### Common diagnostics

Every compiler diagnostic has a code; the full table is LANGUAGE_SPEC §6.

| Code | Usual cause |
|---|---|
| MS100 | syntax error; the message lists the expected tokens (also: a space between a number and its unit) |
| MS201 | a name declared twice |
| MS202 / MS203 | a part uses an unknown instrument / bus (often a typo; the hint lists declared names) |
| MS210 | tuning error, e.g. `a4: 432` without `hz` |
| MS220–226 | unknown device or parameter, wrong unit, value out of range |
| MS240 | pitch outside 0.001 Hz to 24 kHz |
| MS250 | unknown name |
| MS260 | wrong arguments to a function or `def` |
| MS265 | `choose` with an empty list or bad weights |
| MS285 (warning) | an instrument parameter curve that is only read at note onsets |
| MS291 | `audio()` asset is a path or not a registry id |
| MS302 | no sound events (often a follow-on of an earlier error) |
| MS310 / MS311 | `form` names an unknown section / a section uses an unknown part |
| MS901–908 | a resource limit (events, length, nesting, recursion, step budget) |

`musica check --json` gives the same diagnostics as JSON. `musica repair` with an AI provider can
fix drafts that do not compile.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success (for `export`: every format written or deliberately skipped) |
| 1 | the source has errors (`check`, `compile`, `render`, ...); `validate` found unexcepted hard violations; `compose`, `repair` or `compose-team` ended without a passing piece |
| 2 | invalid request or a failure outside the source: bad arguments, render error (e.g. an unsupported sample rate), invalid Music IR file, unknown or out-of-scope ruleset, an export format failed, `repair` refused, `serve` refused to bind a non-loopback host or found another server using the same home |

Unexpected data errors print one line. Set `MUSICASCRIPT_DEBUG=1` to get the full traceback.

### Where files are stored

| What | Where |
|---|---|
| CLI output | where you point `-o` / `--stems` |
| Settings, asset registry | `~/.musicascript/` (`config.toml`, `registry.sqlite`); set `MUSICASCRIPT_HOME` to use another folder |
| Reference dossiers | `~/.musicascript/references/` or `$MUSICASCRIPT_REFERENCES` |
| Server jobs | `<home>/api/jobs/<job id>/` (`mix.wav`, `stems/`, `piece.msc`, `piece.ir.json`, ...) |
| Job history | `<home>/api/history.sqlite`; one server per home (`<home>/api/server.lock`) |
| Ableton bridge token and config | `<home>/ableton/session-token` (written by the Remote Script in Live, mode 0600), optional `<home>/ableton/bridge.json` |

Since #245 (PR #247), the file output flags (`-o`, `--ir-out`, `--report`, `--png`) create
missing parent folders but refuse a target that is a symlink or exists and is not a regular file,
so `-o /dev/null` exits 2 (`refusing to write null: it exists and is not a regular file`). To send
a text output to stdout instead, use `-` (`compile -o -`, `schema -o -`, `render --ir-out -` or
`--report -`, `export --format <one text format> -o -`). The WAV of `render -o` and `--stems`
cannot go to stdout.

The server deletes old finished job outputs, never running ones: by default beyond 50 jobs,
4 GiB in total or 7 days. Change the size and age limits with `--max-jobs-gib` and
`--job-ttl-days` (0 = no limit). New jobs are refused when less than 1 GiB of disk is free.

### Other problems

- **The UI cannot reach the API.** Open the page and the API on the same host name
  (`127.0.0.1` or `localhost`), and keep the UI on port 3000 or start the API with
  `--allow-origin <exact origin>`.
- **A provider is greyed out in the UI.** Restart the server with `--allow-provider NAME`.
- **No PDF.** Install MuseScore or LilyPond yourself; the export report says why the PDF was
  skipped or failed.
- **A render is refused as too large.** `--max-render-gib` (default 8) limits the audio buffers;
  shorten the piece, lower `--sr` or drop `--stems`.
- **Security questions.** See [SECURITY](SECURITY.md).
