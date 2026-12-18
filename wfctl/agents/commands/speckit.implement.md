---
description: Execute the implementation plan by processing and executing all tasks defined in tasks.md
allowed-tools: Read Glob Write Edit Bash(.specify/scripts/bash/check-prerequisites.sh*) Bash(git rev-parse*) Bash(git branch --show-current) Bash(git diff*) Bash(git status*) Bash(git merge-base*) Bash(git log*) Bash(git interpret-trailers --parse) Bash(wfctl corrections*) Bash(git fetch --unshallow) Bash(git remote set-head origin --auto) Bash(wfctl feature-paths*) Bash(wfctl arch context*) Bash(wfctl arch-root*) Bash(wfctl verify*) Bash(wfctl step complete*) Bash(wfctl report-block*) Bash(wfctl state-dir*) Bash(cat *) Bash(git hash-object*) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' -e '/^## Implementation$/,$d') Bash(wfctl scope check*) Bash(wfctl scope save*) Bash(wfctl scope record*) Bash(wfctl ask*) Bash(wfctl fault run*)
---

## User Input

```text
$ARGUMENTS
```

You **MUST** consider the user input before proceeding (if not empty).

Read `.agents/skills/speckit-implement/SKILL.md` (or `../skills/speckit-implement/SKILL.md` relative to this file, if `.agents/skills` isn't present) for the complete implementation workflow.

## Check the agreed scope first

Run `wfctl scope check` before the first task, on every run. It compares the
issue with what this branch agreed to deliver. If the issue changed, settle the
change before you edit any code, as
`.agents/skills/resolving-engineering-findings/references/agreed-scope.md` (or
`../skills/resolving-engineering-findings/references/agreed-scope.md` relative to
this file, if `.agents/skills` isn't present)
says. That page also says what to do when the check can't tell.

## Find the work that has to wait

Before the first task, on every run, check whether a finding, an approval, or a
dependency is still unresolved. Look in the `## In Flight` section of the
handoff, the test plan's `Assessment`, the scan files in `FEATURE_DIR/scans`,
and `tasks.md`. If you find one, read "When something is unresolved" in
`.agents/skills/resolving-engineering-findings/references/delivery-convergence.md`
(or
`../skills/resolving-engineering-findings/references/delivery-convergence.md`
relative to this file, if `.agents/skills` isn't present). Then name the tasks
that wait and the tasks that can go on before you start one. A request to
continue or to open the PR doesn't resolve a finding.

## Read this feature's design records

Follow `.agents/skills/reading-design-records/SKILL.md` (or
`../skills/reading-design-records/SKILL.md` relative to this file, if
`.agents/skills` isn't present). It owns how the list is resolved, the four
states, and how they are reported. What it does not own is when this step reads
them, which is below.

**Before executing the first task this run executes**, not while reviewing
the last. A run restarted partway through reads them again before it goes on. The records
hold the structural decisions the code is supposed to be written against; a
record read after the code exists describes whatever got built.

**A record is not a task list.** Implementing what a record decided is the tasks'
job; reading it is what keeps a task's implementation faithful to the shape that
was chosen. Do not add work because a record mentions it and `tasks.md` does not
— that is a finding for `/speckit.analyze`, not a licence to widen the change.

## Check the test plan before the first task

Read `FEATURE_DIR/test-plan.md` before executing the first task, and recompute
each row of its `Inputs` table as its contract says.

1. If a row doesn't match, or a planning file has no row, stop. Print the
   input that changed and run `/test-planning` to refine the plan, and pass it
   the ID of each open BLOCKER in `testing-review.md`, so the refinement fixes
   them too and no other finding.
   Then come back. An input that changed after the plan was written may have
   changed what the code must do, and code written against the old plan would
   pass tests that no longer show it.
2. If there's no `test-plan.md`, stop and run `/test-planning` the same way. A
   missing plan isn't a plan with nothing to test.

Once every row matches, read the plan's `Assessment` section. The testing
reviewer wrote it during `/plan-review`, and it says whether the plan the code
is about to follow is the plan that was reviewed. It is in one of three states:

1. `Pending: plan review hasn't assessed this plan yet.` Go on only when
   someone recorded that the plan review doesn't apply (using `wfctl step none
   plan.plan-review`), which writes the file
   `FEATURE_DIR/exceptions/plan.plan-review.md`. An agent can run that command
   as well as a person, so the file doesn't mean a person checked the skip.
   Read it with `cat`, and say in your report that the plan has no testing
   review. Without that file, stop and name `/plan-review`.
2. A `Reviewed: plan.md …` line that names no planned part, from a plan
   reviewed before the testing review shipped. Stop and name `/plan-review`,
   which gives the plan its first testing review. The line can't show
   whether the plan was refined after that review, by this session or an
   earlier one, so the stop doesn't depend on what this session remembers.
   If this session refined the plan and can't start a subagent, ask the
   person to start a new session that runs `/plan-review` instead. As in
   state 1, go on when `FEATURE_DIR/exceptions/plan.plan-review.md` records
   that the plan review doesn't apply. Read it with `cat`, and say in your
   report that the plan has no testing review.
3. A `Reviewed: test-plan.md (planned part) <id> on <timestamp>` line.
   Recompute the planned part in `FEATURE_DIR`, as the plan contract's
   `Assessment` subsection says:

   ```bash
   cat test-plan.md | sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' -e '/^## Implementation$/,$d' | git hash-object --stdin
   ```

   Where you can't `cd` into `FEATURE_DIR`, give `cat` the plan's full path
   instead. The bytes are the same, so the id is too.

   A different id means the plan was refined after its review, so code would
   follow obligations nobody reviewed. Stop, print both ids, and name
   `/plan-review`. If this session refined the plan and can't start a
   subagent, `/plan-review` can't review it here, so ask the person to start
   a new session that runs `/plan-review` instead. The same holds wherever
   this command checks the planned part again. A match goes on.

Anything else: stop, quote the section, and name `/plan-review`. That covers a
missing `Assessment`, a no-spec pending line on a spec-route plan, and a
verdict with no `Reviewed` line, since none of them says the plan was
reviewed.

In states 1 and 2, a plan whose testing reviewer couldn't start, which the
`Testing adequacy` row in the last `## Review` section of
`FEATURE_DIR/scans/plan-review.md` says, isn't a case for `wfctl step none
plan.plan-review`. The session that wrote the plan would then skip its
independent review, and auto-approve doesn't lift that stop. `/plan-review`
leaves `Assessment` as it is when no reviewer could start, so a plan reviewed
before the testing review shipped still carries the older line. Ask the
person to start a new session that runs `/plan-review`. Nothing checks this,
so the stop relies on the agent, as the `pre-code-testing-review` record says
(#1059).

On every run, once the `Assessment` check goes on, compare the plan's
`planned` obligations against the tags in `tasks.md`. Analyze has already run,
so nothing else catches an obligation a refinement added, and the run that
comes back from `/plan-review` didn't make that refinement itself. For each
obligation no task carries, add a test task tagged with its ID. Do the same
for an obligation whose cases a refinement added or changed after its task
was ticked, since that task wrote the earlier cases. Do both before the
completion record.

A case marked `yes` that arrives after its code is committed is replayed at
the parent of the first commit of that code, as `implementing-the-plan.md`
says. Its row records `failed before <commit>`, naming that first commit,
rather than a failure made up to fill the row. Two situations also send the
case to the maintainer, written in the row's evidence as
`escalated: <why>. Decides: maintainer`, before `passes at`, and never as an
`Escalations` entry, which would change the planned part:

1. If the replay fails on a missing import, name, file, or fixture instead of
   an assertion, try `wfctl fault run` before you escalate. If it shows the
   assertion failing, that failure goes in the row. Only if it can't, the row
   records `no failure about the behavior before <commit>: <error>` instead, and
   says why neither way worked.
2. If the plan's policy asks for a separate failing commit and grants no
   exemption for a late case, the case can't meet it, even after `wfctl fault
   run` shows the failure.

In either situation, name the case in the PR body so the maintainer sees it
before the merge. A case in both situations gets one escalation that says both.

Once the last task's work is done, and before the refactor pass below,
recompute the rows once more and handle a mismatch or a missing row the same
way. Then run the planned part check again, so a refinement made during this
run goes back to `/plan-review` rather than closing the step against a plan
nobody reviewed. The gap analysis that follows writes only under
`Implementation`, so it doesn't change the planned part, and a later wave that
shares this plan reads the same id. An `Escalations` entry for an outcome no
source states, or a level change, made while a task ran is written above the
cut, and it counts as a refinement made during this run. Both checks still
come before `wfctl step complete implement` at step 9b. An input that changed
partway through the run would otherwise go unnoticed while the completion
record closes the step against the old plan.

Each test task names the obligations it carries, as `[O1, O4]`. Write each of
those obligations' cases by `.agents/skills/test-planning/references/implementing-the-plan.md`
(or `../skills/test-planning/references/implementing-the-plan.md` relative to
this file, if `.agents/skills` isn't present), at the level its row gives and
following the repository's test conventions. A case marked `yes` under
`Fails before` is one expected to fail on the code before the change. Write
its test and see it fail on an assertion before the code that makes it pass,
commit it first where the plan's `Policy` section asks for it, and record the
evidence in the plan's `Implementation` section as you go.

## Refactor the finished diff, before it is verified

**Once the last task's work is done, and before you tick its box**, run one
behaviour-preserving pass over the branch's diff. Read
`.agents/skills/clean-code/SKILL.md` (or `../skills/clean-code/SKILL.md`
relative to this file), then follow its routing row for a finished
implementation's diff.

The front page first, not the reference alone. It carries what the pass works
under and the reference does not restate: accepted records outrank every
heuristic, the priority order that settles a conflict between two goals, and
writing in the target language's own idiom.

Before the last tick, because the tick is what `wfctl` reads as the tasks being
closed. Once every box is ticked, `implement` reads as finished wherever the
repository declares no definition of done, and wherever the declared one has
passed on the current tree. A run restarted after that tick would move on and
never come back for the pass. With one box still open, a restart returns to
`/speckit.implement`. `wfctl step complete implement` at step 9b is no later
point, because the completion record it writes is a second way of saying the
same thing. Before 9c, so that step 9c's run judges the tree the pass left
rather than the one it started from.

After the pass, run the gap analysis in `implementing-the-plan.md` over the
changed lines, and finish the plan's `Implementation` section before running `wfctl
step complete implement` at step 9b. The analysis comes after the pass because
a refactor can add or move a decision in those lines. Finishing it first
means the completion record closes the step with its evidence in place. Then
tick the last box and go on to step 9.

If step 9c fails and the fix changes production code, run the pass again over
what the fix changed rather than the whole diff. Then rerun the gap analysis
over the lines the fix changed and update the rows it affects, as
`implementing-the-plan.md` says, and run step 9c again. The fix lands after
the last tick, so without these two steps review receives code the pass never
saw and evidence that describes the code before the fix.

The baseline is the last check the tasks ran on this tree, when that check is
known and passed. Run step 9c's command as the baseline only where it is not
known, because that is a second run of the definition of done.

This lives here rather than in `speckit-implement/SKILL.md` for the reason the
host-refusal section below gives (#364). It rides inside the step rather than
being a step of its own because nothing downstream can tell whether it ran —
review sees a diff either way — which makes it a method, and
`a-repo-concern-earns-a-step-hook-or-method` keeps methods out of the pipeline.
That record's third kind, a boundary hook, is refused for a narrower reason:
spec-kit's `after_implement` hook fires at step 11, after the completion
record and after `wfctl verify`, so a pass there would change the tree that
the verdict describes. A pass that selects nothing is a finished pass. Its
report still says what it inspected.

## Run the light list at step 9c

Step 9c of the skill runs `wfctl verify`. This step replaces it: run `wfctl
verify --light` instead, and report its verdict the way step 9c says.

A light list runs a subset of the definition of done, such as the tests for
the files the branch changed, in seconds rather than the full suite's minutes.
A light pass at HEAD finishes `implement`. The full run happens once, after
every review group has reviewed HEAD, when the pipeline names `/full-verify`.
Running the full list here would repeat it after every review fix.

If `wfctl verify --light` refuses because the repository declares no
`verify_light`, it exits 1 without running anything and prints a notice
naming the two choices. Run `wfctl verify` then, the way step 9c says. A
repository that set `verify_light` to an empty list gets a full run from
`--light` itself, so nothing more is needed there.

If the light list is malformed, `wfctl verify --light` prints each problem
under `✗ wfctl.json:` and exits 1 without running anything. Run `wfctl verify`
then, and report the problems, since `wfctl.json` is the repository's to fix.
Until it's fixed, wfctl reads the branch as having no light list and asks for
the full one.

This lives here rather than in `speckit-implement/SKILL.md` for the reason the
host-refusal section below gives (#364).

## Resolve a failing check or a finding

When a check fails during a task, or anyone reports something wrong with the
change, resolve it by
`.agents/skills/resolving-engineering-findings/SKILL.md` (or
`../skills/resolving-engineering-findings/SKILL.md` relative to this file, if
`.agents/skills` isn't present) before the next fix.

## Record the step complete through wfctl

At step 9b, run `wfctl step complete implement` instead of writing
`checklists/implement-complete.md` yourself.

The command writes the completion record with a copy of `tasks.md` as it is
now. wfctl compares the task list against that copy every time it reads the
pipeline, so a task added after this point reopens the step. A record written
by hand has no copy, and it closes the step only once every box is ticked. As
a result, work done outside this skill and left unticked would read as
unfinished.

Run it once the last task's work is done and the refactor pass above has run,
whether or not every box is ticked, and before step 9c. The copy accepts every
task still incomplete in it as finished, so a copy taken earlier would accept
work that was never done.

A story reopened by a re-run of `/speckit.tasks` can show every task as new
work, since that skill writes every box unticked. Before redoing a task the
copy held ticked, check whether its work is already in the tree, and tick it
if it is.

A story whose completion record holds no copy reopens on any incomplete task,
and `wfctl status` says so beside `implement`. Every record written before
wfctl took a copy is one of these, and so is a record written by hand or one
wfctl cannot read. Most of these stories shipped with work done outside the
skill. Check each incomplete task against the tree before redoing
it, tick the ones whose work is there, and run `wfctl step complete implement`
once the rest are done.

If the command refuses, stop and report its message. Writing the file by hand
is not a fallback. A refusal means the record would say something false: there
is no feature directory or no `tasks.md`, or a step before `implement` is still
current. The message names that step, such as `decompose` when the delivery
plan is missing, and that step runs first.

This lives here rather than in `speckit-implement/SKILL.md` for the reason the
host-refusal section below gives (#364).

## Report a host refusal, whichever task hits it

Here rather than in `speckit-implement/SKILL.md` (#364): that file is
spec-kit-derived, and an in-place edit is reverted by the next upstream pull
with no conflict to notice — the same reason `reading-design-records` above
lives in this wrapper rather than there.

A task that closes an issue, comments, pushes, or opens a PR can be refused by
your own host — Claude Code's auto-mode classifier and its equivalents on
other hosts — before wfctl's own process ever starts. wfctl records nothing in
that case, because there is nothing for it to see: no exit code, no stderr, no
invocation. Report it yourself:

```bash
wfctl report-block <action> --reason "<what your host said>"
```

`<action>` is a short name for what was refused — `issue-<verb>` for a tracker
write (`issue-close`, `issue-comment`), which is the name `wfctl issue` records
when that write succeeds, or `push`. It holds the step this task belonged to, so
`implement` reports unfinished rather than done with a write nobody made. A
later successful `wfctl issue` write lifts the hold by itself; a person who takes
the action outside wfctl lifts it with `wfctl report-action <action>`.

Do not route around the refusal — `gh` directly, or any other client. The host
is the only gate on these actions, and wfctl keeps none of its own.

