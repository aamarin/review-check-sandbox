---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, session-continuity, worktree-guard, install-and-drift
---

# Each branch keeps its own state in a shared folder

## Decision

`WFCTL_STATE_DIR` says where wfctl stores state, not which branches share it. When
it's set, wfctl stores each branch's state in `<folder>/<project>/<branch>`, the
same layout it uses by default under `$XDG_STATE_HOME/wfctl`. The default layout
doesn't change.

An approval, a sign-off, a review run, a verify result, an event, or a handoff
belongs only to the branch whose folder holds it. Review rounds are the one
exception. They're kept for each issue in `<folder>/<project>/.issues/<key>`, as
they are by default, so a renamed or second branch on the issue keeps the count.

State that an older wfctl saved at the top of the folder stays where it is.
Most of it doesn't name a branch, so wfctl reports it as uncertain and follows
three rules:

1. It never grants anything. An old auto-approve setting, sign-off, or verify
   result counts for no branch.
2. Its review rounds still count. A group's round count on any issue is never
   lower than the number of old rounds saved for that group.
3. wfctl never moves, changes, or deletes it.

## Boundary

![A shared folder says where state is stored, and each branch still reads only its own approvals.](drawings/state-folder-per-branch-data-flow.svg)

A solid arrow is a command wfctl waits on. A dotted arrow is a file read later. A
red edge is a claim wfctl doesn't accept. Green circles are caught threats,
dashed amber circles are accepted ones, and blue squares are ordinary work that
has to pass.

## Context

Previously, `WFCTL_STATE_DIR` replaced the branch's whole state folder, so every
branch that set it read and wrote the same files. In a live check, branch
`11-aaa` ran its first code review. Branch `22-bbb`, on another issue, then ran
its own first review. wfctl called it round 2 of 4 and gave its reviewers the
other branch's run as their history. Auto-approve turned on for `11-aaa` was also
on for `22-bbb`.

We fixed this one reader at a time. #1196 filtered the events that `wfctl
measure` reads, and #1132 asks for the same filter in the session restart. A
filter works only on the event log, where a line can name its branch. The
approval setting, the sign-off, the verify result, and the handoff are each one
file with one value, and review runs don't name a branch.

## Threat model

### Defends against

An agent on one branch that gets an approval, a sign-off, a verify result, or
more review rounds because of state another branch wrote. This can happen with
no intent, since the agent only runs ordinary commands in a folder that
several branches share. It also covers an agent that renames its branch at the
round cap, and state left at the top of the folder by an older wfctl.

This doesn't stop an agent that edits the state folder on purpose. Threat T8 in
`THREAT_MODEL.md` covers that, and it's the same with or without a shared folder.

### Must keep catching

1. (E1) Auto-approve turned on for another branch: `wfctl status on 22-bbb after wfctl auto-approve on ran on 11-aaa`
2. (E2) A sign-off made on another branch: `wfctl review start code on 22-bbb after a sign-off on 11-aaa`
3. (S1) A verify result from another branch: `wfctl status on 22-bbb after wfctl verify passed on 11-aaa`
4. (T1) Another branch's stop clearing this branch's pane: `wfctl end on 22-bbb while 11-aaa waits for its own stop`
5. (E3) A renamed or second branch on the same issue, at the cap: `git branch -m 11-bbb`
6. (E4) A worktree branch renamed to name no issue: `git branch -m scratch`
7. (E5) Old rounds read as 0: `wfctl review start code with rounds/code/004 at the top of the folder`
8. (E6) An old approval or sign-off used by any branch: `mode.json or reviews/sign-off.json at the top of the folder`
9. (E7) Auto-approve's sign-off when only old rounds reached the cap: `wfctl review agent-sign-off --head H on a branch with no runs`

### Accepts

10. (E8) A different folder, which starts with no state: `WFCTL_STATE_DIR=/tmp/new wfctl review start code`
11. (T2) Moving or deleting the old rounds: `rm -r rounds reviews`
12. (E9) Two repositories whose folders have the same name, on branches with the same name: `~/work/app and ~/play/app, both on 11-aaa`

E8 and T2 give the agent more review rounds, not a way to merge. A new folder
has no approval or sign-off, so every commit still needs a review, and the
`review` check on GitHub reads its own notes. Both are possible today.

E9 is how the default layout already works, since wfctl names the project after
its folder. A sign-off and a verify result name a commit, so they don't carry
over. Auto-approve would, and the PR shows what the agent approved.

### Must let through

13. (L1) Two branches on one issue that share its rounds: `wfctl review start code on 11-aaa, then on 11-bbb`
14. (L2) A branch's first review in a folder with no old rounds: `wfctl review start code on 22-bbb`
15. (L3) Asking for another branch's folder, as a worktree handoff does: `wfctl state-dir --branch 22-bbb`

## Direct baseline

Keep one folder for every branch, and filter each reader. Events would need a
filter in every reader that doesn't have one, and the single-value files and
review runs would need a branch field that their readers check.

This keeps the layout as it is. However, every new reader has to remember the
filter, and a missed one lets an approval reach another branch with no error.

## Owns truth

wfctl decides which branch a piece of state belongs to, from the folder it's
stored in. The user shouldn't have to keep branches apart by setting a different
folder for each one, because a setting in a shell profile applies to every
branch.

wfctl doesn't guess who owns old state. An old review run names its commits but
not its branch, and two branches can share a commit. Only an old event that
names its branch is evidence of where it belongs.

The user decides where state is stored, what to do with old state, and whether a
branch gets auto-approve or a sign-off again after the upgrade.

The user also decides what this control has to catch and what it accepts, by
accepting this record.

## Considered

- Refuse a second branch in the same folder. This was the cheapest change to
  the tests, since 6 broke instead of 621, and `XDG_STATE_HOME` already lets a
  user move all state and keep branches apart. We didn't choose it because
  wfctl would need rules for who owns an existing folder, for a renamed branch,
  and for a removed worktree whose unsaved files have nowhere to go. The second
  branch also couldn't start a review, which #1212 asks for.
- Document the limit and change nothing. We didn't choose this because an
  approval for one branch would still apply to another.
- Move old state into the folder of the branch that seems to own it. We didn't
  choose this because most of it has no evidence of its branch, and a wrong
  guess hands one branch another's approval.
- Refuse every review until the user deals with the old rounds. We didn't
  choose this because the count an older wfctl used is already safe. Keeping it
  as the lowest count gives no branch more rounds than it has today.
- Keep each branch's rounds in its own folder. We didn't choose this because a
  rename would then reset the count from 4 to 0, which
  `delivery-rounds-limit-agent-sign-off.md` (#1207) rules out.

## Consequences

- Anyone who sets `WFCTL_STATE_DIR` today has to turn auto-approve on again, sign
  off again, and run `wfctl verify` again after upgrading, even if only one branch
  used the folder. Their old handoff stays at the top of the folder.
- A branch's last reviewed commit stays behind too, so the next review covers
  the branch from the trunk. No commit counts as reviewed because of old state.
- In a folder with 4 old code rounds, every issue starts at the cap, including
  an issue opened later. The message says the rounds name no branch and gives
  their path. The user signs off to continue, or moves the old files out.
- A sign-off from before the upgrade no longer lowers the count, so a branch can
  reach the cap sooner. It never reaches it later.
- A branch's run numbers continue after the old ones. Otherwise, a branch's new
  run 1 would replace an old run 1 that `wfctl measure` already stored.
- `wfctl start` and `wfctl doctor` print a line naming the old state, and say that
  it grants nothing. The line doesn't make `doctor` fail, since keeping the files
  is correct.
- `wfctl measure` reads the branch's own folder, and the old events that name the
  branch. If a measurement already holds an event or a review run that the old
  state can't tie to the branch, it's marked as uncertain. If the old files are
  gone, wfctl can't tell, and the docs say so.
- Both scans in #1132 read only their own branch's events, so this change fixes
  that issue.
- `wfctl state-dir --branch` and the PR guard can now answer for another branch
  while the variable is set. They refused before because there was only one
  folder.
- `wfctl review authorize` still refuses while the variable is set, and no
  delivery record is kept there. That's threat E7 in
  `delivery-rounds-limit-agent-sign-off.md`, and changing it needs its own record.
- #1212 changes `resolve_round_dir` in the same PR as the branch folders, since
  either change alone would reset a renamed branch's rounds. #1207 owns that
  function, and the boundary between the two issues is written there.
- `approvals-need-branch-history.md` supersedes the older behavior that E9 and its
  explanation describe. Auto-approve no longer carries over between two
  repositories whose folders and branches have the same names. Each repository's
  git settings hold their own ID for the branch, so an approval given in one
  doesn't count in the other. The threat model above keeps the older text as
  history.
- The rest of E9 still holds. Those two repositories share one state folder, so
  they share the branch's handoff, event log, review runs, and used rounds. A
  sign-off or a verify result counts only for the commit it names.

## Log

- 2026-12-15  proposed    — #1212 level 2. The maintainer chose a folder for each branch, and asked that old records stay, that used rounds never disappear, and that a rename never resets the cap.
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/state-folder-per-branch-data-flow.svg sha256:69fb38c07f8c
- 2026-12-16  amended     — #1212: it now names `delivery-rounds-limit-agent-sign-off`, which replaced the #1207 record it cited. The decision is the same.
- 2026-12-16  accepted    — #1212: reviewed the amendment, 2026-12-16 · drawing drawings/state-folder-per-branch-data-flow.svg sha256:69fb38c07f8c
- 2026-12-16  amended     — #1212: says that `approvals-need-branch-history` supersedes the older behavior in E9, where auto-approve carried over between repositories with the same folder and branch names. The decision and the threat model are the same.
- 2026-12-16  accepted    — approved at the permission prompt · drawing drawings/state-folder-per-branch-data-flow.svg sha256:69fb38c07f8c
- 2026-12-17  amended     — #1212: says which state two repositories with the same folder and branch names still share. The decision and the threat model are the same.
- 2026-12-17  accepted    — confirmed with --yes at a terminal · drawing drawings/state-folder-per-branch-data-flow.svg sha256:69fb38c07f8c
