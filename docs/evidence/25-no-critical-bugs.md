# Evidence: DoD 25 no critical open bugs

The number in the file name is the Definition of Done row, not an issue number.

Date: 2026-12-09. Source: `gh issue list --state open --json number,title,labels`, run after the label fixes in
[28-issue-consistency.md](28-issue-consistency.md).

## Open issues

| Issue | Title (short) | Labels | Critical bug? |
|---|---|---|---|
| #24 | Ableton integration research and ADR | priority:P1, status:blocked, needs-user-action | no: feature, waits for the user's empty Live 12 test Set |
| #25 | Ableton runtime adapter | priority:P1, status:blocked | no: feature, depends on #24 |
| #33 | Release v1.0.0 | priority:P0, status:in-progress | no: the release task itself |
| #48 | Plugin runtime follow-ups | priority:P2 | no: follow-ups (App Sandbox helper, licensed full render) |
| #202 | Track starlette 1.x advisories | priority:P2 | no: task 3 (upgrade) deferred, current exposure none (see [24-security-review.md](24-security-review.md)) |
| #211 | Plugin sandbox: verify with licensed plugins | **bug**, priority:P2, status:in-progress | not critical: licensed third-party AUs hang at the cold-open test under the sandbox with a temp HOME. The standalone runtime and the system AU path are not affected |
| #235 | Docs: user guide | documentation, priority:P2 | no |
| #236 | Evidence API: DoD-row reports read as issue numbers | enhancement, priority:P2 | no |

## Counts

- Open issues labelled `bug`: 1 (#211, priority:P2).
- Open issues labelled `priority:P0`: 1 (#33, the release task, not a bug).
- Open issues labelled `priority:P1`: 2 (#24, #25, Ableton features blocked on the user, not bugs).
- Open `bug` issues with priority P0 or P1: **0**.

CI on `main` (python, ui, ui-e2e) was green at `191a5a1`, and the full suite passed on a fresh clone
(see [26-reproducible-install.md](26-reproducible-install.md)).

Update 2026-12-10 (`gh issue list --state open --label bug`): two open `bug` issues, #211 and #248
(test failures outside CI's setup), both priority:P2. Open `bug` issues with priority P0 or P1: still **0**.

Update 2026-12-10, later the same day (`gh issue list --state open --label bug`): #248 was closed by PR #253. The
only open `bug` issue is #211 (priority:P2). Open `bug` issues with priority P0 or P1: **0**.

## Assessment

No critical open bug. #211 is a known limitation for licensed commercial plugins. It is tied to DoD 13, which stays
"not done". DoD 14 is done (PR #242).

Corrected 2026-12-10: the assessment used to say #211 "is tied to DoD 13/14, which stay 'not done'". DoD 14 is
done, so only DoD 13 stays not done (#261).
