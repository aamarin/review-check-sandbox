---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, session-continuity
---

# Worktree removal keeps discarded review commits in a local bundle

## Decision

When a worktree is removed, wfctl writes every review head that `main` doesn't
have into one Git bundle in the branch's private folder,
`$XDG_STATE_HOME/wfctl-private/<project>/<branch>`. The folder is outside the
state repository, and no sync wfctl runs ever includes a bundle. That holds even
if the project lets its review reports sync.

A list in the state folder records what happened to each head, and which `main`
commits a restore needs. The list syncs with the rest of the state.

## Boundary

![wfctl keeps discarded review commits in a private folder, and only the list of heads syncs.](drawings/review-commits-kept-in-bundle-data-flow.svg)

A solid arrow is a call or a write, and a dotted arrow is a file read later. The
red edge is what wfctl refuses: a sync that reaches the bundle. The markers are
the codes in the threat model.

## Context

Each review run records the commit it read, called the review head. If the
branch is rewritten afterward, such as when a fix is dropped or squashed, no
branch contains that commit anymore. Git deletes it after about two weeks, and a
later defect analysis can see that a review ran but not what it read.

A discarded commit can hold code nobody meant to publish, a credential someone
removed, or a security fix that isn't released yet. The state folder can be a Git
repository that syncs to a remote (`state-commit-needs-own-repo.md`), and wfctl
stages everything in it.

An earlier version of this record kept the bundle in the state folder. wfctl then
had to find and stop every way Git could send it, such as an earlier commit, a
merge, a rebase, or a second push address. Eight rounds of plan and testing
review kept finding another one. Outside the repository, Git never sees the
bundle, so none of those checks are needed.

## Threat model

### Defends against

A sync that sends a bundle to a remote. It can be wfctl's own store, the review
report sync #1175 adds, or a script the user runs on the state repository. It
also keeps other accounts on the machine from reading a bundle. It doesn't stop
someone who pushes or copies the bundle on purpose, or a process that runs as the
user.

### Must keep catching

1. (I1) wfctl's own store command: `wfctl store state`
2. (I2) The removal hook storing the state folder right after it writes the bundle: `wfctl hook worktree-remove`
3. (I3) A user's script that stages the whole state repository: `git add --all`
4. (I4) Another account on the machine reading the bundle: `cat kept-review-heads/heads.bundle`
5. (I7) The private folder's ignore file is missing when wfctl writes a bundle: `rm wfctl-private/.gitignore`
6. (I9) A bundle at its usual path inside the state repository, staged or already committed there by hand: `git add --force kept-review-heads`
7. (I10) The project lets review reports sync, and the remote is private: `"sync_security_findings": true`
8. (I11) A pinned state folder or a link puts the bundle's folder inside the state repository: `WFCTL_STATE_DIR=$XDG_STATE_HOME`

### Accepts

1. (I5) Someone pushes the bundle themselves, or copies it into the state folder under another name: `cp heads.bundle notes.bin`
2. (I6) Another process running as the same user reads it: `git bundle unbundle heads.bundle`
3. (I8) Another tool copies the whole state home off the machine, such as a backup job: `rsync -a ~/.local/state backup:`

Someone has to choose I5 deliberately. In I6, that process can already read the
clone the commits came from, so the bundle gives it nothing new until Git prunes
them. In I8, the user set that tool up, and wfctl can't see it.

### Must let through

1. (L1) The list of heads syncs with the rest of the state folder: `git add --all`

## Direct baseline

Do nothing, and let Git prune the commits. In the #1042 evaluation, 45 of 68
discarded review heads were already gone.

## Owns truth

wfctl records which commits each review read, and whether they can still be
restored. The agent can't work that out later, because the run record names only
the commit, and Git may have deleted the commit itself by then. wfctl records it
at removal, the last point when the worktree's commits are reliably there.

The maintainer decided that a bundle never leaves the machine through wfctl.
wfctl can't tell whether a commit holds something sensitive, so it treats every
bundle as sensitive. The setting that lets review reports sync
(`sync_security_findings`) doesn't apply to bundles.

#1175 decides where the private folder is and how its path is worked out. This
record uses both and adds no second rule for either.

## Considered

- Keep the bundle in the state folder, with an ignore file and checks in the
  store. This was the first version of this record. We didn't keep it because the
  bundle sat in a repository that syncs, so each new way to push needed its own
  check.
- Keep the bundle in the state folder, and push nothing if any commit in the
  history holds one. It needs fewer checks. We didn't choose it because one
  bundle committed by hand would stop every later store on every machine.
- Let bundles sync when review reports do. We didn't choose this because a report
  describes a problem, while a bundle holds the discarded code itself, including
  any credential in it.
- Push the commits to a ref on `origin`. We didn't choose this because the
  repository can be public, as wfctl's is, and the push would publish discarded
  work.
- Keep a local ref in the clone, as the maintainer did by hand on 2026-12-15. It
  stops Git from pruning the commits. We didn't choose it because it keeps them
  only in that clone, with nothing to copy elsewhere, and the refs add up in the
  clone that every worktree shares.
- Put the full history in each bundle, so a restore needs nothing else. We didn't
  choose this because one bundle is then 10 MB, compared with 1.3 - 97 KB without
  `main`'s commits.
- Keep only the heads the branch no longer contains. We didn't choose this
  because a branch that was pushed but never merged can be deleted later, and its
  reviewed commits would go with it.

## Consequences

1. Before it writes a bundle, wfctl resolves every link in the path and refuses
   if the bundle's own folder is inside the state repository. It also refuses if
   any other Git repository contains the folder and doesn't ignore it. It then
   reports the heads as not kept, and the removal goes ahead.
2. A restore needs a clone that has the `main` commits the list names. Git
   refuses the bundle otherwise, and names the commits that are missing.
3. A bundle is lost if the machine is. Syncing one would need a new decision by
   the maintainer.
4. If the same branch name is removed twice, the second bundle also holds the
   first one's heads. If wfctl can't read the first bundle, it leaves it in place
   and reports the new heads as not kept.
5. The list gives each head one of four states: kept, already missing, not kept
   with a reason, or already on `main`. The reason is one of a fixed set of codes,
   since text from Git can carry a path or a detail that shouldn't sync.
6. The list names each head but not its review group, so it never puts a commit
   beside the word "security". It gives the bundle's path from the private folder
   down, never the full path on the machine. It leaves no SHA out, because each
   run's `run.json` already syncs the same one.
7. If wfctl can't find `main` on the remote, it can't name commits that another
   clone would have. It writes no bundle and reports the heads as not kept.
8. No failure here stops a removal. wfctl prints a warning and goes on.
9. This change adds no bundle check to wfctl's store. The list of protected paths
   that #1175 adds for review reports also names the bundle's path, so the store
   still won't commit or push a bundle someone put in the state repository (I9).
   Whichever branch merges second adds that line. The list of files #1175 can send
   is separate, and a bundle is never on it.

## Log

- 2026-12-15  proposed    — #1121: the maintainer chose a local bundle for each branch, left out `main`'s history, and asked for bundles to be treated as sensitive
- 2026-12-15  proposed    — #1121: adds I7, I8, and the limits on the list, after the #1175 session's comments
- 2026-12-15  proposed    — #1121: adds I9 and narrows I5, since the maintainer asked wfctl's store to keep out bundles that are already staged or committed
- 2026-12-15  proposed    — #1121: the maintainer moved bundles to #1175's private folder, outside the state repository, after eight review rounds. Adds I10 and I11, and bundles never sync even when review reports do
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/review-commits-kept-in-bundle-data-flow.svg sha256:f19f6357562c
