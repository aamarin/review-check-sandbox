---
status: accepted
diagram: data-flow
governs: evidence-and-derivation
---

# Walkthrough evidence goes stale when the code changes

## Decision

`wfctl pre-open` reports a walkthrough as stale when the code changed after the walkthrough ran. It reads each `Case evidence` row in the test plan that names the commit it ran at (`ran at <commit>`). The row is stale when the code at that commit differs from the code at HEAD in any file outside `tests/`, `docs/`, and `changes/`, merges from `main` included. It's also stale when that commit isn't in the branch's history, such as after a rebase.

It also reports each walkthrough case in the plan that no row says `ran at`. The report stays until the walkthrough runs, or until the obligations it shows are `accepted risk` or `withdrawn`. A row that names `Decides: <who>` needs that person, so under auto-approve it goes in the PR body. Any other is the agent's to fix.

The check is named `stale-walkthrough`. The agent runs or reruns each walkthrough it can. If it can't, it rewrites the row to say what stays unverified, why, what follows from that, and who decides, and the PR body names it.

Unit test rows (`passes at`) and review rows (`read at`) aren't checked. The full verify reruns every test at HEAD, and the review check already covers every commit after a review.

## Boundary

```mermaid
flowchart LR
  subgraph agent ["agent"]
    run["runs the walkthrough"]
    row["writes the row: ran at a1b2c3d"]
  end
  subgraph files ["repository"]
    tp[("test-plan.md")]
    git[("branch history")]
  end
  subgraph wf ["wfctl pre-open"]
    diff["compares code at a1b2c3d with HEAD"]
    out["current, or stale with the commits that changed code"]
  end
  run --> row
  row -.-> tp
  tp -.-> diff
  git -.-> diff
  diff --> out
  agent --x|"the walkthrough still holds"| out
```

Dotted edges are files read later, and solid edges are steps that wait on each other. The red edge is what wfctl never accepts: the agent's statement that a walkthrough run on older code still holds.

## Context

In #1276, the PR reported that the live two-worktree approval steps ran on earlier code. The full suite passed, and the PR claimed to close the issue. Nothing asked for the walkthrough to run again, so the closing claim rested on evidence from code that no longer existed.

The test plan's `Case evidence` rows already name the commit each walkthrough ran at. Currently, nothing compares that commit with later ones.

## Direct baseline

The pre-open skill tells the agent to compare each walkthrough's commit with HEAD and rerun the ones that are out of date. No code changes.

## Owns truth

wfctl checks whether the code changed since a walkthrough ran. The agent shouldn't answer, since it would be judging its own evidence, and #1276 showed it can disclose the gap without acting on it. The row's commit is the agent's claim, and whether the code changed since then is a fact git can show.

The agent decides how to rerun the walkthrough. The maintainer decides whether a walkthrough that can't be rerun still counts.

## Considered

- **The direct baseline above.** We didn't choose it because #1276 already disclosed the gap in prose, and nothing acted on it.
- **Mark a row stale only when a later commit changes the files the walkthrough exercised.** The maintainer chose against this on 2026-12-18. We didn't choose it because a row names no files, and a walkthrough exercises the installed tool as a whole.
- **Also check unit test rows.** We didn't choose it because the full verify already reruns every test at HEAD, so a stale `passes at` changes nothing.

## Consequences

A commit that changes only tests, docs, or release notes leaves every walkthrough current. A change under `wfctl/agents/` counts as code, since the skills are what a walkthrough exercises.

A merge from `main` that changes code makes every walkthrough stale, even when the change looks unrelated. The maintainer accepted that cost for a simpler rule.

## Log

- 2026-12-18  proposed    — #1278 narrowed to a plan-time coverage check and a stale walkthrough check (maintainer, chat)
- 2026-12-18  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-19  amended     — #1278: a walkthrough nobody ran stays listed until it runs or a person accepts the risk (maintainer, independent acceptance review)
- 2026-12-19  accepted    — by the agent under auto-approve, with no person asked
