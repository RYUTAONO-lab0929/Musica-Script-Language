# Evidence: DoD 24 security review

The number in the file name is the Definition of Done row, not an issue number.

Status on 2026-12-09: the review is done, and every finding it raised is fixed and merged, except the items listed
under "Still open". This file only summarises merged PRs and closed issues on GitHub; the issues and PRs hold the
details, the reproductions and the review comments.

## Scope

A security review of `main` at commit `3654c2b` (the "DoD-24 security review"). Each finding became an issue with a
`SEC-*` id. Reviews of the fix PRs found further items, which became follow-up issues. These are listed too.

## Findings from the review

| Issue | Severity | Finding | Fixed by |
|---|---|---|---|
| #187 SEC-H1 | high | IR track ids had no pattern: an id such as `../../x`, or an absolute id, wrote stems outside the job directory (via `POST /render {ir}`, `musica render x.ir.json --stems`, plugin renders) | PR #195 |
| #188 SEC-M1 | medium | Hand-written IR skipped the compiler's duration and event limits, so render memory had no bound | PR #199 |
| #189 SEC-M2 | medium | LilyPond / MuseScore ran unconfined, with the full environment and the real HOME | PR #200 |
| #190 SEC-M3 | medium | The plugin sandbox is write containment, not a boundary against malicious plugins; the docs implied more | PR #206 (documented in ADR-0005 and docs/SECURITY.md; deny list tightened) |
| #191 SEC-M4 | medium | starlette 0.46.2 was affected by CVE-2025-62727 (Range header DoS on `FileResponse`) | PR #201 (FastAPI 0.120.1 / starlette 0.49.3) |
| #192 SEC-L | low | L1 CORS accepted localhost on any port; L2 the `claude-code` provider inherited the cwd and full env; L3 corpus/MEI XML did not reject DTDs or entities; L4 large decompressed XML; L5 the corpus index opened read-write; L6 `.gitignore` gaps; L7 GitHub Actions not pinned by SHA; L8–L10 PATH lookup, symlinked PDF read, relative PATH entries; N1/N2 from the PR #214 review | PR #214 (L3–L7), PR #219 (L1, L2, N1, N2), PR #221 (L8–L10) |

## Follow-ups found while reviewing the fixes

| Issue | Finding | Fixed by |
|---|---|---|
| #193 | MPE: a lone microtonal note bent channel 1 (the zone master) | PR #203 |
| #198 | IR id follow-ups: case-only duplicates, Windows reserved names, `-o -`, 422 echoing input | PR #204 |
| #205 | `plan_midi`: same-frame voice stealing left hanging notes; 12-EDO notes on the MPE master channel | PR #209 |
| #207 | 422 responses echoed the request body; `-` as an output path on other CLI options | PR #213 |
| #210 | MuseScore 4 could hang after writing the PDF inside the confined profile | PR #215 |
| #212 | MPE packed/spread channel plans; worker `dropped_notes` not validated | PR #216 |
| #217 | `-` for `schema` / `export -o`; validator messages repeated shortened values | PR #220 |
| #218 | Engraver: `killpg` after reap, unbounded log, settle assumption | PR #221 |
| #222 | `invalid Music IR` on the CLI printed raw pydantic errors with `input_value` | PR #224 |
| #223 | Executable-path follow-ups: absolute PATH for the claude CLI env, direct `nlink` test, API `claude` lookup | PR #227 |
| #230 | Dossier UI/API follow-ups: NC/ND warning style, defensive anti-copy downgrade, `/dossiers` bounds, symlinked dossier files | PR #232 |
| #202 tasks 1 and 2 | starlette 1.x advisories: a test that fails if the API uses the affected features, and `LocalRequestGuard` refuses malformed Host values | PR #233 |

## Still open

| Issue | What | State |
|---|---|---|
| #202 task 3 | Upgrade to starlette >= 1.3.1. No FastAPI release allows it without adding a new dependency, so the upgrade is deferred to a decision at the v1.0.0 release (#33). The issue records the current exposure as none, and the PR #233 scan test keeps it that way | deferred |
| #211 | Plugin sandbox with licensed plugins: the cold-open hang under the temp HOME, the untested securityd deny, and a positive control for the confinement probe | in progress |

## Assessment for DoD 24

No high or medium finding is open. The open items are a deferred dependency upgrade with no current exposure
(#202 task 3) and a hardening follow-up for licensed plugins (#211). PRODUCT_SPEC §15 asks for "no serious security problems".
DoD 24 counts as done for the review and its fixes. #211 and #202 task 3 should be settled before the release (#33).
