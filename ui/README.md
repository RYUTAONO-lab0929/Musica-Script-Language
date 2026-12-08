# MusicaScript Studio (UI)

Local composition app (Nuxt 3 + Vue + TypeScript, client-rendered) for the loopback-only API
in `src/musicascript/api` (#28). It has no server-side logic of its own: the browser calls the API
directly, so the API's loopback / Host / Origin / `Sec-Fetch-Site` checks remain the only gate.

```bash
uv run musica serve            # API on http://127.0.0.1:8765 (from the repository root)
cd ui && pnpm install
pnpm dev                       # http://127.0.0.1:3000
```

Open the UI on `127.0.0.1` (talks to `127.0.0.1:8765`) or on `localhost` (talks to
`localhost:8765`): page and API must be the same *site*, because the API refuses
`Sec-Fetch-Site: cross-site`. Override the address with `NUXT_PUBLIC_API_BASE`.

## Screens

| Panel | Backend |
|---|---|
| Composition parameters: instruction, provider, max iterations, sample rate | `GET /diagnostics`, `POST /compose`, `GET /jobs/{id}` (polling) |
| MusicaScript editor: diagnostics with line:col while typing, format, render (Ctrl/⌘+Enter) | `POST /check`, `POST /format`, `POST /render` |
| Audio preview + mix measurements + stems | `files.mix`, `analysis_summary`, `files.stems` |
| Timeline of the Music IR: notes (log-frequency per track), synth gestures, audio events, track and bus control curves (same interpolation as the standalone renderer); clicking an event selects its source line | `files.ir` (`piece.ir.json`) |
| Spectrogram (log bands, dBFS) | `POST /analyze` |
| Project history | `GET /jobs` |

Only parameters the API accepts are offered. Composer profile, era, meter, tuning, tempo and
instrumentation have no separate API fields; they go into the instruction text or the source.
LLM providers appear disabled unless the server was started with `--allow-provider`.

## Checks

```bash
pnpm lint && pnpm typecheck && pnpm test   # ESLint, vue-tsc, Vitest (CI job `ui`)
pnpm exec playwright install chromium      # once
pnpm e2e                                   # nuxt build + Playwright (CI job `ui-e2e`)
```

The E2E test starts a real `musica serve` on a temporary `MUSICASCRIPT_HOME` (deleted afterwards)
with LLM key variables removed, composes with the offline rule-based provider, checks that the
`<audio>` element loads the WAV, edits the source (an error shows a located diagnostic and blocks
rendering), re-renders and verifies the new job used the edited source. Set
`E2E_SCREENSHOT_DIR` to keep screenshots outside the repository; ports via `E2E_API_PORT`
(8766) and `E2E_UI_PORT` (3123).
