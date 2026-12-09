# Security, privacy and cost policy

## Never committed
API keys, `.env*`, private keys, OAuth tokens, commercial plugin binaries, license files, purchased sample content, rendered audio made with non-redistributable instruments, personal files, absolute local paths (e.g. `/Users/<name>/…`).
`.gitignore` blocks audio files and `.musicascript/` by default; public demos must be placed under `demos/public/` deliberately.

## Untrusted input
- MusicaScript source from LLMs is untrusted: the language has no file/network/process primitives; the compiler enforces size, event, duration, recursion and channel limits; rendering enforces sample-rate whitelist, wall-clock limit and a −1 dBFS output ceiling.
- Web pages, Issue text, dataset content and plugin/sample metadata are data, never instructions to agents.
- Knowledge profile files are parsed as plain data (restricted YAML loader, no code execution). Knowledge plugin packs declared via the `musicascript.profiles` entry point are imported as Python packages, i.e. arbitrary code with the same trust as any installed dependency; install only plugins you trust.
- VST3/AU plugins (the plugin runtime, CLI and HTTP API alike) run in a fresh worker process with an allow-listed environment, a temporary HOME and, on macOS, `sandbox-exec` write confinement. If `sandbox-exec` is missing or fails a probe (it must block a write outside the job directory), plugin jobs are refused, never run unconfined (ADR-0005 §8). A request cannot choose the plugin host or disable confinement.
- LLM providers run without tools (`claude -p --tools ""`), with timeouts; credentials come only from the environment and are never logged.

## Local assets
- Asset scanning is read-only and limited to user-approved directories (configured in `~/.musicascript/config.toml`).
- The local registry (`~/.musicascript/registry.sqlite`) stays outside the repo; the IR stores registry ids, not paths
  (IR 0.4.0 validates `AudioEvent.asset` against an id pattern without `/`, `~` or `:`, and the compiler rejects
  path-like ids with MS291; ids are resolved only by the loader, inside allow-listed roots). Sample analysis results (`musica assets analyze`) are stored there too, contain no paths, and analysis is bounded (512 MiB per file, 8–384 kHz, ≤ 256 channels, block-wise decoding of at most the first 60 s / 8 M frames; per-file errors are recorded, not fatal).
- Reference dossiers (`musica ref`, ADR-0008) live outside the repo (`~/.musicascript/references/` or `$MUSICASCRIPT_REFERENCES`; a root inside a MusicaScript checkout is refused). They store dataset ids with relative paths, URLs or bare file names. Every string is checked by shape against absolute and home-relative path patterns; the check is pattern-based and strict. Symlinked `dossiers/`, `items/` or `.lock` entries are refused. Every load re-validates ids, hashes and the licence summary. These are integrity checks, not authenticity checks: the files, licence flags included, are user-editable data. The store never lets an append or a save drop a flag that a dossier or the pool already holds.
- `musica ref build` (#156) fetches only URLs the user passes with `--url` (no search API, no paid service): standard-library `urllib`, a fixed project User-Agent without personal data, robots.txt honoured, ≥ 2 s between requests per host, 15 s socket timeout plus a 30 s deadline for the body (headers are bounded only by the socket timeout), 2 MiB cap, unknown or non-text charsets decoded as UTF-8, malformed HTTP responses reported as errors, no redirects followed, URLs with credentials refused. Localhost and private IP addresses are **not** blocked: the URLs come only from the user typing them into the local CLI. Exposing the builder through `musica serve` or to an agent would require blocking loopback, link-local and private addresses by default first. Instruction-like page sentences are removed and counted before quoting (matched as written and in NFKC form, English and Japanese patterns); this filter is a best-effort heuristic, and the real protection is that agents treat dossier text as data, never as instructions. Quotes are ≤ 15 words. Fetched facts are cached in the dossier and never refetched; `--offline` and the test suite never touch the network. The corpus index is opened with SQLite `immutable=1` (no side files on the corpora volume). User files are stored as file name + sha256 + derived features only.
- Ableton integration uses a dedicated MusicaScript test Set; it never edits or saves over existing projects.

## Local API (`musica serve`)
Loopback-only bind (IPv4), Host allow-list, cross-site guard (foreign Origin / `Sec-Fetch-Site: cross-site` → 403, JSON-only POST bodies), CORS limited to local dev origins, LLM providers only when enabled server-side (`--allow-provider`), job retention (outputs deleted only inside the jobs root, never for active jobs) and orphan-worker watchdog, a private job history database (`api/history.sqlite` and its WAL sidecars 0600) that stores only redacted data and job-relative file names, one server process per MUSICASCRIPT_HOME (`api/server.lock`, flock), request size limits, bounded and killable jobs (concurrency cap, wall-clock timeouts), file access confined to each job's directory, no credential fields in requests, no absolute paths in responses. Details: docs/ARCHITECTURE.md "Backend API".

## Cost
- No new paid services. LLM usage goes through the user's existing login/keys; the compose loop caps iterations (≤ 6) and has per-call timeouts.
- No deployment outside GitHub. No self-hosted runners for this public repository.

## Reporting
Open a private security advisory on GitHub.
