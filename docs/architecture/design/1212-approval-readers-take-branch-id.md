---
status: approved
governs: evidence-and-derivation, session-continuity
---

# Approval readers take the branch's ID as an argument

## Context

`approvals-carry-branch-id.md` says an approval counts only if its ID matches the
branch's. Currently, the functions that read approvals take only the state
folder, so they can't find the branch's ID. A caller that skips the check would
accept an old approval with no error.

## Verified

- `auto_approve(agent_dir)` and `newest_is_grant(agent_dir)` in
  `wfctl/evidence/_mode.py` take only the state folder. Between them, they're
  called from `cli.py`, `_pipeline.py`, `_evidence.py`, `_review.py`, and
  `session/_auto_continue.py`.
- `grant_auto_approve` writes nothing when the mode is already on and the newest
  `mode` event is a grant. With an old grant in the folder, turning the mode on
  would skip the write.
- `rounds_in_window` counts from `signed_off_rounds`, and `start` in
  `wfctl/_review.py` reads the same value through `latest_sign_off`.
- In a scratch repository, a setting under `branch.<name>` survived a rebase, an
  expired reflog, and removing and re-adding the worktree. `git branch -D`
  deleted it, and `git branch -m` moved it to the new name.
- This repository has 317 state folders for deleted branches and no leftover
  branch settings, so the usual cleanup deletes them.

## Assumed

- One more git call in the Stop hook (`wfctl hook auto-continue`) doesn't slow it
  noticeably. Timing it before and after the change would show if that's wrong.

## Direct baseline

Keep the readers as they are. Each caller that acts on an approval reads the
branch's ID and compares it before it trusts the answer.

## Decision

`wfctl/core` gets two functions. `branch_id(repo_root, branch)` reads the ID and
returns None when there isn't one. `ensure_branch_id(repo_root, branch)` creates
it when it's missing. Only the commands that save an approval call the second
one, so `wfctl status` stays read-only.

`auto_approve`, `newest_is_grant`, `latest_sign_off`, and `signed_off_rounds`
take the ID as a required argument with no default, and each compares it with the
saved one. None on either side doesn't match. When the IDs differ,
`latest_sign_off` still returns the commit but no round counts.
`grant_auto_approve` takes the ID too, so turning the mode on over an old grant
writes a new one.

The ID is a random value. It's saved as `branch_id` in `mode.json`, in the
`mode` event, and in `sign-off.json`.

## Diagram

```
              baseline                                 decision

stable    ┌────────────────────┐            ┌────────────────────┐
          │git branch settings │            │git branch settings │
          └─▲───────▲────────▲─┘            └─────────▲──────────┘
            │ reads │ reads  │ reads                  │ reads
            │       │        │              ┌─────────┴──────────┐
            │       │        │              │  branch_id (new)   │
            │       │        │              └─▲───────▲────────▲─┘
            │       │        │                │ calls │ calls  │ calls
volatile  ┌─┴────┐┌─┴────┐┌──┴───┐          ┌─┴────┐┌─┴────┐┌──┴───┐
          │status││review││ hook │          │status││review││ hook │
          └─┬────┘└─┬────┘└──┬───┘          └─┬────┘└─┬────┘└──┬───┘
            │ calls │ calls  │ calls          │ calls │ calls  │ calls
          ┌─▼───────▼────────▼─┐            ┌─▼───────▼────────▼─┐
          │ approval readers   │            │ approval readers   │
          │ (no check)         │            │ (compare the ID)   │
          └────────────────────┘            └────────────────────┘
```

In the baseline, each caller compares the IDs. In the decision, each reader does,
and a caller that leaves out the ID fails the type check. No ownership boundary is
new here, since `approvals-carry-branch-id.md` draws it.

## Considered

- Compare in each caller, as in the direct baseline. We didn't choose this because
  a new caller that forgets the check accepts an old approval, and no test would
  fail.
- Give the new argument a default of None. We didn't choose this because a caller
  that forgot it would always read auto-approve as off, with nothing saying why.
- Have the readers find the repository and the branch themselves. We didn't choose
  this because some callers ask about another branch, such as a sign-off with
  `--branch`, so the reader would look up the wrong one.

## Consequences

- Every caller and every test that reads an approval changes its call. mypy lists
  the callers that were missed.
- The change overlaps #1207, which adds its own field to `sign-off.json`.
  Whichever PR merges second keeps both fields.
- wfctl now writes to git's settings when it saves an approval.

## Verification

- A test for each `Must keep catching` and `Must let through` item in
  `approvals-carry-branch-id.md`, against a real git repository. Each caught item
  fails before the change.
- mypy passes with no default on the new argument.
- The Stop hook is timed before and after the change.

## Log

- 2026-12-15  proposed  — #1212 level 3, where wfctl compares the branch's ID
- 2026-12-15  approved  — the maintainer approved it in the #1212 design session
