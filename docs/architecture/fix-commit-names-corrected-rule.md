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

Before making a correction, the agent runs `wfctl corrections <rule>`, which
counts the earlier ones. The command reads the trailers git parses from each
commit the branch adds to the trunk, so a trailer quoted as an example in a
commit body doesn't count. If the count reaches two, the agent reassesses the
approach before making a third (M2). The commit that records the reassessment
carries a `Reassessed` trailer, and the count restarts from it, with that
commit as the first correction after it.

If git can't show the branch's whole history, the command exits 1 and prints
no count, and the agent doesn't treat it as zero. A shallow clone and a clone
with no trunk are both this case, since either can hide an earlier correction
while every git command still succeeds. The command prints the remedy, such as
`git fetch --unshallow`, and the agent runs it and counts again. The count
covers every session and every review group, because each of them reads the
same branch history.

A branch that adopted the method partway has fix commits with no `Corrects`
trailer. The command lists every commit with no trailer, including one merged
in from a side branch, and exits 3. The agent reads each one, and runs the
command again with `--counted` naming each commit that corrected the rule, or
`none`. The fix commit carries the `Counted` lines the command prints, and a
later count reads them instead of judging the same commits again. Those lines
judge only the commits behind that fix commit, so the next count lists a
commit with no trailer made or merged in after it. Each set of lines restates
every commit judged so far, so the newest set is the whole record and the
count reads only that one. A rebase
gives each commit a new id, so if a `Counted` line names a commit the branch
no longer has, the command asks for the judgment again rather than dropping
it. A trunk that shares no commit with the branch gives no count, the same as
a shallow clone. Nothing new
stores them, since the commits and their messages are already in the branch
history.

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
  subgraph wfctl["wfctl corrections"]
    W1["counts the parsed Corrects trailers for the rule"]
  end
  subgraph later["Later session or review group"]
    L1["judges commits with no trailer, once"]
    L2["reassesses at the second correction"]
  end
  F1 -->|"commits"| G
  F2 -->|"commits"| G
  G -.->|"parsed trailers"| W1
  W1 -->|"count, or commits to judge"| later
  L1 -->|"Counted trailer"| G
  W1 --> L2
  later -.-x|"infers the rule from the diff"| G
```

A solid arrow is a write or a result handed on, and a dotted arrow is a read
made later. The crossed edge is the refused one. A later session doesn't work out which rule a fix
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

Previously, the count was a recipe of git commands in the skill, and the
agent ran them and combined their output by hand. The recipe needed eight
corrections on #1167, and the agent running it miscounted twice. Three more
defects came from its use of `git log --grep`, which matches any line of a
message rather than the trailers: a docs commit quoting `Reassessed:` reset the
count, a quoted `Corrects:` counted as a fix, and a fix merged in from a side
branch was left out. Each reassessment added a clause, and the next review
found the next combination.

## Direct baseline

Leave the history where it is. The agent reads the branch's commit messages and
the latest handoff, and judges whether two earlier fixes touched the same rule.
That adds nothing. However, the judgment changes with the reader. The #873
evaluation picked a countable trigger for that reason. In both of #1088's
second-cycle cases, patching one instance at a time didn't converge, and the
approach was replaced only after 8 - 12 runs.

## Owns truth

The agent that makes a fix names the rule it corrected, and git keeps the name
on the branch. wfctl computes the count from those names, since the count is
arithmetic over parsed trailers and an agent repeating it by hand got it
wrong. The agent still judges a commit that has no trailer, because only a
reader of the diff can tell which rule it corrected.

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
  `wfctl corrections` reads and prints the count and refuses nothing, which is
  why it isn't that gate.
- **The git commands in the skill, run by the agent.** This was the first
  version. We replaced it because the recipe used text search where it
  needed parsed trailers, and because nothing tested an agent running it.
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
  after those commits.
- The first count of a rule lists every commit with no trailer. On a long
  branch that is mostly tests and docs, so the agent reads the list once per
  rule, and the `Counted` lines close it. A fix that left its trailer off is
  on the list too, so the judgment can catch it. A `Counted` line judges only
  the commits behind the fix commit that carries it, so a commit with no
  trailer made later, or merged in later from a side branch, is listed at the
  next count. After a reassessment, the same holds for every commit with no
  trailer since it.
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
- 2026-12-14  amended     — `wfctl corrections` computes the count from parsed trailers, approved by the maintainer after findings A - C on PR #1174
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — the count asks for a judgment again after a rebase and refuses a trunk with no commit in common, after code review run 009 on PR #1174
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — a `Counted` line judges only the commits behind it, so a commit with no trailer after a judgment or a reassessment is listed for judgment, after the maintainer's targeted verification of PR #1174
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — each set of `Counted` lines restates every earlier judgment, so a later `none` can't cover a commit a stale judgment counted (code review run 011 on PR #1174)
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
