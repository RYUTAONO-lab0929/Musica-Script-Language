# MusicaScript Language

**MusicaScript** is an AI-native music programming language and composition system. It lets people and
AI agents program musical thought, compositional principles, tuning, sound design and space — and
render the result to real audio without depending on MIDI or any particular DAW.

> Status: **v1.0.0**. Text → AST → Music IR → audio works end-to-end with the
> built-in DSP runtime, together with the theory engine, six knowledge profiles, exports, the AI agents, the local API
> and the UI. An owned commercial audio effect (AU) has rendered on a real machine through the sandboxed plugin worker
> ([evidence](docs/evidence/13-14-licensed-plugins.md)), and an owned commercial instrument (FM8, VST3) has rendered
> under the same sandbox (licensed or demo mode not determined). The Ableton Live link is not verified yet, and the plugin sandbox is macOS-only (on Linux the VST3 backend runs without one). See the known
> limitations in the [CHANGELOG](CHANGELOG.md), the [final report](docs/FINAL_REPORT.md), the
> [Definition of Done](docs/DEFINITION_OF_DONE.md), [ROADMAP](docs/ROADMAP.md) and the GitHub Issues.

## What works today (verified by tests)

- Formal grammar ([grammar.lark](src/musicascript/lang/grammar.lark)), parser, typed compiler with located diagnostics.
- Notes **and** continuous sound gestures, control curves, tempo ramps, beats + seconds in one piece.
- Tunings beyond 12-EDO: any EDO, ratio sets (just intonation), cents sets, scale-degree pitches, cents offsets, Hz.
- Music IR (versioned Pydantic schema) as the only contract between language and sound engines.
- Standalone runtime (own numpy/scipy DSP): additive, subtractive, FM, noise, granular, Karplus–Strong, sampler;
  reverb, delay, filters, saturation; stereo and up to 16-channel ring panning; WAV + stems. **No MIDI involved.**
- Audio analysis (peak/true-peak, RMS, dynamic range, silence ratio, centroid, flux, onsets, dominant frequencies).
- AI compose loop with provider abstraction (Claude Code CLI / Anthropic / OpenAI / rule-based fallback) that feeds
  compiler diagnostics and audio measurements back for revision.

## Quick start

```bash
git clone https://github.com/RYUTAONO-lab0929/Musica-Script-Language.git
cd Musica-Script-Language
uv sync                                   # Python 3.12, pinned deps
uv run musica check examples/hello.msc
uv run musica render examples/hello.msc -o out/hello.wav --stems out/hello_stems
uv run pytest
```

Requires [uv](https://docs.astral.sh/uv/) and libsndfile (bundled with the `soundfile` wheel on macOS).
`musica check` prints nothing and exits 0 when the file has no diagnostics.

The UI (optional) needs Node.js 22 or newer and pnpm; see [ui/README.md](ui/README.md):

```bash
uv run musica serve                       # local API on http://127.0.0.1:8765
cd ui && pnpm install && pnpm dev         # Studio on http://127.0.0.1:3000
```

## A taste of the language

```
piece "Hello, MusicaScript" {
  tempo 90
  tuning edo(12, a4: 440hz)
  let theme = seq [C4:1b, E4:1b, G4:1b, A4+50c:2b, rest:1b]

  instrument bell = synth.additive(partials: [1, 0.5, 0.25, 0.12], release: 600ms)
  instrument air  = synth.noise(color: "pink")
  bus hall = fx.reverb(size: 0.7, mix: 0.3)

  part melody on bell -> hall {
    at 0b: theme vel 0.7
    at 6b: transpose(theme, 7st)
    pan: curve(0s: -0.5, 8s: 0.5)
  }
  part wind on air {
    at 0s: tone 10s                                   // a sound, not a note
    gain: curve(0s: -60dB, 4s: -24dB, 10s: -60dB)
  }
}
```

## CLI

| Command | Purpose |
|---|---|
| `musica check FILE [--json]` | parse + type-check; JSON diagnostics for agents |
| `musica compile FILE [-o ir.json]` | emit Music IR |
| `musica render FILE -o out.wav [--stems DIR] [--report r.json]` | render with the standalone runtime |
| `musica export FILE [--format midi,musicxml,mei,pdf,report] -o DIR` | symbolic exports + provenance report (electronic pieces skip score/MIDI with a reason; PDF only via an installed MuseScore/LilyPond) |
| `musica analyze out.wav [--v2] [--png spec.png]` | measure rendered audio (`--v2` adds BS.1770 loudness/LRA and structure; `--png` writes a spectrogram) |
| `musica fmt FILE [-w]` | format source |
| `musica compose "PROMPT" -o DIR [--provider claude-code]` | natural language → MusicaScript → WAV |
| `musica repair FILE -o DIR [--provider claude-code]` | AI fixes a draft that does not compile → WAV |
| `musica compose-team "PROMPT" -o DIR [--profile ID]` | multi-role AI agent (historian … critic) → MusicaScript → WAV |
| `musica validate FILE --ruleset NAME [--json]` | check `.msc` or `.ir.json` against a theory ruleset |
| `musica schema [-o FILE]` | print or write the Music IR JSON Schema |
| `musica profiles list\|show\|validate` | composer / period / culture knowledge profiles |
| `musica assets scan\|list\|show\|analyze\|search\|vocabulary` | local asset registry (read-only scan of allow-listed roots) |
| `musica plugins params\|discover` | VST3/AU plugin runtime (local only) |
| `musica corpus index\|query\|show\|stats` | local index over external corpora (read-only) |
| `musica ref list\|show\|new\|add-item\|build\|export-obsidian` | reference dossiers |
| `musica serve [--allow-provider P] [--allow-origin ORIGIN]` | local HTTP API for the UI (loopback only) |

`musica --help` and `musica COMMAND --help` list every option.

**AI providers and cost.** `compose` and `repair` default to `--provider auto`, which never uses a paid
API: it picks `claude-code` (the local `claude` CLI, counted against your own Claude plan) when it is
installed, and otherwise the non-AI `rule-based` fallback. The paid APIs `anthropic` and `openai` (billed
to `ANTHROPIC_API_KEY` / `OPENAI_API_KEY`) run only when you name them, e.g. `--provider anthropic`; if a
key is set but `auto` leaves it unused, one line on stderr says so. `compose-team` defaults to the
non-AI `scripted-fake` dry run. The HTTP server never accepts `auto`, and enables an AI provider only
when started with `musica serve --allow-provider NAME`.

## Documentation

[User guide](docs/USER_GUIDE.md) · [Product spec](docs/PRODUCT_SPEC.md) · [Architecture](docs/ARCHITECTURE.md) · [Language](docs/LANGUAGE_SPEC.md) ·
[Music IR](docs/MUSIC_IR_SPEC.md) · [Research log](docs/RESEARCH.md) · [Roadmap](docs/ROADMAP.md) ·
[Definition of Done](docs/DEFINITION_OF_DONE.md) · [Security](docs/SECURITY.md) · [Data provenance](docs/DATA_PROVENANCE.md) · [ADRs](docs/adr/)

## License

MIT for this repository's code. Commercial instruments, effects and sample libraries used locally are never
redistributed here.
