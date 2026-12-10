# Evidence: DoD 30 GitHub Release v1.0.0

The number in the file name is the Definition of Done row, not an issue number.

- Release: [v1.0.0](https://github.com/RYUTAONO-lab0929/Musica-Script-Language/releases/tag/v1.0.0),
  published 2026-12-10, not a draft and not a pre-release.
- Tag `v1.0.0` points at `302a62a`, the merge of PR #263 (version 1.0.0, CHANGELOG `[1.0.0]`,
  [FINAL_REPORT.md](../FINAL_REPORT.md)).
- CI (python, ui, ui-e2e) passed on PR #263's head and on `main` at `302a62a` before the tag was made.
- PR #263 was reviewed independently: a wheel built from it and installed into a fresh environment
  printed `musica 1.0.0`.
- The release notes are the CHANGELOG `[1.0.0]` section, with "Known limitations" first.
- The user approved releasing with known limitations on 2026-12-10.

## Known limitations shipped in v1.0.0

- DoD 13 (owned commercial instruments) is not done ([13-14-licensed-plugins.md](13-14-licensed-plugins.md); issues #48, #211).
- DoD 15 (Ableton Live integration) is not done and needs the user (issues #24, #25).

So v1.0.0 is released, but the project is not complete: rows 13 and 15 stay open.
