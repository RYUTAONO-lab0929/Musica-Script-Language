# Evidence: DoD 28 Issue consistency

The number in the file name is the Definition of Done row, not an issue number.

Date: 2026-12-09, against GitHub and `main` at `191a5a1` (then `a8d9ab7`).

## Status labels of open issues

Checked each open issue against open PRs, comments and docs/DEFINITION_OF_DONE.md. Changed:

| Issue | Before | After | Why |
|---|---|---|---|
| #107 | status:ready | status:review | PR #234 (item 1, MEI RelaxNG validation) was open; it was merged and #107 closed during this check |
| #211 | status:ready | status:in-progress | being worked on (licensed-plugin sandbox verification) |
| #25 | status:ready | status:blocked | depends on #24, which is blocked on the user |
| #33 | status:ready | status:in-progress | the release-readiness rows (DoD 24–28) are being worked on |

Unchanged and correct: #24 (status:blocked, needs-user-action), #48 and #202 (status:ready: #48's open items are the
App Sandbox helper and a licensed full render; #202 task 3 waits for a decision at the release).
#230 was closed by PR #232, and #107 by PR #234, during this check.

## References

- All 236 issue and PR numbers exist without gaps, and no issue or PR body or comment refers to a number above 236,
  so every issue named as a follow-up exists.
- Every issue number in HANDOFF.md, DEVELOPMENT_STATE.json, docs/ROADMAP.md and docs/DEFINITION_OF_DONE.md exists.
- docs/ROADMAP.md had no status. **Fixed**: a status column per milestone, checked against the MS-xxx issues
  (#1–#33: all closed except #24, #25 and #33).
- docs/DEFINITION_OF_DONE.md rows 8 and 17–19 pointed to #30 as pending; #30 is closed (PR #140), and #196 is closed
  (PR #226). **Fixed** in the table.

## Not changed here (for the orchestrator)

- `DEVELOPMENT_STATE.json` `locks` still lists #196 (PR #226), #223 (PR #227) and #228 as in flight. All three are
  merged or closed. The "In flight" section of HANDOFF.md says the same. Both files belong to the orchestrator loop.
- Closed issues keep their `status:ready` label (for example the SEC-* issues). The label is not removed on close in
  this repository; open issues are what the check covers.

## Assessment

Open issues, labels, ROADMAP and the DoD table match the implementation state after these changes. The two state
files above need the orchestrator's next update. DoD 28 is done.
