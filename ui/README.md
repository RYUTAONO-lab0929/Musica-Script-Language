# MusicaScript Studio (UI)

Local composition app (Nuxt 3 + Vue + TypeScript, client-rendered) for the loopback-only API
in `src/musicascript/api` (#28). The browser calls the API directly (no proxy), so the API's
loopback / Host / Origin / `Sec-Fetch-Site` checks remain the only gate.

Its only server code is a Nitro plugin (`server/plugins/csp.ts`) that adds a
`Content-Security-Policy` header to the page as defence in depth: scripts and styles from the page's
own origin (plus Nuxt's inline bootstrap script, by hash), and `connect-src` / `media-src` limited to
the API origin from `NUXT_PUBLIC_API_BASE` (or the loopback defaults when it is unset or not a plain
http(s) URL; a warning is logged). The header is sent **only by the production Node server**
(`node .output/server/index.mjs` after `pnpm build`), not by `pnpm dev` (`nuxt dev`) and not by a
static `nuxt generate` build; serve those behind a server that sets its own CSP if you need one.

```bash
uv run musica serve            # API on http://127.0.0.1:8765 (from the repository root)
cd ui && pnpm install
pnpm dev                       # http://127.0.0.1:3000
```

Open the UI on `127.0.0.1` (talks to `127.0.0.1:8765`) or on `localhost` (talks to
`localhost:8765`): page and API must be the same *site*, because the API refuses
`Sec-Fetch-Site: cross-site`. Override the address with `NUXT_PUBLIC_API_BASE`.
The API only accepts browser requests from the UI on port 3000 (`http://127.0.0.1:3000` and
`http://localhost:3000`). If you serve the UI on another port, allow that exact origin on the
API side: `uv run musica serve --allow-origin http://127.0.0.1:4000` (loopback hosts only).

## Screens

| Panel | Backend |
|---|---|
| Composition parameters: instruction, provider, max iterations, sample rate | `GET /diagnostics`, `POST /compose`, `GET /jobs/{id}` (polling) |
| Job: status, progress, cancel, and the renderer's warnings for a render job (e.g. voices left out above the Nyquist frequency) | `GET /jobs/{id}` (`result.render.warnings`) |
| Compose with a reference dossier (optional id, validated as `dos-` + 16 hex digits; known ids are suggested) and, for such a job, the cited dossier items (title, source, licence flags, link; non-commercial and no-derivatives are shown as warnings in plain words) and the anti-copy result: status (`checked` / `partial` / `not_measured` / `not_checked`; only an unflagged `checked` is a pass, and a `checked` whose payload lists skipped items, truncation, unmeasured tracks, tracks over the track cap or an unchecked reference is shown as incomplete with that reason), flagged items with their measured overlap, items not checked and why, truncation, and the job's warnings. All of it is shown as plain text; the thresholds are engineering choices, not legal guarantees | `GET /dossiers`, `GET /dossiers/{id}`, `POST /compose` (`dossier`), `GET /jobs/{id}` (`result.dossier`, `result.anti_copy`, `result.warnings`) |
| MusicaScript editor: diagnostics with line:col while typing, format, render (Ctrl/⌘+Enter) | `POST /check`, `POST /format`, `POST /render` |
| Audio preview + mix measurements + stems | `files.mix`, `analysis_summary`, `files.stems` |
| Timeline of the Music IR: notes (log-frequency per track), synth gestures, audio events, track and bus control curves (same interpolation as the standalone renderer); clicking an event selects its source line | `files.ir` (`piece.ir.json`) |
| Spectrogram (log bands, dBFS) | `POST /analyze` |
| Project history (sidebar: latest 20) | `GET /jobs` |

Further screens are selected from the navigation bar and addressed by the URL hash
(`#/library/composer.bach`), so the page stays one client-rendered document under the same CSP.
The Studio stays mounted while another screen is shown.

| Screen | Backend |
|---|---|
| Composer library: each profile's claims by dimension, every cited source (title, authors, licence / terms, access date, stored-in-repo), the committed measured data its claims cite (`derived/*.json`, with generator, input corpus and method limits), and evidence reports (`docs/evidence/*.md`, plain text) | `GET /profiles`, `GET /profiles/{id}`, `GET /evidence`, `GET /evidence/{id}` |
| Music history explorer: profiles on a time axis from their own `scope.period` (nothing inferred; undated work groups are listed separately), filter by kind and style/culture tag | `GET /profiles` |
| Audio asset browser: search the local registry; stable ids and public metadata only, never paths | `GET /assets`, `GET /assets/{id}`, `GET /diagnostics/system` (kinds) |
| Composition analysis: measurements of a finished job's mix or a stem, the render report, and each compose-loop iteration | `GET /jobs`, `GET /jobs/{id}`, `POST /analyze` |
| Rendering settings: render / compose sample rate (shared with the Studio) and the limits the server enforces | `GET /diagnostics` |
| Project history: all jobs with status / kind filters and paging; open in the Studio or in Analysis | `GET /jobs` |
| System diagnostics: versions, runtimes, plugin hosts, tools (PDF engraver, `claude`), dependencies, asset registry, profile validation, job storage and free disk | `GET /diagnostics`, `GET /diagnostics/system` |

Evidence reports are read from `docs/evidence/` only when the API runs from a source checkout
(they are not part of the installed package).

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
rendering), re-renders and verifies the new job used the edited source. Another test fails one
`/check` at the network level and checks that rendering retries it (#134). Another renders a
pitch above the Nyquist frequency and checks that the job panel lists the render warnings the API
reports for that job (`result.render.warnings`, #149; any text, not specific wording). `e2e/views.spec.ts` has
one test per further screen; global setup scans two generated sine WAVs into the temporary home's
asset registry for the asset browser, and the tests check that no page shows the home path. Every
test fails on a Content-Security-Policy violation. Set
`E2E_SCREENSHOT_DIR` to keep screenshots outside the repository; ports via `E2E_API_PORT`
(8766) and `E2E_UI_PORT` (3123).
