---
status: superseded
diagram: data-flow
governs: evidence-and-derivation, session-continuity
---

# Approvals count only for their own branch

## Decision

Each branch gets its own ID, and an approval counts only if it was saved with
that ID. This covers auto-approve and the extra review rounds a sign-off opens.

wfctl creates the ID the first time the branch gets one of those approvals. It
saves the ID in git's settings for the branch (`branch.<name>.wfctl-id`) and
beside the approval in the state folder. Git deletes a branch's settings when you
delete the branch, so a new branch with the same name has no ID. The old approval
then counts for nothing.

For example, the user turns on auto-approve for `11-aaa`, merges it, and deletes
it. Someone later creates another `11-aaa`. Auto-approve is off for the new
branch until the user turns it on.

If an approval has no ID, or the branch has none, the approval doesn't count.
wfctl leaves the old approval in place until a new one replaces it.

A sign-off still covers the commits it lists, with or without an ID, since it
names a commit. The issue's count of used rounds doesn't change either.

## Boundary

![An approval counts only when the branch's ID matches the one saved with it.](drawings/approvals-carry-branch-id-data-flow.svg)

A solid arrow is a command wfctl waits on or a file it writes. A dotted arrow is
a value read later. A red edge is a claim wfctl doesn't accept. Green circles are
caught threats, dashed amber circles are accepted ones, and blue squares are
ordinary work that has to pass.

## Context

wfctl finds a branch's state folder by the branch's name, and it keeps the folder
after the branch is deleted. If a new branch takes the same name, it gets the old
folder and the approvals in it.

On 2026-12-15, we tested what a reused name picks up:

1. Auto-approve stayed on.
2. The extra rounds from an old sign-off stayed open. With 4 of 4 rounds used, the
   new branch could start 4 more, while another branch on the issue could start
   none.
3. A new commit was still unreviewed, and the verify result didn't count, since
   each of those names a commit.

This happens in the default setup as well as in a shared folder. In this
repository, 317 of the 330 state folders belong to deleted branches, and 85 of
those still have auto-approve on.

## Threat model

### Defends against

An agent on one branch that gets auto-approve or more review rounds because the
user gave them to an earlier branch with the same name. This can happen with no
intent, such as when a second branch for an issue reuses the first one's name. It
also covers an agent that renames a branch to a name that had an approval.

This doesn't stop an agent that edits the state folder or git's settings on
purpose. Threat T8 in `THREAT_MODEL.md` covers that.

### Must keep catching

1. (E1) A new branch with a deleted branch's name: `git branch -D 11-aaa, then git switch -c 11-aaa`
2. (E2) Another branch renamed to a deleted branch's name: `git branch -m 22-bbb 11-aaa`
3. (E3) Extra rounds from the deleted branch's sign-off: `wfctl review start code at the cap, on the new 11-aaa`
4. (E4) An approval with no ID, as an older wfctl saved it: `{"auto_approve": true}`
5. (E5) The agent's sign-off on the deleted branch's grant: `wfctl review agent-sign-off --head H on the new 11-aaa`
6. (E6) Two repositories whose folders have the same name: `~/work/app and ~/play/app, both on 11-aaa`

### Accepts

7. (T1) The old ID copied into the new branch's settings: `git config branch.11-aaa.wfctl-id <old ID>`
8. (E7) A branch deleted in a way that keeps its settings: `git update-ref -d refs/heads/11-aaa`
9. (E8) A copy of the branch that later takes its name: `git branch -c 11-aaa 11-tmp`

T1 needs an agent that does it on purpose, and that agent could edit the approval
itself. E7 and E8 take unusual commands. In all three, the event log shows when
the approval was given, and merging still needs a person.

### Must let through

10. (L1) A rebase of a branch with an approval: `git rebase main`
11. (L2) A session restart: `wfctl start`
12. (L3) A worktree that's removed and added again for the same branch: `git worktree remove, then git worktree add`
13. (L4) Auto-approve turned on when the worktree is created: `WFCTL_AUTO_APPROVE=1 workmux add 812-foo`
14. (L5) A sign-off of a release branch, which covers its commits: `wfctl review sign-off --branch release/v0.33.0 --head H`

## Direct baseline

Keep finding approvals by branch name alone, and tell the user to run `wfctl
auto-approve off` before deleting a branch.

This needs no code. However, nothing reminds the user, and a forgotten one gives
the next branch an approval with no error. It also does nothing about a
sign-off's extra rounds.

## Owns truth

Git decides whether two branches with the same name are the same branch, because
it knows when a branch is deleted. wfctl can't tell from its own files, since it
doesn't run when you delete a branch. wfctl only compares the two IDs.

The agent shouldn't decide that an old approval still applies, since the approval
removes a check on the agent's own work.

The user decides which branch gets an approval, and what this control catches and
accepts, by accepting this record.

## Considered

- Save the session that gave the approval, and count it only for that session. We
  didn't choose this because a restart starts a new session, so it would turn
  auto-approve off partway through a run.
- End the approval when the worktree is removed. We didn't choose this because
  removing a worktree doesn't always delete the branch, so a resumed branch would
  lose its approval. The removal hook also doesn't run when a worktree is removed
  without workmux.
- Save the worktree's creation time, which wfctl already reads from git. We
  didn't choose this because adding the worktree again gives it a new time.
- Use the first entry in the branch's reflog, which is git's history of where the
  branch pointed. We didn't choose this because git deletes old entries, after 90
  days by default, so a long-running branch would lose its approval.
- Name the state folder after the ID instead of the branch. We didn't choose this
  because it moves every branch's handoff, reviews, and events in the default
  setup to fix two values.
- Delete the state folder with the branch, as #932 proposes. We didn't choose
  this because the maintainer wants old records kept.

## Consequences

- After upgrading, the user has to turn auto-approve on again for each branch
  that uses it, in the default setup too.
- A sign-off from before the upgrade still covers its commits, but it no longer
  opens extra rounds. If the branch used 4 of 4 rounds before that sign-off, it's
  back at the cap until the user signs off again.
- If you delete a local branch and later fetch it again, it gets a new ID, so its
  approvals have to be given again.
- Renaming a branch still leaves its approvals behind, as it does today.
- `wfctl auto-approve` and `wfctl status` say when a saved approval doesn't count
  because it belongs to an earlier branch or has no ID.
- If wfctl can't save the ID, such as when git's settings are read-only, `wfctl
  auto-approve on` fails and says why. A sign-off still covers its commits, but
  it opens no extra rounds, and wfctl says so.
- `approval-mode-is-stored-intent.md` is amended to say a grant carries the ID.
- `review-round-window.md` says a sign-off gives every group the cap's number of
  rounds again. This record limits that to the branch that was signed off. #1207
  is amending that file, so the line pointing here is added after #1207 merges.
- `state-folder-per-branch.md` accepts that auto-approve carries over between two
  repositories with the same folder name (E9). With this record, it no longer
  does.

## Log

- 2026-12-15  proposed    — #1212 level 2. The maintainer didn't accept a reused branch name keeping an approval, and approved fixing it here, including the effect on the default setup.
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/approvals-carry-branch-id-data-flow.svg sha256:037fff4c6a48
- 2026-12-16  superseded  — by approvals-need-branch-history
