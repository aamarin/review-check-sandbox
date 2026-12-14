---
status: accepted
diagram: data-flow
governs: design-method
---

# A fix commit names the rule it corrects

## Decision

Every commit that fixes a finding carries a `Corrects` trailer naming the rule
it changes. A rule is one thing the code accepts, refuses, or guarantees, such
as the worktree guard's handling of `git notes` writes. When the fix handles
only some of the forms or cases the finding named, the commit also carries one
`Left-open` trailer for each case it didn't handle. An unfixed security case
is the exception. A pushed commit is public, so the agent tells the maintainer
and keeps it in the handoff instead.

```
fix(guard): refuse a git notes write through an alias (#1128)

The guard matched `git notes add` and missed the same write through a
git alias.

Corrects: guard/notes-write
Left-open: the same refusal in the `doctor` report
```

Before making a correction, the agent counts the earlier ones from the
branch history between its merge base and `HEAD`. Step 4 of the
`resolving-engineering-findings` skill defines the count and lists what it
includes, so this record doesn't restate it. If the count
reaches two, the agent reassesses the approach before making a third (M2). The
commit that records the reassessment carries a `Reassessed` trailer, and the
count restarts from it, with that commit as the first correction after it. If
git can't find the merge base, the count has not run, and the agent doesn't
treat it as zero. A shallow clone is the same case. It can drop an earlier
correction while every command still succeeds, so the agent checks for one
first and fetches the full history before it counts. The count covers every
session and every review group, because each of them reads the same branch
history.

A branch that adopted the method partway has fix commits from before its
first `Corrects` trailer. The agent lists those commits from git, reads them,
counts each one that corrected the rule, and records the result as a
`Counted: <rule> <sha>` trailer on its fix commit, or `Counted: <rule> none`.
A later count reads that trailer instead of judging the same commits again.
Nothing new stores them, since the commits and their messages are already in
the branch history.

## Boundary

```mermaid
flowchart LR
  subgraph fixer["Agent fixing a finding"]
    F1["names the rule in a Corrects trailer"]
    F2["names each case it skipped in a Left-open trailer"]
  end
  subgraph branch["Branch history"]
    G["fix commits with trailers"]
  end
  subgraph later["Later session or review group"]
    L1["counts Corrects for the rule"]
    L2["reassesses at the second correction"]
  end
  F1 -->|"commits"| G
  F2 -->|"commits"| G
  G -.->|"read with git log"| L1
  L1 --> L2
  later -.-x|"infers the rule from the diff"| G
```

A solid arrow is a write, and a dotted arrow is a read made later. The crossed
edge is the refused one. A later session doesn't work out which rule a fix
corrected by reading its diff. It reads the trailer the fixer wrote.

## Context

#873's M2 asks the agent to reassess after a second correction to the same
rule. #1167 requires that count to hold across sessions and review groups. #873
chose a countable trigger so that two runs can't disagree on whether it fired.

Currently, nothing durable records which rule a fix corrected. The disposition
table goes to the user in chat and isn't kept. The handoff is rewritten each
session and holds only what its writer chose to carry. A commit message names
the finding in free text, and two fixes to one rule rarely use the same words.
This means a restarted session, or the code group reading the security group's
fixes, can't count corrections. In #1128, the worktree guard was corrected one
command form at a time, and those fixes didn't resolve the limit of the
matching approach.

#1167 assumed the method could work with no storage contract. This record is
where that assumption fails, though only partly. No new store is needed, but
the commits do need a fixed place to name the rule.

## Direct baseline

Leave the history where it is. The agent reads the branch's commit messages and
the latest handoff, and judges whether two earlier fixes touched the same rule.
That adds nothing. However, the judgment changes with the reader. The #873
evaluation picked a countable trigger for that reason. In both of #1088's
second-cycle cases, patching one instance at a time didn't converge, and the
approach was replaced only after 8 - 12 runs.

## Owns truth

The agent that makes a fix names the rule it corrected, and git keeps the name
on the branch.

A later reader shouldn't work it out instead. Which rule a fix corrected is a
judgment the fixer makes with the finding in front of it, and the diff alone
doesn't show it. One fix can change three files for one rule, and two fixes to
one file can correct different rules. If a later session re-derives the rule,
it can arrive at a different count than the session that made the fix.

## Considered

- **A line in `session-summary.md`.** We didn't choose this because the handoff
  is rewritten every session, and a review group reading the branch doesn't
  read another session's handoff.
- **A ledger file in the spec folder.** We didn't choose this because it's a
  new store, and #1159 owns durable finding records. A second store now would
  compete with that design.
- **A `wfctl` command that records each correction and refuses a third.** We
  didn't choose this because the maintainer ruled out a new gate for this batch.
- **A plain sentence in the commit body.** We didn't choose this because a
  sentence can't be counted reliably. A trailer can be, and `git
  interpret-trailers` and `git log` already parse it.

## Consequences

- A rule name is only as stable as the agents choosing it. If two fixes give
  one rule two names, the count misses. To reduce this risk, the method tells
  the agent to reuse a name already in the branch's history before choosing a
  new one, and reviewers check a fix commit's trailer against the finding.
- `a-rule-is-expressed-as-a-check` says a rule whose violation shows in an
  artifact the work already produces should become a check. A third
  `Corrects` for one rule with no reassessment shows in the branch history, so
  the rule qualifies. The check isn't built in this change, because the
  maintainer ruled out new gates for this batch. It's filed as a follow-up for
  the maintainer to schedule.
- #1159 can read the trailers as one source when it builds durable finding
  records, without this change deciding that design.
- Counting a commit from before the trailers is a judgment, so two sessions
  can disagree about one. The fix commit's `Counted` trailer records the first
  judgment for later counts, and a reassessment of the rule restarts the count
  after those commits. A commit made after the branch adopted the method always carries
  its trailer, so the judgment never applies to it.
- The count reads one line per commit, so two corrections squashed or amended
  into one commit count once. The method tells the agent to keep each
  correction in its own commit.

## Log

- 2026-12-13  proposed    — #1167, giving M2's count a place that lasts across sessions
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — the count restarts at a Reassessed trailer and fails rather than reading zero without a merge base (plan review PR-004, PR-017)
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — an unfixed security case stays out of commit messages and trailers (security review on #1167)
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — a shallow clone means the count has not run, and fix commits from before a branch's first trailer are counted from git history (maintainer review of #1174)
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — the adoption judgment is a `Counted` trailer that later counts read, not a sentence in the body (code review of #1174, run 005)
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — the count includes `Counted` commits and the reassessing commit, as the core defines it (code review of #1174, run 006)
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — the count points at the core skill's definition instead of restating it (code review of #1174, run 008)
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
