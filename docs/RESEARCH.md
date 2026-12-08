# Research log

Rule: every factual claim here is either (a) measured on this machine, with date, or (b) a statement
to be verified against a primary source when the related issue is worked on — marked **[verify]**.
No invented sources. Composer-specific sources live with each profile in `knowledge/` and in
`docs/DATA_PROVENANCE.md`.

## 1. Local environment inspection (2026-12-08, measured)

| Item | Result |
|---|---|
| Hardware / OS | arm64 (Apple Silicon), macOS 26.6 |
| Python | 3.11, 3.12, 3.14 present; project pinned to 3.12 via uv 0.9.22 |
| Node | v25.9.0, npm 11.12, pnpm 11.12 |
| ffmpeg | 8.0.1 present |
| SuperCollider (`sclang`/`scsynth`) | **not installed** |
| Csound | **not installed** |
| Ableton | `Ableton Live 12 Suite.app` present |
| Max | `Max.app` present |
| Native Instruments | `Native Access.app`, `Native Instruments/` present; VST3: Kontakt, Kontakt 7, Kontakt 8, Massive, Massive X, Reaktor 6 |
| Arturia | `/Applications/Arturia` present (product list to be enumerated by the Asset Registry) |
| Output | `Portal.vst3` present |
| Valhalla | `ValhallaShimmer`, `ValhallaSupermassive`, `ValhallaVintageVerb` (VST3) |
| Plugin counts | 186 VST3, 420 AU components in `/Library/Audio/Plug-Ins` |
| LLM access | No `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` in env. `claude` CLI installed, but headless calls returned **401 "OAuth access token has been revoked"** → user must re-login. |

## 2. Technology decisions so far

| Area | Choice | Reason |
|---|---|---|
| Parser | Lark (LALR, contextual lexer) | pure Python, formal EBNF grammar file, good error objects; MIT **[verify license file]** |
| IR | Pydantic v2 | strict schemas, JSON Schema export, fast validation |
| Standard runtime | own numpy/scipy DSP | no install burden, runs in CI, deterministic with seeds; SuperCollider/Csound not installed locally (ADR-0002) |
| Plugin hosting | Spotify Pedalboard (candidate) | can load VST3/AU in Python **[verify Apple Silicon wheel, AU support, GPL-3.0 implications for distribution]** |
| LLM | provider abstraction | Claude Code CLI (user's own login), Anthropic API, OpenAI API, deterministic rule-based fallback |

## 3. Open research items (each has an Issue)

- Ableton control surface options: Live Object Model via Max for Live, OSC bridges, MCP servers (LivePilot / Producer Pal) **[verify current versions & capabilities]**.
- music21 corpus licensing for Bach chorales; MEI/Humdrum sources for Machaut **[verify]**.
- CompMusic / Dunya data access terms for Hindustani/Carnatic material **[verify]**.
- CLAP audio-text embeddings for the asset search: model license and Apple Silicon performance **[verify]**.
- Essentia vs librosa for sample analysis (license: Essentia AGPL-3.0 **[verify]**, librosa ISC **[verify]**).
