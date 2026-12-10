# Evidence: DoD 29 independent final review

The number in the file name is the Definition of Done row, not an issue number.

This file only summarises the review and the issues and PRs on GitHub; those hold the details, the reproductions
and the review comments.

## First review (2026-12-10)

The first independent final review found 4 issues. All are closed:

| Issue | Finding (short) | Fixed by |
|---|---|---|
| #248 | Tests: 2 failures outside CI's setup | PR #253 |
| #249 | Docs/state: stale DoD rows 20/25/27, README status line, DEVELOPMENT_STATE evidence | PR #254 |
| #250 | Release packaging: no `musica --version`, sdist shipped agent/state files | PR #257 |
| #251 | Knowledge profiles: claims citing only sources whose full text was not consulted | PR #252 |

Follow-ups to #251: PR #258 (issue #255) and PR #260 (issue #259).

## Re-check (2026-12-10) on `main` at 7dfcf98

- PRODUCT_SPEC §3 principles pass:
  - The import graph shows that `lang` depends only on `ir`, `tuning` and `echo`, and that `runtime` and `ir` do
    not depend on `lang`.
  - The LLM is reached only through `agent/providers.py`, and provider `auto` never picks a paid API.
- All 44 knowledge sources' `consulted` values match docs/DATA_PROVENANCE.md.
- No secrets, `.env` files, keys or real local paths in the tree or in the git history.
- The sdist and wheel contents were checked: they contain no agent or state files.
- Full `pytest` with the `corpus` extra: 3477 passed, 10 skipped, 20 deselected.
- `ruff` and `mypy` are clean (140 files), and all 13 demos validate.
- The installed wheel's `musica --version` prints `0.1.0`.
- CI on `main` is green.

The re-check found documentation-only problems, filed as #261 and fixed by the PR that adds this file.

## Remaining known limitations (not blockers for row 29)

- DoD 13: owned commercial instruments are not verified, because no sandbox-safe AU instrument is installed
  (see [13-14-licensed-plugins.md](13-14-licensed-plugins.md)).
- DoD 15: Ableton Live integration is blocked and needs the user (#24, #25).
