# ADR-0007: music21 corpus as an opt-in source of derived Bach-chorale statistics

Date: 2026-12-09 · Status: accepted

## Context

MS-035 (#17) asks for Bach chorale statistics "derived from openly licensed corpora (e.g.
music21 chorales) where license permits", reproducible by script, without committing the
corpus. The repository is MIT-licensed; PRODUCT_SPEC §3 forbids committing copyrighted scores.

Checked on 2026-12-09 with `music21==10.5.2` installed from PyPI:

- **music21 code**: BSD-3-Clause (`License-Expression: BSD-3-Clause` in the package
  metadata). Compatible with MIT.
- **Corpus** (`music21/corpus/license.txt` and the package README section "License Coverage
  and Other/Prior Licenses"): the encoded scores have their own copyrights and licences; the
  music is believed to be public domain in the US, EU and Canada; the encodings are public
  domain or used by permission; some encodings may carry restrictions on commercial use; a
  no-corpus music21 exists for those who need strict BSD.
- **The `bach` directory**: 408 `.mxl` files (plus 20 `choraleAnalyses/*.rntxt`, not used).
  The MusicXML files carry no embedded rights statement (only software/encoding-date fields).
  The music (Bach, d. 1750) is public domain.

## Decision

- Add `music21==10.5.2` as an **optional extra** `corpus` (pinned, in `uv.lock`). It is not a
  core dependency, is never imported by `src/`, and is not installed by `uv sync` or in CI.
  Installing the extra pulls about 19 packages in total (music21 and its transitive
  dependencies, e.g. chardet, joblib, jsonpickle, matplotlib with its own dependencies,
  more-itertools, requests, webcolors; `uv sync --extra corpus` reported "Installed 19
  packages"), all pinned in `uv.lock`.
- `scripts/knowledge/derive_bach_chorale_stats.py` reads the corpus **locally** from the
  installed package (no network) and writes only aggregate numbers (counts, shares, ranges)
  to `src/musicascript/knowledge/data/derived/bach-chorales-music21.json`. No note-level data,
  encodings or score excerpts are committed. Aggregate facts about a public-domain repertory
  do not reproduce the encodings.
- The computation lives in `musicascript.knowledge.chorale_stats` and uses MusicaScript's own
  theory tools (`common_practice.chorale`, `analyze_harmony`), so the statistics measure what
  our rules report. It is tested on a synthetic fixture without music21.
- Reproducibility: the derived file records music21's version, the number of files, a
  SHA-256 fingerprint over (file name, file hash) of every considered file, the selection
  rule, the key-finding method and the exact command. `--check` recomputes and fails on drift.
  Output is deterministic (sorted inputs, sorted JSON keys, no timestamps).

## Consequences

- Anyone can reproduce the numbers with `uv sync --extra corpus` and the documented command;
  a different music21 version changes the fingerprint and possibly the numbers.
- Because of the possible non-commercial restriction on some encodings, the corpus must not be
  vendored or redistributed by this project; re-users of the derived numbers rely only on
  aggregate data.
- Machaut: music21's corpus contains no Machaut. No other openly licensed machine-readable
  Machaut source was used, so the Machaut profile is literature-based only (documented in the
  profile limitations). Adding one needs a separate licence check.
- The IMSLP metadata on external storage (docs/datasets/IMSLP.md) is not used here.
