---
name: pre-open
description: Run the checks that need the final branch with `wfctl pre-open`, fix each problem it lists to fix, and leave each problem that needs a person for the user or the PR body. Use when `wfctl status` names `/pre-open`, after every review group has reviewed HEAD and before writing a PR body.
compatibility: 'Requires wfctl to be installed'
---

# Pre-open checks

The pipeline names this step once every review group has reviewed HEAD. The
checks here read the branch that will open, after the review groups committed
their fixes. `wfctl pre-open` runs every check, prints every problem together,
and records what it found. The step reads that record, not your report, so
running the command is the only way to finish the step.

## 1. Commit first

Commit any uncommitted change before you run the checks. A result recorded on a
tree with uncommitted changes reads stale, and the step asks for another run. So does a
result recorded before an edit to the test plan or the agreed scope.

## Go through the agreed criteria

Read `agreed-scope.md` in the folder `wfctl feature-paths` prints, or the issue
when nothing is saved. For each acceptance criterion in it, say whether it's
met and by what evidence, such as a test, a command's output, or a walkthrough.
A criterion with no evidence is open, even when every check passes. If the
agreed outcome needs it, go back and finish it. Otherwise leave it open and
name it in the PR body. `.agents/skills/resolving-engineering-findings/SKILL.md`
step 9 says when the work is enough.

## 2. Run the checks

```bash
wfctl pre-open
```

Report what it printed, word for word. Problems are grouped by who acts on
them: `✗ to fix` first, then `⚠ needs a person`.

## 3. Fix each problem to fix

Each problem under `✗ to fix` says what to do in its own lines, such as an `rm`
that deletes a design exception a record now answers. Do what the lines say,
commit any change to the repository, and run `wfctl pre-open` again. A
problem that needs a code fix is resolved by
`.agents/skills/resolving-engineering-findings/SKILL.md`. Repeat
until nothing is left to fix. An exception lives in the spec folder, which the
repository doesn't commit, so deleting one usually leaves nothing to commit. If
`git status` shows the deletion, commit it.

A problem headed `import check: an import breaks the Context Map` comes from
the trunk's copy of the import check, and the lines under it are what that
script printed. Usually a module imports another context's module instead of
its package. Fix it the way the script says, such as by moving the code into
the importing context or importing the name from the package, then commit.
Don't edit the import check script, and don't add a baseline line to make the
problem go away. The trunk's copy is what runs, so an edit to the branch's copy
changes nothing here, and a new baseline line only turns the problem into one
that needs a person. When the script says a baseline line matches no import or
places nothing, and tells you to delete it, delete it and commit the change.
A fix that removes an import, or
moves a module into its package, leaves its baseline line behind, and a
deletion needs nobody's approval.

A problem headed by a `✗ acceptance-coverage` line, or one about a test plan,
is yours. Add the obligation it asks for to `test-plan.md` with `/test-planning`,
or fix the number it names. If the criterion itself shouldn't be delivered, ask
the maintainer to amend the issue, since only they can remove it.

A `✗ stale-walkthrough` line means a walkthrough ran on older code or hasn't
run. Run every one you have the means and authority to run, and write the
commit in its `Case evidence` row. Write `ran at` only when the whole case ran.
If something outside your authority blocks one, rewrite the row without `ran
at` to say what stays unverified, what blocks it, what that means for the
change, the next action, and `Decides: <who>`. It then reads `⚠` on every run
until it runs or that person accepts the risk, and the PR body names it.

A commit after the reviews makes them stale too, so the order after a fix that
commits is `wfctl verify --light` (or `wfctl verify` if the repository
declares no light list), the review groups, `/full-verify` when the pipeline
names it, and then this step. `wfctl status` names each one in turn.

## 4. Leave each problem that needs a person

You can settle one problem here yourself. `agreed scope not recorded` means the
branch never saved the issue's text. Read "Before you save the issue's text" in
`.agents/skills/resolving-engineering-findings/references/agreed-scope.md`, run
`wfctl scope save` with the id that section has you get first, and then run
`wfctl pre-open` again. If the save refuses because the issue changed, read it
again. If it refuses for another reason, the maintainer decides, so leave the
problem for them. For `agreed scope changed`, run `wfctl scope check` to see the
changed lines. For `agreed scope not
checked`, do what
`.agents/skills/resolving-engineering-findings/references/agreed-scope.md` says
for the state the lines name.

You can't settle a problem under `⚠ needs a person`, such as a record nobody has
accepted. An `approve-imports` problem is another: the branch widens what the
import check lets through, for example with a new baseline line, and nobody has
approved it. Only the user keeps a widening, by running `wfctl arch
approve-imports`. You can drop one instead, by reverting it and making the
change another way, and then the problem is one you fixed. The group's last
line says what happens next:

1. `ask the user before opening the PR`: auto-approve is off. Stop, and ask the
   user about each problem. Don't open the PR until they have ruled on it.
2. `auto-approve is on, so this goes in the PR body`: the step is done, unless
   a `⚠ the tree has uncommitted changes` line follows. In that case, commit and
   run `wfctl pre-open` again first. When you write the PR body, name each
   problem's subject there, as
   `.agents/skills/opening-a-change` Step 4 says. `wfctl check-body` reports a
   subject the body leaves out.

## 5. When the checks can't finish

`✗ the pre-open checks couldn't finish` means a check couldn't reach an answer,
such as a `git` call that failed or timed out. Running it again rarely helps.
Stop and tell the user what it printed.

## 6. Hand back

Invoke `speckit-orchestrate` once the step reads done or a problem is left for
the user. Whether the pipeline goes on is the payload's answer, not this
skill's.
