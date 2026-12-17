---
status: accepted
diagram: data-flow
governs: session-continuity
---

# wfctl commits the state dir only in its own repository

## Decision

When a worktree is removed, wfctl commits everything that changed in the state
dir and pushes it to the upstream branch, but only when the state dir is in a
Git repository whose top folder is the state dir or `$XDG_STATE_HOME/wfctl`.
In every other case wfctl commits nothing and says why, and a failed push warns
and lets the removal go ahead.

Review reports and held security findings are the exception. wfctl never commits
or pushes them, whatever the trunk's settings say, so they stay on the machine
(`review-reports-stay-local.md`). #1261 covers sending them to a private
repository.

## Boundary

![wfctl commits and pushes the state dir only when the repo's top folder is its own](drawings/state-commit-needs-own-repo-data-flow.svg)

A solid arrow is a call, and the dotted arrow is the repo's layout, which wfctl
reads each run. The red edge is what wfctl rejects: a commit of a dotfiles repo
at `$HOME` that happens to hold the state dir.

## Context

The state dir holds each branch's event log, session summary, verify results,
and review records. A user can make the state dir a Git repository with an
upstream, so a session on one machine can pick up work started on another.

Previously, nothing in wfctl pushed that state. On the maintainer's machines a
script pushes it from Claude's `SessionEnd` hook. Currently, `workmux remove`
closes the worktree's tmux window, which can end the session before that hook
runs. As a result, the branch's final state stays on the machine until another
session ends and pushes it. If the machine goes away first, such as a codespace
deleted right after cleanup, that state is lost.

The removal hook already commits and pushes the spec dir
(`spec-storage-read-from-git.md`), so it runs at the right moment and in the
user's own shell.

## Direct baseline

Leave the state dir to the user's own sync. wfctl adds nothing, and the user
runs a push from whatever hook their agent offers. This is the current
situation, and it loses the final state whenever the session ends before its
hook runs.

## Owns truth

The user decides whether the state dir is synced and where it goes. They make
that choice by creating the repository and setting its upstream, and wfctl has
no setting for it. wfctl shouldn't pick a remote, because only the user knows
which remote is private enough to hold session state. That choice doesn't cover
review reports, because they can describe a security defect before it's fixed.

wfctl checks whether a repository is one it may commit in, every time it runs.
The user shouldn't have to declare this, because the answer follows from where
the repo's top folder sits. When the state dir only happens to be inside a
larger repository, such as a dotfiles repo at `$HOME`, `git add -A` would commit
files that aren't wfctl's, and push them to a remote chosen for something else.

## Considered

- Leave it to the user's sync script. This is the direct baseline, and it keeps
  the bug: `workmux remove` can end the session before the script runs.
- Run a sync command that the user declares, so wfctl decides when and the user
  decides how. We didn't choose this because it needs a new setting, and a user
  with no script gets nothing. With the git work in wfctl, the same command can
  later replace the push half of a user's script.
- Commit only the branch's own folder, as the spec store does. We didn't choose
  this because every branch's folder shares the state dir, and the user's sync
  script already commits all of it. Committing everything means the two paths
  produce the same history.
- Commit in any repository that contains the state dir. We didn't choose this
  because of the dotfiles case above.

## Consequences

1. wfctl fetches and rebases onto the upstream before it pushes, as the user's
   sync script does, since the Mac and each codespace push to the same branch.
   If the rebase conflicts, wfctl aborts it and leaves the local commit.
2. A state dir that is no repository, or one inside a repository wfctl doesn't
   own, prints one line and exits 0, so the removal hook never stops a removal
   for it.
3. The test suite runs the removal hook, so it needs a guard that keeps a test
   from committing in the developer's real state repository, the same way it
   already guards the spec store's remote.
4. If a push would send review reports already in the history, or wfctl can't
   tell whether it would, wfctl pushes nothing and says why, since a push sends
   every commit the address lacks.

## Log

- 2026-12-05  proposed    — #982, wfctl stores the state dir when a worktree is removed
- 2026-12-05  accepted    — approved at the permission prompt · drawing drawings/state-commit-needs-own-repo-data-flow.svg sha256:517f90272124
- 2026-12-15  amended     — #1175: review reports and held security findings are committed and pushed only as `review-report-sync-opt-in.md` allows
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/state-commit-needs-own-repo-data-flow.svg sha256:517f90272124
- 2026-12-15  amended     — #1175: review reports sync to one push address, and a push that would send old reports is refused, as `review-report-single-destination.md` decides
- 2026-12-15  accepted    — Andre, in the #1175 session on 2026-12-15, after the plan review · drawing drawings/state-commit-needs-own-repo-data-flow.svg sha256:517f90272124
- 2026-12-16  amended     — #1175: review reports and held security findings are never committed or pushed, as `review-reports-stay-local.md` decides. The rest of the decision doesn't change
- 2026-12-16  accepted    — approved at the permission prompt · drawing drawings/state-commit-needs-own-repo-data-flow.svg sha256:517f90272124
