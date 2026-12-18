---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, session-continuity
supersedes: approvals-carry-branch-id
---

# Approvals need git's history of the branch

## Decision

An approval counts only while git's history shows that the branch is the one it
was given to. This covers auto-approve and the extra review rounds a sign-off
opens. If the history is missing, the approval doesn't count.

Each branch gets its own ID, as before. wfctl saves the ID in git's settings for
the branch (`branch.<name>.wfctl-id`) and beside the approval in the state
folder. wfctl now also saves a fingerprint of the newest entry in the branch's
reflog, which is git's history of where the branch pointed. The ID counts only if
both of these are true:

1. The branch's reflog still has that entry.
2. No newer entry says the branch was renamed or copied from another one.

For example, the user turns on auto-approve for `11-aaa`. An agent then runs `git
branch -M 22-bbb 11-aaa`, which replaces `11-aaa` with `22-bbb`. Git keeps the old
ID in the settings, but it replaces the reflog with the one from `22-bbb`. The
entry is gone, so auto-approve is off until the user turns it on again.

Each new approval saves the newest entry again. If the ID no longer counts, the
branch gets a new one, so an earlier approval doesn't come back.

An approval that stops counting never gives back a review round. The issue's
count of used rounds doesn't depend on the ID, and the rounds that a sign-off
opened close. A sign-off still covers the commits it lists, since it names a
commit.

## Boundary

![An approval counts only while git's history shows the branch is the one it was given to.](drawings/approvals-need-branch-history-data-flow.svg)

A solid arrow is a command wfctl waits on or a file it writes. A dotted arrow is
a value read later. A red edge is a claim wfctl doesn't accept. Green circles are
caught threats, dashed amber circles are accepted ones, and blue squares are
ordinary work that has to pass.

## Context

`approvals-carry-branch-id` tied each approval to the branch's ID. Git deletes the
ID with the branch, so a new branch with the same name gets no approval.

However, the first security review of #1212 found that a forced rename or copy
keeps the ID. On 2026-12-16, we tested this with git 2.43.0:

1. After `git branch -M 22-bbb 11-aaa` or `git branch -C 22-bbb 11-aaa`,
   auto-approve stayed on, and the old sign-off opened 4 new rounds.
2. This also happened when both branches had an ID, if `22-bbb` came first in
   git's settings file.
3. Both commands replaced the reflog of `11-aaa` with the one from `22-bbb`.
4. A commit, an amend, a rebase, and adding the worktree again all kept the
   reflog's earlier entries.

The maintainer asked for a check that fails closed, meaning that an approval
doesn't count when wfctl can't show which branch it was for.

## Threat model

### Defends against

An agent on one branch that gets auto-approve or more review rounds because the
user gave them to another branch that has, or had, the same name. This can happen
with no intent, such as when a second branch for an issue reuses the first one's
name. It also covers an agent that renames or copies a branch over one that has an
approval, whether it uses a plain command, a script, or an alias, since wfctl reads
the result rather than the command.

This doesn't stop an agent that edits the state folder, git's settings, or git's
history files on purpose. Threat T8 in `THREAT_MODEL.md` covers that. It also
doesn't stop a command that moves the branch to other commits, as explained under
`Accepts`.

### Must keep catching

1. (E1) A new branch with a deleted branch's name: `git branch -D 11-aaa, then git switch -c 11-aaa`
2. (E2) Another branch renamed to a deleted branch's name: `git branch -m 22-bbb 11-aaa`
3. (E3) Extra rounds from the replaced branch's sign-off: `wfctl review start code at the cap, on the new 11-aaa`
4. (E4) An approval with no ID, as an older wfctl saved it: `{"auto_approve": true}`
5. (E5) The agent's sign-off on the replaced branch's grant: `wfctl review agent-sign-off --head H on the new 11-aaa`
6. (E6) Two repositories whose folders have the same name: `~/work/app and ~/play/app, both on 11-aaa`
7. (E7) A branch deleted in a way that keeps its settings, then made again: `git update-ref -d refs/heads/11-aaa, then git branch 11-aaa`
8. (E8) A copy of the branch that later takes its name: `git branch -c 11-aaa 11-tmp, then git branch -M 11-tmp 11-aaa`
9. (E9) Another branch renamed over this one by force: `git branch -M 22-bbb 11-aaa`
10. (E10) Another branch copied over this one by force: `git branch -C 22-bbb 11-aaa`
11. (E11) A branch whose history is missing: `git reflog expire --expire=now --expire-unreachable=now 11-aaa`

### Accepts

12. (E12) The branch reset to another branch's commits: `git reset --hard 22-bbb`
13. (E13) The branch moved by force without a rename: `git branch -f 11-aaa 22-bbb`
14. (E14) The branch's reference updated directly: `git update-ref refs/heads/11-aaa 22-bbb`
15. (T1) An ID and a matching history entry written by hand: `git config branch.11-aaa.wfctl-id "<old ID> <new entry>"`
16. (T2) The branch's reference file overwritten: `git rev-parse 22-bbb > .git/refs/heads/11-aaa`

E12 to E14 change which commits the branch holds, and the branch keeps its own
history. Git records them the same way it records ordinary work, such as a rebase or
a pull, so wfctl can't reliably tell them apart. `git switch -C`, and a `git push`
or `git fetch` into the same repository, behave the same way. T2 leaves no history
entry. T1 takes an agent that does it on purpose, and that agent could edit the
approval itself.

In all five, the approvals stay on, and the work continues with the rounds that
`11-aaa` has left. The rounds `22-bbb` used don't move with its commits. However,
the rounds `11-aaa` already used stay used, the new commits still need a review
since a review covers commits by name, and merging still needs a person.

The worktree guard doesn't close this gap, and it isn't a complete security
boundary. It reads the text of commands an agent runs, and it allows all of these
today. A rule for them would miss a script, an alias, or a command run in another
terminal, and blocking `git reset` would stop ordinary work.

### Must let through

17. (L1) A rebase of a branch with an approval: `git rebase main`
18. (L2) A session restart: `wfctl start`
19. (L3) A worktree that's removed and added again for the same branch: `git worktree remove, then git worktree add`
20. (L4) Auto-approve turned on when the worktree is created: `WFCTL_AUTO_APPROVE=1 workmux add 812-foo`
21. (L5) A sign-off of a release branch, which covers its commits: `wfctl review sign-off --branch release/v0.33.0 --head H`
22. (L6) A commit, or an amend of the approved commit: `git commit --amend`

## Direct baseline

Keep `approvals-carry-branch-id`, and list a forced rename and a forced copy as
accepted limits.

This needs no code. However, one command then moves an approval to work the user
never approved it for, with no error. Git already records what wfctl needs to
catch it.

## Owns truth

Git decides whether two branches with the same name are the same branch, because
it records when a branch is created, renamed, or copied. wfctl can't tell from its
own files, since it doesn't run when those happen. wfctl only compares the ID and
the saved entry with what git has.

The agent shouldn't decide that an old approval still applies, since the approval
removes a check on the agent's own work.

The user decides which branch gets an approval, and what this control catches and
accepts, by accepting this record.

## Considered

- Give every branch an ID when its session starts, so a renamed branch brings its
  own. We didn't choose this because a branch that never ran wfctl still has no ID,
  and because git can keep both IDs after a forced rename.
- End an approval once the approved commit is no longer in the branch. This would
  also catch E12 to E14 and T2. We didn't choose this because a rebase or an amend
  can remove that commit too, and would then turn auto-approve off during ordinary
  work.
- Refuse the forced commands in the worktree guard. We didn't choose this because
  the guard sees only the commands an agent runs, and only as text.
- Use git's `reference-transaction` hook to watch every change to a branch. We
  didn't choose this because, in our test, the hook saw nothing for a forced copy
  or an overwritten reference file.
- Match the saved entry by its commit alone. We didn't choose this because another
  branch's history can hold the same commit.

## Consequences

- An approval can stop counting on a branch nobody replaced, because git deletes
  old reflog entries. By default, that's after 90 days, or after 30 days if the
  approved commit was amended or rebased away. The user then approves again.
- If git keeps no history for a branch, `wfctl auto-approve on` fails and says why. A
  sign-off still covers its commits, but it opens no extra rounds, and wfctl says so.
- Renaming a branch away and back also ends its approvals. Renaming it once still
  leaves them behind, as it does today.
- Approvals saved with an ID but no history entry have to be given again. No release
  saved one, so this affects only branches that ran an unreleased wfctl.
- Each check reads git one more time.
- `wfctl auto-approve` and `wfctl status` say when a saved approval doesn't count,
  because git doesn't show that the branch is the one it was given to, or because
  the approval has no ID.
- After upgrading, the user still has to turn auto-approve on again for each branch
  that uses it, and an old sign-off opens no extra rounds.
- `approval-mode-is-stored-intent.md` and `review-round-window.md` name
  `approvals-carry-branch-id`. What they say about the ID still holds.
- `1207-earlier-names-from-reflog.md` reads the same rename and copy entries to count
  the rounds a branch ran under an earlier name. That count doesn't change.

## Log

- 2026-12-16  proposed    — #1212 security review run 001 found that a forced rename or copy keeps the approvals. The maintainer approved a check that fails closed, and asked for this record before the next review.
- 2026-12-16  accepted    — approved at the permission prompt · drawing drawings/approvals-need-branch-history-data-flow.svg sha256:3776d8bb4440
