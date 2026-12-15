---
status: approved
governs: evidence-and-derivation
---

# A branch's earlier names come from the git reflog

## Context

`delivery-rounds-follow-branch.md` says a branch renamed to another issue's
number keeps the rounds it already ran. wfctl finds a branch's runs by its name
and an issue's tally by the number in that name, so a rename leaves both behind.
wfctl needs to know what the branch was called before, and which of those runs
still count after a sign-off or a new delivery.

This adds to `1207-delivery-records-start-counts.md`, which still decides how a
delivery's own rounds are counted.

## Verified

Each of these was checked in a scratch repository with git 2.43.0.

- `git branch -m` adds `Branch: renamed refs/heads/<old> to refs/heads/<new>` to
  the new branch's reflog. The entry was still there after a second rename and an
  amend, and a rename in a linked worktree writes one too.
- `git branch -c` adds `Branch: copied refs/heads/<old> to refs/heads/<new>`.
- `git checkout -b` adds `branch: Created from HEAD`, which names no branch.
- With `core.logAllRefUpdates` off, or after `git reflog expire --expire=now
  --all`, `git reflog show <branch>` prints nothing and exits 0.
- After a rename, the runs stay in the folder `resolve_agent_dir` returns for the
  old name, and `runs_started` still counts them there.

## Assumed

- Git keeps the wording of those two entries. A test renames and copies a real
  branch, so it fails if a git release changes them.
- #1212 keeps `resolve_agent_dir` returning the old branch's folder for the old
  name. If it doesn't, the rename test with `WFCTL_STATE_DIR` set fails.

## Direct baseline

Refuse `wfctl review start` when the reflog names an earlier branch for another
issue that ran a review. This needs the same reflog read and no counting. However,
a rename that fixes a wrong issue number would then leave the branch with no way to
be reviewed except a sign-off.

## Decision

One function, `earlier_runs`, reads the branch's reflog and returns the runs each
group started under each earlier name. It follows both the renamed and the copied
entries. It skips the branch's current name, and any name whose state folder is the
current branch's own, since those runs are already counted.

1. **Used rounds.** A group's used rounds are its rounds in the window, as before,
   plus the runs under each earlier name that names a different issue or none. Runs
   under an earlier name for the same issue are already in the issue's tally.
2. **After a person's decision.** A person's sign-off and the opening of a delivery
   each record the earlier runs at that moment, by name, in a field called
   `earlier`. Only the runs above the larger of the two recorded numbers count.
3. **The agent's sign-off.** It refuses while any earlier name, for this issue or
   another, has a run that the person's latest sign-off didn't record.

`review start`, `wfctl status`, and the agent's sign-off all ask the function that
works out a group's standing, which adds the earlier runs. `_rounds_used` and the
functions that find the state folders don't change, as #1212 and this issue agreed.

If git can't read the reflog, the review is refused, as it is when any other git
read fails.

## Diagram

```
              baseline                                  decision

stable    ┌────────────┐ ┌──────────────┐     ┌────────────┐ ┌──────────────┐
          │ git reflog │ │ earlier runs │     │ git reflog │ │ earlier runs │
          └─────▲──────┘ └──────▲───────┘     └─────▲──────┘ └──────▲───────┘
                │ reads         │ reads             │ reads         │ reads
══ state ═══════╪═══════════════╪═══════════════════╪═══════════════╪═════════
                │               │                   │               │
volatile  ┌─────┴───────────────┴─────┐       ┌─────┴───────────────┴─────┐
          │ review start, refuses     │       │ earlier_runs (new)        │
          └───────────────────────────┘       └─────────────▲─────────────┘
          ┌───────────────────────────┐                     │ calls
          │ window count              │       ┌─────────────┴─────────────┐
          └───▲───────────────────▲───┘       │ window count              │
              │ calls             │ calls     └───▲───────────────────▲───┘
         ┌────┴────┐         ┌────┴────┐     ┌────┴────┐         ┌────┴────┐
         │ start   │         │ status  │     │ start   │         │ status  │
         └─────────┘         └─────────┘     └─────────┘         └─────────┘
```

The decision has one component more and no boundary more. In the baseline, only
`review start` knows about a rename, so `wfctl status` offers a review that then
refuses. In the decision, both callers get the answer from the window count, and a
change to what git logs touches `earlier_runs` alone.

## Considered

- The branch ID that #1212 is adding to git's branch settings. Git moves it on a
  rename, and it never expires. We didn't choose this because that change isn't
  written yet, and a branch reviewed before it has no ID. `earlier_runs` is the one
  place to change if it's a better source later.
- Scan every issue's tally for rounds that name a branch which no longer exists. We
  didn't choose this because a deleted branch looks the same as a renamed one.
- Read the issue from the notes on the branch's commits. We didn't choose this
  because a rebase leaves the notes behind, and a stacked branch carries another
  issue's notes on purpose.
- Copy the earlier rounds into the new issue's tally. We didn't choose this because
  every other branch on that issue would be charged for them, and renaming back
  would count them twice.

## Consequences

- `review start`, `wfctl status`, and the agent's sign-off each read the reflog
  once more. The guard doesn't, since it never counts rounds.
- Opening a delivery clears the earlier runs only for the branch it ran on. Another
  renamed branch on the issue keeps its earlier runs until a sign-off there.
- A sign-off from an older wfctl records no earlier runs, so all of them count. This
  gives fewer rounds, never more.
- If an older, deleted branch used the same earlier name, its runs count too.
- A copied branch is charged for runs the original starts after the copy, since they
  share a name.

## Verification

- A test renames a branch at 4 of 4 to another issue's number, and the next start is
  refused at 4 of 4.
- A test copies it with `git branch -c` and gets the same refusal.
- A test renames twice, amends, and renames back, and no run is counted twice.
- A test signs off after the rename, and the group is at 0 of 4.
- A test opens a delivery after the rename, and the group is at 0 of 4.
- A test renames a branch whose last run reported a blocker, and the agent's sign-off
  is refused until a person signs off.

## Log

- 2026-12-15  proposed  — #1207: the maintainer asked for a rename to another issue's number to keep its rounds
- 2026-12-15  approved  — the maintainer approved it in the #1207 planning session
