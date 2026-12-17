---
status: superseded
governs: session-continuity
---

# One check releases reports, and the store calls it twice

## Context

`review-report-sync-opt-in.md` lets reports leave the machine only if the trunk allows it and GitHub confirms every push address is private. The store needs that answer at two points. It asks before it copies reports into the state repository, so a refused report never enters a commit. It asks again right before the push, because a commit from an earlier run can already hold reports, and a fetch and a rebase happen in between.

## Verified

- `store_state` in `wfctl/session/_state_store.py` has one push, at the end of `_send`, and it pushes a checked commit rather than a branch.
- `_call_remote` already reads every push address with `git remote get-url --push --all`.
- In a throwaway repository, `git add -A` with exclude pathspecs left out new, changed, and deleted reports and still staged `run.json`.
- In the same repository, `git log --name-only` over the unpushed commits listed a report that a later commit had removed.
- `gh api repos/<owner>/<name> --jq .visibility` answers `private` or `public`, and fails for a repository the user can't read.
- `trunk_security_findings` in `wfctl/_review.py` already refuses every unsafe trunk read that the accepted threat models list.

## Assumed

- GitHub answers within the store's network timeout. If it doesn't, the reports stay local, so a slow answer delays a backup and exposes nothing.

## Direct baseline

Write the conditions inline in `store_state`: one block before the copy, and a second block in `_send` before the push. Each block reads the trunk, parses the addresses, and calls `gh`.

## Decision

One function in a new module, `wfctl/session/_release.py`, answers whether this project's reports can leave, and returns the reason when they can't. The store calls it before the copy and again before the push. The function that asks GitHub is a parameter, so a test supplies an answer without a network call.

The trunk read stays in `_review.py`. `trunk_security_findings` becomes a function that takes the name of the setting, and both settings use it.

Before the push, the store lists the files in the unpushed commits. If any is a report, every one of them has to belong to this project, and the check has to pass. Otherwise it pushes nothing.

## Diagram

```
          baseline                                decision

stable    ┌──────────────┐                        ┌──────────────┐
          │ trunk read   │                        │ trunk read   │
          └──────────────┘                        └──────────────┘
              ▲      ▲                                   ▲ calls
════ evidence → session continuity (R6) ═════════════════╪═══════════
              │      │ calls                       ┌─────┴──────┐
              │      │                             │ _release   │──► gh
              │      │                             │ (new)      │
              │      │                             └────────────┘
              │      │                               ▲        ▲ calls
volatile  ┌───┴──┐ ┌─┴────┐                      ┌───┴──┐ ┌───┴──┐
          │ copy │ │ push │──► gh                │ copy │ │ push │
          └──┬───┘ └──────┘                      └──────┘ └──────┘
             └──► gh
```

The change this absorbs is a new rule for which remotes count as private. In the baseline, that rule changes two blocks, and missing one leaves a way out. In the decision, it changes one function.

## Considered

- **Write the conditions inline, twice.** This is the direct baseline. We didn't choose this because the two copies can drift apart, and this check decides whether a security finding is published.
- **Check only before the push.** We didn't choose this because a refused report would already be in a local commit, and wfctl never rewrites commits, so every later push would be blocked.
- **Check only before the copy.** We didn't choose this because it misses reports in a commit from an earlier run or an older wfctl.
- **Install a `pre-push` hook in the state repository.** This would cover the user's own script too. We didn't choose this because the user owns that repository's hooks, and `git push --no-verify` skips it. It could be added later to narrow the known limit (I9).
- **Put the GitHub lookup in the tracker backend.** We didn't choose this because the state repository isn't the project's tracker, and a project on Jira can keep its state on GitHub.

## Consequences

A store that sends reports makes two GitHub calls. A store with no reports to send makes none, so most runs cost nothing more. If GitHub can't be reached, the rest of the state still goes out unless an unpushed commit holds reports.

## Verification

- A test for each form under `Must keep catching` in `review-report-sync-opt-in.md`, run against a throwaway repository with an upstream.
- A test changes GitHub's answer between the copy and the push, and checks that nothing is pushed.
- A test checks that a store with no reports never calls GitHub.

## Log

- 2026-12-15  proposed  — #1175: the store needs the same answer before the copy and before the push
- 2026-12-15  accepted  — the maintainer accepted the record with the design doc
- 2026-12-15  superseded  — by 1175-reports-join-after-push
