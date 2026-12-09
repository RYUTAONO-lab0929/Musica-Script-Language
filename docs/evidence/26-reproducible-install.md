# Evidence: DoD 26 reproducible install

The number in the file name is the Definition of Done row, not an issue number.

Date: 2026-12-09. A fresh `git clone` of `main` at `8c66412` into an empty temporary folder, following only the
README Quick start and `ui/README.md`. Nothing from an existing checkout or virtual environment was reused (uv and
pnpm used their normal download caches). The clone, its `.venv`, `ui/node_modules`, `ui/.output` and the temporary
`MUSICASCRIPT_HOME` were deleted afterwards. `main` moved to `191a5a1` (PR #232, dossier follow-ups) during the
check; it changed no install step, and CI on it is green.

Machine: macOS 26.6, arm64 (Apple Silicon). Tools: uv 0.9.22, Python 3.12.12 (installed by `uv sync`),
Node.js v25.9.0, pnpm 11.12.0.

| Step | Command (as documented) | Result |
|---|---|---|
| 1 | `git clone https://github.com/RYUTAONO-lab0929/Musica-Script-Language.git` | pass |
| 2 | `uv sync` | pass (exit 0; locked dependencies, e.g. starlette 0.49.3, uvicorn 0.34.2, soundfile 0.13.1) |
| 3 | `uv run musica check examples/hello.msc` | pass (exit 0, no output: no diagnostics) |
| 4 | `uv run musica render examples/hello.msc -o out/hello.wav --stems out/hello_stems` | pass (exit 0; wrote `out/hello.wav`, `out/hello_stems/melody.wav`, `out/hello_stems/wind.wav`; printed the analysis report, channel RMS -19.05 / -17.68 dBFS) |
| 5 | `uv run pytest` | pass: 3323 passed, 1 skipped, 20 deselected (opt-in `local_only` tests), 1 warning, in 236 s |
| 6 | `uv run musica serve` (smoke: `GET /health` with a temporary `MUSICASCRIPT_HOME` and another port) | pass (`{"status":"ok"}`) |
| 7 | `cd ui && pnpm install` | pass (exit 0; `postinstall` ran `nuxt prepare`. Run once with `--frozen-lockfile`, then as written: "Already up to date") |
| 8 | `pnpm build` | pass ("Build complete!", `.output/server/index.mjs`) |

Not run: `pnpm dev` (a long-running dev server; the production build in step 8 covers the same code), the
Playwright E2E suite (CI job `ui-e2e` runs it on every PR), and the opt-in `local_only` tests that need the
user's plugins, Ableton Live or the external SSD.

## Doc fixes made with this check

- README: `musica check` prints nothing on success; this is now stated, so a silent exit is not read as a failure.
- README: the UI needs Node.js 22 or newer (`ui/package.json` `engines`) and pnpm; the two start commands are now
  in the README, with a link to `ui/README.md`.

The documented steps otherwise worked exactly as written.
