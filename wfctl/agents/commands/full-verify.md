---
description: Run the full definition of done once before the PR, by running `wfctl verify` and reporting the verdict.
---

## User Input

```text
$ARGUMENTS
```

The pipeline names this command once every review group has reviewed HEAD and
the branch has only a light pass there. A light run checks a subset after each
review fix, and the PR needs one full run of the `verify` list, so this command
runs it. Run this one command and nothing else that writes.

## 1. Run the full list

```bash
wfctl verify
```

Report the verdict line it printed, word for word, and every failed command
under it.

## 2. When it passes

The `full-verify` pass under `review` now reads done, and `pre-open` comes
next. Go to section 4.

## 3. When it fails or is inconclusive

A failed full run is a problem the light runs missed. Fix it by
`.agents/skills/resolving-engineering-findings/SKILL.md` and commit the fix.
The fix is new code nobody has reviewed, so the branch goes back through the
same order it took the first time:

1. Run `wfctl verify --light`, which finishes `implement` again. If it
   refuses because the repository declares no light list, or because the
   list is malformed, run `wfctl verify` instead.
2. Run the review groups on the fix.
3. Hand back to `speckit-orchestrate`, as in section 4. If the PR isn't open
   yet, the pipeline names this command again for the full run. If it's open,
   the light pass is enough, since CI runs the full suite on every push, and
   the pipeline goes on to `pre-open`.

An inconclusive run means the tree changed while the suite ran. Commit or set
aside what changed, and run this command again.

Don't re-run `wfctl verify` without a change in between. While nothing changes,
`speckit-orchestrate` names this command again, and its stall count stops a run
that keeps failing on the same commit.

## 4. Hand back

Invoke `speckit-orchestrate`. Whether the pipeline goes on is the payload's
answer, not this command's.
