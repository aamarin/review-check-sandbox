---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, worktree-guard, agent-host
supersedes: delivery-rounds-follow-branch
---

# Delivery rounds limit when the agent can sign off

## Decision

wfctl counts review rounds for each delivery, and only a person opens another
delivery for an issue. A delivery is a piece of work on an issue that the
maintainer authorized, and it has its own budget of review rounds.

wfctl numbers the deliveries of an issue, starting at 1. The first one needs no
command, since it opens when the issue's first review round starts. The
maintainer opens each one after that (using `wfctl review authorize delivery
<number>`). For example, #1079 used 8 rounds on its first delivery. Once the
maintainer opens delivery 2, its first round is 1 of 4.

An issue has one open delivery at a time, and every branch that names the issue
uses that delivery's rounds. Opening a delivery closes the one before it, and a
merge closes nothing. This means a restart, a rebase, a renamed branch, or a
second branch keeps the count, because none of them opens a delivery.

If a branch is renamed to another issue's number, the rounds it already ran go
with it. wfctl reads the branch's earlier names from the git reflog, git's log
of each change to a branch, and adds the runs stored under those names. For
example, `626-review-round-cap` uses 4 of 4 rounds and is renamed to
`983-new-name`. It's still at 4 of 4, now in #983's delivery.

The agent no longer signs off on unreviewed commits, so the round count decides
only when a group's reviews stop. Once every group that owes commits has used its
rounds, or sooner when another round couldn't change the question, the
maintainer decides. `maintainer-signs-unreviewed-commits.md` says when that is
and which choices a branch has. Previously, the agent could sign off
only if its own branch ran every round it counted.

Each review note wfctl sends to `origin` still names its delivery and each
authorization. The `review` check on GitHub no longer reads those lines, since
it counted rounds only to decide the agent's sign-off. wfctl keeps writing them,
so the notes on `origin` hold each issue's delivery history if a later check
needs to count rounds.
`review-round-window.md` says what a new delivery, added rounds, and a sign-off
each allow.

## Boundary

![Only a person gives a delivery more review rounds, and an authorization never covers a commit.](drawings/delivery-rounds-limit-agent-sign-off-data-flow.svg)

A solid arrow is a command or an approval that wfctl waits on. A dotted arrow
is a file or a note read later. A red edge is a claim wfctl doesn't accept.
Green circles are caught threats, dashed amber circles are accepted ones, and
blue squares are ordinary work that has to pass.

## Context

Previously, wfctl counted rounds by the issue number in the branch name, so a
new branch name couldn't reset the count. However, an issue can have more than
one delivery. #1079 merged its first branch after 8 rounds, and its second
branch was at the cap of 4 before its first review. The only way on was a
sign-off, which also let the branch's commits merge with no review.

This is uncommon. Of the 310 issues with a PR among the last 342 merged, 11 had
more than one PR. Five of those 11 used the same branch name twice, so a branch
name can't identify a delivery.

`delivery-rounds-follow-branch.md` stopped the agent from signing off after a
rename, which leaves an earlier blocker behind. The security review of #1207 found
that a new branch on the same issue leaves it behind too. The new branch shares
the issue's count, so its rounds read as used, but it has no reports to check. On
2026-12-15, the maintainer decided that the agent's sign-off has to catch this, so
this record replaces that one. Everything else in it carries over.

## Threat model

### Defends against

An agent that gets more review rounds without a person agreeing to them. It
might create or rename a branch, copy the authorize command from a document,
retry a refused command in another form, or lose a state file. It might also
rename the branch to another issue's number, or treat an authorization as a
review of its commits. The agent reaches the budget
through `wfctl review start`, `wfctl review authorize`, `wfctl review
agent-sign-off`, the state folder, and the review notes.

The permission prompt is the check on the authorize command, as it is on
`wfctl review sign-off`. The worktree guard lets the command through only in a
form and a mode where Claude Code asks the user first. `prompt-approves-person-commands.md`
lists the wrapped forms the guard refuses for the sign-off, and each of them is
refused for the authorize command too.

This doesn't stop an agent that edits the state folder on purpose, or one that
builds the command so that no check can read it. "Accepts" lists those forms.

### Must keep catching

1. (E1) An authorization where Claude Code doesn't ask first, such as its auto mode: `wfctl review authorize rounds 2 --delivery 2 --reason x`
2. (E2) An authorization inside a wrapper the `ask` rule doesn't match: `bash -c "wfctl review authorize delivery 2 --reason x"`
3. (E3) An authorization through the branch's own code: `uv run wfctl review authorize delivery 2 --reason x`
4. (E4) A new or renamed branch for the same issue, at the cap: `git branch -m 1079-new-name`
5. (E5) An authorization read as a review of the branch's commits: `gh pr create after an authorization, with unreviewed commits`
6. (E6) The `review` job counting the agent's sign-off before the delivery used its rounds: `signed off by auto-approve at H, with 4 rounds noted in a delivery allowed 6`
7. (E7) An authorization in a state folder that other issues share: `wfctl review authorize delivery 2 --reason x with WFCTL_STATE_DIR set`
8. (S1) An earlier approval used a second time to open a delivery: `wfctl review authorize delivery 2 --reason x while delivery 2 is open`
9. (T1) A delivery record that's missing after rounds were counted in a delivery: `rm deliveries.json`
10. (T2) A delivery record wfctl can't read: `{"deliveries": [`
11. (T3) A round count below the one the delivery started at: `rm -r rounds/security`
12. (T4) An authorization note written by hand: `git notes --ref=wfctl-review append -m "authorization 2 by a person"`
13. (E8) A branch at the cap renamed to another issue's number: `git branch -m 983-new-name`
14. (E10) A branch at the cap copied to another issue's number: `git branch -c 983-new-name`
15. (E11) The agent's sign-off after a rename, which leaves an earlier blocker behind: `wfctl review agent-sign-off --head H after git branch -m`
16. (E13) The agent's sign-off on a new branch for the same issue, past a blocker another branch found: `git checkout -b 626-second, then wfctl review agent-sign-off --head H`

### Accepts

17. (E12) A new branch under another issue's number, on the same commits: `git checkout -b 983-new-name`
18. (E9) An authorize command built at run time: `printf 'review\nauthorize\n' | xargs wfctl`
19. (T5) An edit to the delivery record that still reads correctly: `"rounds": 2 changed to "rounds": 20`
20. (T6) Deleting every record an issue has: `rm -r on the issue's state folder`
21. (T7) Removing or turning off the reflog that holds the earlier name: `git reflog expire --expire=now --all`

A new branch under another issue's number (E12) is still an open gap. It uses that
issue's rounds, which can be 0. Its reflog names no earlier branch, so wfctl can't
tell it from a branch stacked on another issue's work on purpose. The PR shows the
branch name.

Git also removes old reflog entries, after 90 days by default, so a rename older
than that is hidden the same way as T7. In both cases the earlier runs and their
events stay in the folder under the old name, so they're still on record.

`prompt-approves-person-commands.md` already accepts E9 for the sign-off. Each
authorization leaves an event and a review note, so one that nobody approved is
on record.

The agent can write the state folder, so wfctl can't prevent T5 or T6. Both
leave the authorization events and the notes of completed rounds unchanged, so
the edited record disagrees with them.

With any form in this list, the agent gains more review rounds, not a way to merge,
since every commit still needs a review or a sign-off.

### Must let through

22. (L1) The plain command, which Claude Code asks the user about, with wfctl's auto-approve on or off: `wfctl review authorize rounds 2 --delivery 2 --reason "Review the parser fix"`
23. (L2) A sign-off of a release branch, which has no issue and no delivery: `wfctl review sign-off --branch release/v0.33.0 --head H`
24. (L3) The first review of an issue that has no records yet: `wfctl review start security`
25. (L4) A commit message that names the command: `git commit -m "Explain wfctl review authorize"`
26. (L5) A rename before any review ran: `git branch -m 983-new-name with no runs yet`

## Direct baseline

Keep one count for each issue, and file a child issue for each delivery. A child
issue already has its own count, so this needs no code.

However, an agent can create an issue, so a new issue isn't evidence that the
maintainer authorized more rounds. It also splits one piece of work across two
issues only to get a count. The maintainer decided on 2026-12-15 that rounds are
counted for each delivery.

## Owns truth

wfctl decides which delivery a round belongs to and how many rounds the delivery
has used. It keeps both in the issue's state folder. The agent shouldn't decide
either one, since it controls the branch name and the commits, and the cap
exists to stop its review loop. Git keeps the branch's earlier names, and wfctl
only reads them.

The maintainer decides when an issue gets another delivery. wfctl can't work
that out from a merged PR, because a merge doesn't show whether the next branch
is planned work or a follow-up fix.

Previously, the `review` job decided whether the rounds it found on GitHub
supported the agent's sign-off, because the agent can edit the state folder and
the job can't read it. With that sign-off removed, the job reads no rounds, and
the state folder alone holds the count `review start` enforces. If an agent edits the folder, it can get more
review rounds, but no round accepts a commit. The `review` check still fails
until every group reviews the head or the maintainer signs off.

The maintainer also decides what this control has to catch and what it accepts,
by accepting this record.

## Considered

- Identify a delivery by its branch name. We didn't choose this because an agent
  can rename a branch, and five issues used one branch name for two PRs.
- Open a delivery when the last one merges. We didn't choose this because a
  small follow-up PR would then get a full budget with nobody asked.
- Keep several deliveries open at once, and count an unknown branch against the
  one with the most rounds used. #1207 proposed this. We didn't choose it
  because wfctl would have to record which branch belongs to which delivery, and
  a rename breaks that link. With one open delivery, the branch doesn't matter.
- Start each delivery's count in a new folder. We didn't choose this because a
  lost record would then look like a delivery with no rounds used. With one
  running count for the issue, a lost record can't lower it.
- Leave the rename as an accepted limit, as `review-rounds-per-delivery.md` did. We
  didn't choose this because the maintainer decided that a rename never restores a
  used round, and git already keeps the earlier name.
- Let the agent sign off if its branch has one run of its own. #1207 tried this
  first. We didn't choose it because one clean run still hides a blocker that
  another branch found in a later round.
- Read the other branch's reports for a blocker. We didn't choose this because
  that branch can be deleted or renamed, and a missing report would then look like
  a clean one. The user can settle it with one sign-off.
- Refuse every review on a branch that was renamed to another issue. We didn't
  choose this because a rename that fixes a wrong issue number is ordinary work. The
  branch should keep its count, not lose its reviews.
- Count every round whose reviewed commits are on the branch, whichever issue ran
  it. This would close E12 too. We didn't choose it because a branch stacked on
  another issue's work carries those commits on purpose, and it would start at the
  cap.
- Have CI trust a count that wfctl writes in a note. We didn't choose this
  because CI recounted the rounds when this record was accepted, and a recount
  shows when the local count is wrong. Since #1232 removed the agent's sign-off,
  CI no longer counts rounds.

## Consequences

- wfctl keeps one running count for each group on an issue. A delivery records
  the count it started at, so its rounds are the ones after that.
- The rounds an issue has already used become its first delivery, with no
  command to run.
- If the delivery record is missing or unreadable, or the count is lower than
  the delivery started at, `wfctl review start` refuses and says which file it
  couldn't use. Each counted round names its delivery, so wfctl can tell a lost
  record from an issue that was reviewed before this change.
- Two branches on one issue share the open delivery's rounds. If two pieces of
  work need separate budgets at the same time, file an issue for each.
- The rounds a branch ran under an earlier name count on that branch only. Another
  branch on the new issue isn't charged for them.
- A branch renamed to a name with no issue, such as `scratch` in the main checkout,
  keeps its rounds too.
- If the earlier name was used by an older, deleted branch, its runs count as well.
  This gives fewer rounds, never more. #1212 covers reused branch names.
- The authorize command refuses on a branch that names no issue, and while
  `WFCTL_STATE_DIR` is set. #1212 decides how branches share a state folder.
  Until then, that folder keeps one count, as it does today.
- The message at the cap names the delivery and says how many of its rounds ran
  on this branch.
- For each completed round, wfctl adds a note line naming the group and its
  delivery, beside the line it writes today. An older wfctl ignores the new
  line. A round with no such line belongs to delivery 1.
- The `review` job counted rounds by delivery until #1232 removed the agent's
  sign-off. It no longer reads the delivery lines.
- Threat T21 in `THREAT_MODEL.md` says counts are kept for each issue. The
  implementation updates it.

## Log

- 2026-12-15  proposed    — #1207: the security and code reviews found that a new branch on the same issue let the agent sign off past a blocker. The maintainer chose to add that case, which changes the threat model, so this record replaces `delivery-rounds-follow-branch`.
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/delivery-rounds-limit-agent-sign-off-data-flow.svg sha256:8a9bd711e312
- 2026-12-18  amended     — #1232: the agent no longer signs off on unreviewed commits, so the paragraph and the two consequences about when it can are replaced by a pointer to `maintainer-signs-unreviewed-commits`. E6, E11, and E13 are still caught, since the command they name no longer exists and the `review` check ignores the agent's note.
- 2026-12-18  accepted    — confirmed with --yes at a terminal · drawing drawings/delivery-rounds-limit-agent-sign-off-data-flow.svg sha256:8a9bd711e312
- 2026-12-18  amended     — #1232: the `review` check no longer counts rounds, so the paragraph on review notes, the `review` job's part in Owns truth, the CI option under Considered, and the consequence about GitHub's count now say the notes keep the delivery history and no check reads it.
- 2026-12-18  accepted    — approved at the permission prompt · drawing drawings/delivery-rounds-limit-agent-sign-off-data-flow.svg sha256:8a9bd711e312
- 2026-12-19  amended     — #1232: a run can stop before every group is out of rounds, and not every branch has all three choices, so the paragraph about the cap points to `maintainer-signs-unreviewed-commits` for both.
- 2026-12-19  accepted    — approved at the permission prompt · drawing drawings/delivery-rounds-limit-agent-sign-off-data-flow.svg sha256:8a9bd711e312
