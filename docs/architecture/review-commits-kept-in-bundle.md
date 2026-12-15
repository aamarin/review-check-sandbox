---
status: proposed
diagram: data-flow
governs: evidence-and-derivation, session-continuity
---

# Worktree removal keeps discarded review commits in a local bundle

## Decision

When a worktree is removed, wfctl writes every review head that `main` doesn't
have into one Git bundle in the branch's state folder. The bundle never leaves
the machine on its own. A list beside it records what happened to each head, and
which `main` commits a restore needs.

## Boundary

![wfctl keeps discarded review commits in a local bundle, and only the list of heads syncs.](drawings/review-commits-kept-in-bundle-data-flow.svg)

A solid arrow is a call or a write, and a dotted arrow is a file read later. The
red edge is what wfctl refuses: a sync that takes the bundle along with the rest
of the state folder. The markers are the codes in the threat model.

## Context

Each review run records the commit it read, called the review head. If the
branch is rewritten afterward, such as when a fix is dropped or squashed, no
branch contains that commit anymore. Git deletes it after about two weeks, and a
later defect analysis can see that a review ran but not what it read.

A discarded commit can hold code nobody meant to publish, a credential someone
removed, or a security fix that isn't released yet. The state folder can be a Git
repository that syncs to a remote (`state-commit-needs-own-repo.md`), and wfctl
stages everything in it. As a result, a bundle saved there with no protection
would be pushed at the next removal.

## Threat model

### Defends against

A sync that takes everything in the state folder and sends a bundle to a remote
nobody approved for it. It can be wfctl's own store or a script the user wrote.
It also keeps other accounts on the machine from reading a bundle. It doesn't
stop someone who pushes the bundle on purpose without wfctl, or a process that
runs as the user.

### Must keep catching

1. (I1) wfctl's own store command staging a bundle: `wfctl store state`
2. (I2) The removal hook storing the state folder right after it writes the bundle: `wfctl hook worktree-remove`
3. (I3) A user's script that stages the whole state repository: `git add --all`
4. (I4) Another account on the machine reading the bundle: `cat kept-review-heads/heads.bundle`
5. (I7) The folder's ignore file is missing when wfctl writes a bundle: `rm kept-review-heads/.gitignore`
6. (I9) A bundle is already staged, or in a commit that isn't pushed yet, when wfctl stores the state folder: `git add --force kept-review-heads`

### Accepts

1. (I5) Someone pushes the bundle themselves, or saves a copy under another name that then syncs: `git push`
2. (I6) Another process running as the same user reads it: `git bundle unbundle heads.bundle`
3. (I8) Someone deletes the ignore file after the last removal, and a sync runs: `git add --all`

Someone has to choose I5 deliberately. In I6, that process can already read the
clone the commits came from, so the bundle gives it nothing new until Git prunes
them. In I8, wfctl isn't running, so it can't put the file back. Moving bundles to
the private folder #1175 adds, which is outside the state repository, would close
this.

### Must let through

1. (L1) The list of heads syncs with the rest of the state folder: `git add --all`

## Direct baseline

Do nothing, and let Git prune the commits. In the #1042 evaluation, 45 of 68
discarded review heads were already gone.

## Owns truth

wfctl owns "which commits did each review read, and can they still be
restored?". The agent can't answer it later, because the run record names only
the commit, and Git may have deleted the commit itself by then. wfctl answers it
at removal, the last point when the worktree's commits are reliably there.

The maintainer owns "can a bundle leave this machine?". wfctl can't tell whether
a commit holds something sensitive, so it treats every bundle as sensitive. #1175
sets the policy for where sensitive files can go.

## Considered

- Push the commits to a ref on `origin`. We didn't choose this because the
  repository can be public, as wfctl's is, and the push would publish discarded
  work.
- Keep a local ref in the clone, as the maintainer did by hand on 2026-12-15. It
  stops Git from pruning the commits. We didn't choose it because it keeps them
  only in that clone, with nothing to copy elsewhere, and the refs add up in the
  clone that every worktree shares.
- Save bundles outside the state repository, in the private folder #1175 adds. It
  protects them better, since it doesn't depend on an ignore file. We didn't
  choose it yet because the maintainer asked for the state folder and #1175
  hasn't merged. Moving them there is later work.
- Put the full history in each bundle, so a restore needs nothing else. We didn't
  choose this because one bundle is then 10 MB, compared with 1.3 - 97 KB without
  `main`'s commits.
- Keep only the heads the branch no longer contains. We didn't choose this
  because a branch that was pushed but never merged can be deleted later, and its
  reviewed commits would go with it.

## Consequences

1. A restore needs a clone that has the `main` commits the list names. Git
   refuses the bundle otherwise, and names the commits that are missing.
2. A bundle is lost if the machine is. Syncing it is a later decision under
   #1175's policy.
3. If the same branch name is removed twice, the second bundle also holds the
   first one's heads. If wfctl can't read the first bundle, it leaves it in place
   and reports the new heads as not kept.
4. The list gives each head one of four states: kept, already missing, not kept
   with a reason, or already on `main`. The reason is one of a fixed set of codes,
   since text from Git can carry a path or a detail that shouldn't sync.
5. The list names each head but not its review group, so it never puts a commit
   beside the word "security". It leaves no SHA out, because each run's `run.json`
   already syncs the same one.
6. wfctl writes the ignore file again before every bundle, and checks that Git
   ignores the bundle's path. If either fails, it writes no bundle and reports
   the heads as not kept.
7. If wfctl can't find `main` on the remote, it can't name commits that another
   clone would have. It writes no bundle and reports the heads as not kept.
8. No failure here stops a removal. wfctl prints a warning and goes on.
9. wfctl's own store doesn't rely on the ignore file. It unstages every bundle
   before it commits, and it pushes nothing if a commit that isn't pushed yet adds
   or changes one. The rest of the state still syncs, unless wfctl refuses. Bundles
   stay local whatever the remote is, until a later change under #1175 allows it.

## Log

- 2026-12-15  proposed    — #1121: the maintainer chose a local bundle for each branch, left out `main`'s history, and asked for bundles to be treated as sensitive
- 2026-12-15  proposed    — #1121: adds I7, I8, and the limits on the list, after the #1175 session's comments
- 2026-12-15  proposed    — #1121: adds I9 and narrows I5, since the maintainer asked wfctl's store to keep out bundles that are already staged or committed
