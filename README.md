# MusicaScript Language

**MusicaScript** is an AI-native music programming language and composition system. It lets people and
AI agents program musical thought, compositional principles, tuning, sound design and space — and
render the result to real audio without depending on MIDI or any particular DAW.

> Status: **v0.1 vertical slice** (pre-release). Text → AST → Music IR → audio works end-to-end with the
> built-in DSP runtime. Theory engine, composer profiles, plugin/Ableton runtimes and UI are in progress —
> see [ROADMAP](docs/ROADMAP.md) and the GitHub Issues.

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
| `musica analyze out.wav` | measure rendered audio |
| `musica fmt FILE [-w]` | format source |
| `musica compose "PROMPT" -o DIR [--provider claude-code]` | natural language → MusicaScript → WAV |
| `musica repair FILE -o DIR [--provider claude-code]` | AI fixes a draft that does not compile → WAV |

## Documentation

[Product spec](docs/PRODUCT_SPEC.md) · [Architecture](docs/ARCHITECTURE.md) · [Language](docs/LANGUAGE_SPEC.md) ·
[Music IR](docs/MUSIC_IR_SPEC.md) · [Research log](docs/RESEARCH.md) · [Roadmap](docs/ROADMAP.md) ·
[Definition of Done](docs/DEFINITION_OF_DONE.md) · [Security](docs/SECURITY.md) · [Data provenance](docs/DATA_PROVENANCE.md) · [ADRs](docs/adr/)

## License

MIT for this repository's code. Commercial instruments, effects and sample libraries used locally are never
redistributed here.
