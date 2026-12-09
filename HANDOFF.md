# HANDOFF

_Last updated: 2026-12-09 by the orchestrator (Claude Code session, /loop 5m)._

## Merged so far
- PR #34: bootstrap + vertical slice (#1, #2, #3, #8) incl. review fixes.
- PR #35: local asset registry (#20).
- PR #36: Ableton integration design notes (#24) — Live verification still pending.
- PR #38: Music IR JSON schema, fixtures, migration registry, CI drift check (#4).
- PR #39: real LLM compose via `claude-code` provider (#9).
- PR #37: theory engine core (#12). Follow-ups in #41.
- PR #45: composer knowledge profiles framework (#16).
- PR #42: FastAPI backend, localhost only (#28). Follow-up #44 (persistent job history).
- PR #43: continuous parameter control (#10); IR schema 0.2.0 with 0.1.0 migration.
- PR #46: plugin runtime (#23): system AU via isolated worker (sandbox-exec, allow-listed env, timeouts, fallback). Follow-up #48 (API worker support, VST3 validation, sandbox-exec deprecation).
- PR #47 + #54: IMSLP metadata collector (robots-compliant, external SSD only; #54 avoids MediaWiki's extension-guard redirect). Follow-up #52.
- PR #50: common-practice chorale ruleset + roman-numeral analysis (#13). Off-grid notes are never rounded.
- PR #51: spatial audio (#11): IR 0.3.0 speakers (stereo, ring8), 2-D VBAP, 1/r distance, 30° gap crossfade, plugin tracks spatialized. Follow-up #57.
- PR #53: sample analysis + natural-language asset search (#21), numpy/scipy only (ADR-0006).
- PR #55: post-tonal tools (#14): pcset, serial, modes, isorhythm, tuning intervals. Follow-up #59.
- PR #56: persistent job history (#44): server lock, retention, redaction. Follow-up #61.
- PR #66: Hypothesis property tests (#6) + 4 bug fixes (tempo ramp precision, EDO tie rounding half-up, compiler range diagnostics, non-finite IR floats). Follow-up #68; grammar bugs #60/#63 pinned as strict xfails.
- PR #64: audio material processing F2 (#22): slicing, loop xfade, varispeed, phase-vocoder stretch/pitch; IR 0.4.0.
- PR #65: Machaut + Bach profiles (#17), 13 verified sources, Bach chorale stats from music21 (opt-in `corpus` extra, ADR-0007).
- PR #72: fixed flaky test_one_server_per_home (#69).
- PR #67: job pruning order / `.trash` symlink hardening (#61).
- PR #71: exports (#31): MIDI SMF1 with per-note pitch bend, MusicXML 4.0, MEI 5.0, PDF via engraver, provenance report. Follow-ups #74/#75.
- PR #70: language v0.2 (#7): sections/form, seeded `choose`, pure `def` with depth/step/width/param limits; IR 0.5.0. Follow-up #78.
- PR #76: UI Composition Studio (#29), Nuxt under ui/, CI jobs ui + ui-e2e. Follow-up #81.
- PR #79: Hindustani rag/tal profile (#19): 4 profiles, 5-limit JI model (hypothesis), rāg grammar + tāl checkers, 9 verified sources.
- PR #77: multi-role AI composition agent (#26): role-separated team, capped calls/time/tokens/cost, default scripted-fake provider, registry asset loader restricted to searched ids.
- PR #83: Stockhausen (+ serial, space-and-moment work groups), Takemitsu, Sakamoto (late) profiles (#18); 22 sources verified; pcset/serial tool bindings. All six v1.0.0 profiles now exist.
- PR #84: canon/fugue construction (#15): real/tonal answer, countersubject beam search with shared SearchBudget, episodes, canons; 4-voice exposition passes common_practice.chorale hard rules. Follow-up #85.
- PR #88: fugue episode/sequence and diatonic_shift MIDI-range validation (#85).
- PR #87: audio evaluation v2 (#27): BS.1770-5 loudness/LRA (EBU 3341/3342 test signals within 0.1 LU), spectrogram PNG, self-similarity boundaries, revise-loop stop criteria (min improvement, patience, caps; team exports lowest-deficit version).
- PR #89: grammar fixes #60 (pitchless tone vs next `at`) and #63 (units must touch their number: `1b`, not `1 b`).
- PR #93: API tests independent of host free disk and timing (#74); production 1 GiB guard unchanged.
- PR #94: MS232 for event positions before 0s or non-finite (#91); section pickups that land >= 0s stay valid; TempoMap extends first tempo for beats < 0.

## In flight
- **#48 / DoD 13-14 (PR #242, approved, wording fix pending).**
  - DoD 14 is done: an owned Audio Damage reverb AU (sandbox-safe) rendered through the sandboxed worker. The evidence compares it against a bypass render. Licensed vs. demo mode cannot be observed from the output.
  - DoD 13 is not done: no installed `aumu` instrument is sandbox-safe. The options are a VST3 host path, an App Sandbox helper with the `audio-unit-host` entitlement, or the Komplete SSD. The user was asked whether the earlier FM8 VST3 render can count.
- **#243 (PR #244).** `auto` never picks a paid API; `--provider anthropic` / `--provider openai` is the explicit opt-in. The PR is being updated to change the user guide, then goes to review.
- **#245** (CLI output into a missing parent folder crashes; MS202/MS203 are missing from the spec). It touches `cli.py`, so it starts after #244 merges.
- **Merged since update 25:** #238, #240, #241. Closed: #235, #236. #211 is left with item 2, which is covered by the #242 smoke test (the SecurityServer deny did not break the licensed effects).
- **Incident.** Before the #211 investigation, the orchestrator ran `auval -a` once **outside** the sandbox to list components. This most likely rewrote about 20 small NI effect preference plists in the real `~/Library/Preferences` at 21:41 JST on 2026-12-09. They were not restored, because the earlier content is unknown. The user was told. Rule from now on: never run `auval` or any plugin-loading tool outside `sandbox-exec` with a temp HOME, not even for listing.
- **DoD.** 27 can now be marked done (the user guide is merged). Update the DoD row once #242 merges, because #242 edits the same file. Still open: 13 and 15 (both need the user), plus 29 and 30.

## Obsidian vault (user request, 2026-12-09)
- Obsidian is installed (Homebrew cask). The vault is `MusicaScript-Datasets/MusicaScript-Library` on the external SSD, registered in Obsidian.
- It was generated by `MusicaScript-Datasets/_tools/build_vault.py` (not in the repo): 146 notes covering datasets, composers by era, licences, and a home page. Re-running it is idempotent and only rewrites notes marked `generated: true`.
- #158 turns this into `musica ref export-obsidian`.

## Datasets on the external SSD (never committed)
- `MusicaScript-Datasets/corpora/`: 47 open sources, 7.8 GB, each with licence files and a `MANIFEST.json` entry (DCML x28, Humdrum x6, OpenScore Lieder/StringQuartets, When in Rome, music21 corpus, ASAP, TAVERN, Cantus, SymbTr, Zenodo Hindustani annotations). About 37 are non-commercial (CC BY-NC*). Only derived numbers and citations may enter the repo. Collection was stopped by the user on 2026-12-09.
- IMSLP: robots.txt (2026-11-12) disallows `/wiki/Special:ImagefromIndex`, `/wiki/File:`, `/images/`, `/imglnks/`; no PDFs downloaded. Per-file status for the 19-work trial catalog is in `SSD/IMSLP/_catalog/`.
- Under discussion with the user: a reference-retrieval design (local corpus index + cached, cited web research + user-supplied files) instead of model training.

## Host disk
- ~17 GiB free (2026-12-09); low-disk rules lifted (lockfile installs OK, clean up node_modules after).

## IMSLP dataset (user request)
- Data lives only on the external SSD `MusicaScript-Datasets/IMSLP/` (`imslp_state.sqlite3`); nothing from it goes into git.
- robots.txt disallows `/images/`, `/wiki/File:`, `Special:` etc.; only `/api.php` metadata is collected. File bodies: manual download + `import-file`.
- Collection finished (exit 0): 1,278 works, 24,491 file records, 0 fetch failures, 9 file pages missing on IMSLP, 0 files stored; verify bad=0, integrity_check ok. Command: `uv run python -m musicascript.datasets.imslp --root <SSD>/MusicaScript-Datasets/IMSLP collect --composer "Bach, Johann Sebastian" --composer "Machaut, Guillaume de" --max-works 0`.
- A pre-existing `catalog.sqlite3` from an unknown earlier run sits next to it; left untouched.

## Blocked / needs user
- #24/#25: open Ableton Live 12 with a new, empty Set reserved for MusicaScript tests.
- Optional: update the local `claude` CLI (2.0.37 is old).

## Next
Merge #242 and #244, then #245, then the DoD 27 row. After that, DoD 29 final review and the #33 release. Needs the user: DoD 13 (VST3 FM8 or another route) and DoD 15 (an empty Live 12 Set).

## Notes for the next agent
- Python 3.12 via uv; run `uv sync` first.
- Never load third-party plugins outside a temp HOME and sandbox. A VST3 load once wrote a settings file under ~/Documents, and FM8 VST3 wrote ~/Library/Preferences/com.native-instruments.FM8.plist via cfprefsd (deleted with the user's OK on 2026-12-09; PR #186 denies cfprefsd). The user's plugins are in /Library/Audio/Plug-Ins; Komplete content is on the SSD. Testing with them is allowed, but no licence bypass.
- Grammar does not accept fractions like `9/8` as values; ratio tunings use decimals.
