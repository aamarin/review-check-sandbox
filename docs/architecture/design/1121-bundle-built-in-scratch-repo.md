---
status: accepted
governs: evidence-and-derivation
---

# The bundle is built in a temporary repository

## Context

`git bundle create` only accepts commits that a ref names, and a discarded
commit has none. wfctl has to create a ref for each one somewhere. Every worktree
shares one clone, so a ref created there is visible to all of them, and stays
there if the removal is interrupted.

A branch name can also be removed twice. By the second time, Git may have pruned
the first removal's commits from the clone, and only the old bundle has them.

`review-commits-kept-in-bundle.md` decides that the bundle exists and what it
holds. This record covers only how it's built.

## Verified

Each was checked on 2026-12-15 with Git 2.43.0 in throwaway repositories:

- `git bundle create x.bundle <sha> --not <sha>` exits 128 with "Refusing to
  create empty bundle".
- A bare repository whose `objects/info/alternates` file names the clone's
  objects folder can create the bundle, and the clone gets no new ref.
- After the first commit was pruned from the clone, the temporary repository
  fetched the old bundle and wrote a new one with both commits. Both checked out
  at their original SHA in a fresh clone.
- `git cat-file -e` passes for a commit whose files are gone, and
  `git rev-list --objects` fails for it.

## Assumed

- A `git gc` running in the clone at the same moment doesn't remove a commit
  while the bundle is being written. If it does, the bundle fails its check and
  wfctl reports the heads as not kept.

## Direct baseline

Create a temporary ref in the clone for each head, run `git bundle create`, and
delete the refs.

## Decision

wfctl creates a temporary bare repository that borrows the clone's objects. It
reads the branch's old bundle into it if there is one, adds one ref for each
head it can fully read, and writes the new bundle inside it. wfctl reads both
bundles with `git bundle unbundle`, since `git bundle verify` accepts a bundle
with damaged contents. Once the new bundle reads without an error and lists every
head, wfctl replaces the old one and deletes the temporary repository.

## Diagram

```
          baseline                          decision

┌─────────┐ writes refs  ┌───────┐    ┌─────────┐ reads objects ┌───────┐
│ removal │─────────────►│ clone │    │  temp   │──────────────►│ clone │
│         │ deletes refs │       │    │  repo   │               └───────┘
│         │─────────────►│       │    │  (new)  │ reads  ┌────────────┐
└─────────┘              └───────┘    │         │───────►│ old bundle │
     │ writes                         └─────────┘        └────────────┘
     ▼                                     │ writes
┌────────┐                                 ▼
│ bundle │                            ┌────────────┐
└────────┘                            │ new bundle │
                                      └────────────┘
```

The baseline writes to the shared clone twice, and the decision never writes to
it.

## Considered

- Temporary refs in the clone, the direct baseline. We didn't choose it because
  an interrupted removal leaves refs behind in the clone that every worktree
  uses. Carrying the old bundle forward would also put its commits back into that
  clone.
- A new bundle file for each removal. It's simpler, since nothing is carried
  forward. We didn't choose it because the maintainer asked for one bundle for
  each branch, and a restore would have to find the right file.

## Consequences

The shared clone never changes, and a failure partway leaves the old bundle as
it was. The cost is one temporary repository for each removal that has discarded
heads. A clone that borrows its own objects from another, or a shallow clone,
may not work this way, so wfctl reports those heads as not kept if the bundle
fails its check.

## Verification

1. A test lists the clone's refs before and after a removal and finds no
   difference.
2. A test removes the same branch twice, prunes the clone in between, and
   restores both sets of heads in a fresh clone.
3. A test makes the bundle fail partway and finds the old one unchanged.

## Log

- 2026-12-15  proposed  — #1121: Git needs a ref for each commit it bundles, and the clone is shared
- 2026-12-15  accepted  — the maintainer approved it in the orchestrator's session, which relayed the answer to the #1121 session
- 2026-12-15  amended   — #1121: corrects two build steps and keeps the decision. wfctl reads bundles with `git bundle unbundle`, since `git bundle verify` accepted one cut in half. It writes the new bundle inside the temporary repository, so a stopped write leaves no lock beside the old one
