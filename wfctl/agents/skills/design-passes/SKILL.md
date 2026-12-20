---
name: design-passes
description: 'Run the design passes on a change that bypasses Spec Kit, such as a bug fix or a copy edit, before any code is written. Asks whether the change needs a spec, reads the accepted records and the domain model, writes a failing test first, and ends with a refactor pass. Use when a handoff says the change does not go through the spec pipeline.'
allowed-tools: Read Glob Bash(cat *) Bash(git hash-object*) Bash(sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' -e '/^## Implementation$/,$d') Bash(wfctl feature-paths*) Bash(wfctl review findings*) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(wfctl scope check*) Bash(wfctl scope save*) Bash(wfctl scope record*) Bash(wfctl ask*) Bash(wfctl fault run*)
---

# Design passes

## Overview

Every change runs the design passes. A change that goes through the spec
pipeline runs them in `.agents/skills/design-levels` and `/speckit.implement`.
A change that bypasses the pipeline, such as a bug fix or a copy edit, runs them
here, before any code is written.

This skill has no design method of its own. Each pass calls the skill that
already does that work, so changing a pass means editing one place.

It ends before the PR is opened. `.agents/skills/opening-a-change` takes it from
there, and its template's "Needs a spec?" section repeats the answer from step 1.

## When to use

A handoff's route line sends the change here, `/start-session` finds the spec
question unanswered, or you are about to start coding a change and no route was
stated. Step 1 is where the question gets its answer, so run at least step 1
whenever the branch has no spec folder and no recorded "no". If the change is
already going through the spec pipeline, run `.agents/skills/design-levels`
instead.

## Check the agreed scope first

Run `wfctl scope check` before the first pass. It compares the issue with what
this branch agreed to deliver. If the issue changed, settle the change before
you go on, as
`.agents/skills/resolving-engineering-findings/references/agreed-scope.md`
says. That page also says what to do when the check can't tell, and when no scope
is recorded. Save the scope here rather than leave it to step 4, which skips
`/test-planning` when the plan is already reviewed.

## The passes

### 1. Ask whether the change needs a spec

Before touching any code, answer yes or no by asking the three spec questions
below. The change needs a spec when the answer to any one of them is yes, and
it needs none only when you asked all three and every answer is no. They are
questions about the change, not code tests to run.

**Behavior: does the change alter behavior?** A user sees something new or
different, or the change adds state that persists between runs. Examples are a
new command, flag, or option; output that reads differently; a new file wfctl
writes or reads; a new field in a file or payload; and a new key in
`wfctl.json`. This is level 1 in `.agents/skills/design-levels`, and a spec is
where level 1 gets written down and clarified before anyone builds against it.
Fixing behavior so it matches what is already documented doesn't count, since
the intended behavior is already written down.

**Design decision: does the change make an architecturally significant
decision?** Michael
Nygard's test, quoted in Richards and Ford, *Fundamentals of Software
Architecture* (ch. 19, p. 284), names five categories a significant decision
affects:

1. Structure, such as adding, removing, merging, or splitting a component, or
   moving code across a module boundary.
2. Nonfunctional characteristics, such as what has to stay true about safety,
   durability, latency, or recovery under a stated condition.
3. Dependencies, such as adding a dependency, or reversing which side depends on
   which.
4. Interfaces, meaning a published contract and how it is versioned or
   deprecated. A contract is published when it is used by code you can't update
   in the same change (Martin Fowler, "Published Interface"). In wfctl that is
   `wfctl status --json`, a command's flags and output, a file format another
   tool reads, a hook, and anything a consumer repo or another agent parses. A
   private helper's signature is not one, since a rename updates every caller.
5. Construction techniques, such as how the system is built, tested,
   packaged, or released.

A category alone isn't enough. The decision also has to be expensive to
reverse, and each option has to give up something real. Klaus Iglberger (*C++
Software Design*, Guideline 1, quoting Ralph Johnson) defines architecture as
"the aspects of your software that are among the hardest things to change in
the future", and Ford, Parsons, Kua, and Sadalage (*Building Evolutionary
Architectures*, ch. 1) add that "each choice offers significant trade-offs". A
change that is in a category and cheap to undo, such as one more pytest marker
or a CI step you could revert in one commit, is a no to this question.

A change that adds, removes, loosens, or tightens a security control is a yes
to this question, however small. A security control is a check that keeps an
action with a person or keeps an untrusted input out, such as the worktree
guard's refusals or the terminal check on `wfctl review sign-off`. The change
falls in the second category, since it changes what has to stay true about
safety. It's also expensive to reverse: a loosened control can let through an
action that can't be undone, such as an accepted record or a merged PR, and a
tightened one can refuse ordinary work, as the accept check did to commit
messages after #769. A yes sends the change to `/speckit.brainstorm`, where
level 2 writes the control's threat model before any code. A change that leaves
what the control refuses and lets through unchanged, such as a rename, isn't
one of these.

**Ownership: does the change move ownership?** Which side computes a value, holds a
piece of truth, or owns an abstraction changes. Iglberger (Guideline 9) calls
moving an abstraction to the other side "a reassignment of ownership", because
the side that owns an abstraction is the one every other part depends on. Having
the worktree guard read a file it didn't read before, or moving a decision from
the agent to wfctl, are both examples.

Size isn't one of the questions. A two-line change can move ownership, and a
thousand-line change can stay inside one module. "It's small" or "it's a bug
fix" is not a reason.

A change with three no answers can still make a design choice, such as
how two functions depend on each other or whether to use a pattern like
Strategy. Iglberger places that choice at the design level rather than the
architecture level, so step 3 below records it, and it doesn't need a spec.

The reason answers the questions by name. The sources draw the line
differently: Iglberger by size, Nygard by what a decision affects, and
`design-levels` by how expensive it is to reverse. So the answer says which
question decided it, in words a reader can follow without this skill open, and
a reviewer can check each answer against the diff:

- A yes names the question answered yes and what in the change makes it so:
  "Behavior change: adds a `review` step to `wfctl status`".
- A no answers each question: "No behavior change: the output already
  documents this case, and the code didn't match it. No significant design
  decision: one function changes. No ownership change: nothing moves between
  components."

**When the answer is yes,** stop here and run `/speckit.brainstorm`. That
command doesn't send the change back to this skill, so a yes never loops. A yes
writes no file, since the spec steps the branch runs are the evidence for it.

**When the answer is no,** record it before any code, so `wfctl status` skips
the spec steps and points the branch at implement and review. The command writes
the reason to the branch's spec folder:

```bash
wfctl spec none --reason "No behavior change: … No significant design decision: … No ownership change: …"
```

Copy the same reason into the PR's "Needs a spec?" section at hand-off.
`wfctl check-body` fails a PR whose body doesn't carry it.

**When a later pass answers a question yes,** the answer changes to yes. This
usually happens in step 2, when a boundary turns out to move, or while writing
the code. Delete the file `wfctl spec none` wrote, which `wfctl status` names,
and run `/speckit.brainstorm`. Richards and Ford (ch. 2) say architecture and
design have to stay in sync, so a finding at a lower level reopens the higher
one rather than being worked around in the code.

### 2. Level 2: records, domain model, and boundaries

Read the decisions in force with `wfctl arch context`, and the domain model under
`domain/` in the folder `wfctl arch-root` prints. A small fix is the change least
likely to check either one, and without this step it can redraw a boundary the
model already settled.

1. If the change alters what a modeled term means, run
   `.agents/skills/model-the-domain` first. If an accepted record or spec
   already settles the new meaning, skip the round and update the domain page as
   `.agents/skills/model-the-domain/references/evidence.md` says in *Keeping an
   accepted page current*.
2. Ask step 1's design-decision and ownership questions again against what you just read: whether the change
   redraws or edits a boundary, such as who owns a piece of truth, a published
   contract, a data boundary, or a deployment relationship.
   - If it does, the answer to step 1 is now yes. Follow step 1's "When a later
     pass answers a question yes".
   - If it stays inside an existing boundary, write nothing. Don't run
     `wfctl arch none` on this route, since the answer in step 1 already
     records that the change needed no spec.

### 3. Level 3: structural choices

If the change makes a structural choice with more than one credible option, such
as a new shape for a function's inputs or a pattern, write a record with
`.agents/skills/software-design-decisions`. A fix with one obvious shape writes
nothing.

### 4. Test first

Run `/test-planning` first when the change has no test plan yet. A plan that
already has a `Reviewed: test-plan.md (planned part)` line was planned already,
so skip `/test-planning` unless a row of its `Inputs` table no longer matches,
recomputed as the plan contract says. A changed input means the plan needs
refining first, and that refinement gets the ID of each open BLOCKER in
`testing-review.md`, as item 2 below says, since it spends the plan's one
refinement, whether or not a BLOCKER is open. Otherwise follow the paragraphs
on a restarted session and on recomputing the planned part below, which say
whether the plan goes on, needs a review, or owes its one refinement. A session
a person started to run the testing review on a plan goes straight to the
reviewer below, even when an `Inputs` row no longer matches, since a
`/test-planning` run would make it the plan's author. The reviewer reports the
mismatch as a BLOCKER, so code doesn't start from that plan. `/test-planning`
writes `test-plan.md` in the spec folder at the depth this change calls for: a
light plan for a localized fix, or an exemption claim naming the testing policy
rule for a change with nothing to run. The plan says which test to write and
which existing tests already cover the rest, so the test below is chosen from
what the change must show rather than from what is easy to write. A new plan's
`Assessment` reads "Pending: the testing review hasn't assessed this plan yet."

Then have an independent reviewer read the plan before any code. Start the
testing reviewer in a fresh context, such as a subagent, with
`.agents/skills/testing-review/SKILL.md`, and tell it to run the pre-code mode
on the spec folder. It writes `testing-review.md` and the plan's `Assessment`
section, and it never edits the plan. A session that wrote or refined the
plan never runs the review itself. If the host can't start a fresh context,
stop before code, tell the person no reviewer could start and why, and ask
them to start a new session that runs the testing review. A session that
didn't write or refine the plan runs the review in place, once a person in it
asks for it, as the testing review skill's `### Independence` says. Auto-approve doesn't lift this stop, and the same
holds wherever this step or step 5 runs the reviewer again, where the stop
comes before the refactor instead.

Record each round's findings, here and wherever this step or step 5 runs the
reviewer again, as the testing review skill's `### Recording the round` says.
A reassessment is a round of its own, so record it too:

1. Once the review finishes, run
   `wfctl review findings --report testing-review --file <table>`, with the
   table `[]` when nothing is decided yet.
2. Before a reviewer overwrites the report, run it again with what was decided
   about each finding, such as the ones `/test-planning` fixed.

What happens next depends on the review's open BLOCKER findings:

1. With no open BLOCKER, the change goes on to the failing test. MAJOR and
   MINOR findings stay open in the report and the PR body names them. Tell
   the person about any open finding that names who decides it before you
   write the failing test, since its answer can change what the test shows.
2. With an open BLOCKER, run `/test-planning` once with the IDs of the open
   BLOCKERs, then have the testing reviewer reassess, and tell it this run
   follows the refinement. A
   reassessment with no BLOCKER open, counting any it found for the first time,
   goes on to the failing test. A MAJOR it leaves open gets no second refinement
   here, since each refinement needs its own review, and the PR body names it.
3. With a BLOCKER still open after that reassessment, stop before code. Tell
   the person each open finding and who decides it, as its `Decides` field
   gives. A finding with no `Decides` is the maintainer's to decide. A finding
   one refinement couldn't fix is usually a person's to decide. The plan's
   `Assessment` keeps the BLOCKER, so a restarted session meets the same stop.

A person lifts the stop by answering it: the person its `Decides` names, or the
maintainer, in this session's conversation, or in an issue comment whose text
and author the person at this session confirms, since `wfctl issue view`
doesn't show comments. Record the answer under the plan's `Open clarifications`
as an `answered:` line with the person, the answer, and where they said it, as
the plan contract says, since the reviewer can't read the conversation. An edit
to the issue body doesn't count on its own, since `wfctl issue view` doesn't
show who edited the body, and anyone who filed a public issue can edit it. Then
run `/test-planning` with the person's answer and the ID of each open BLOCKER in
`testing-review.md`, and have the testing reviewer reassess. When a person
lifts the stop, tell the reviewer the run follows the refinement, since the
answer is what that refinement used. An answer doesn't lift the stop for an
exemption outside the policy, since the testing policy needs the maintainer's
exception in an accepted record that the plan cites. Ask the maintainer for
that record, or for the claim to be dropped. A record doesn't close it while
the last `accepted` line in its `Log` is the agent's, which reads `by the agent
under auto-approve, with no person asked`, since no person has accepted it yet.

With an open BLOCKER and the planned part matching the `Reviewed` line, a
restarted session tells whether its one refinement is spent from the report's
`Review type` line. The reviewer writes `Review type: re-review` whenever an
earlier report exists, and writing the cases changes the planned part too, so
neither the label nor a changed planned part id shows that a refinement ran.
The refinement is spent only when the line ends `after the refinement`, which
the reviewer writes when it's told the run follows one. Otherwise the
refinement is still owed, so run `/test-planning` once with the IDs of the
open BLOCKERs and then the reassessment, as item 2 says.

Before writing the failing test, recompute the planned part, as the plan
contract's `Assessment` subsection says, and compare it with the `Reviewed`
line. Don't go on while `Assessment` reads `gaps` with an open BLOCKER and its
`Reviewed` line matches the planned part, so a restarted session meets the same
stop. A planned part that doesn't match means the plan changed since its review,
so the testing reviewer reassesses it first. Before any case is written, only a
refinement changes the planned part, so tell the reviewer this run follows the
refinement. A session restarted between `/test-planning` and the reassessment
then records the refinement as spent, the same as a session that kept running.
An `Assessment` with no `Reviewed: test-plan.md (planned part)` line, such as
the pending line, means the review hasn't run, so run the testing reviewer
first. A report's existence isn't a pass, and `adequate` doesn't mean the tests
pass. Both say only what the reviewer found.

Then write the plan's cases by
`.agents/skills/test-planning/references/implementing-the-plan.md`, and see a
failing test before the code that fixes it. Commit the test first where the
plan's `Policy` section asks for it. For a bug, the test reproduces the bug,
and it's the plan's case marked `yes` under `Fails before`. The test has to
fail on an assertion about the bug, not on a missing name, and its
`failed at <commit>` or `failed before <commit>` goes in the plan's
`Implementation` section.
For a change the plan claims the exemption for, say so and move on. When no
testing policy applies, there's no rule to claim an exemption under, so for a
copy edit or another change with nothing to run, say so and move on.

### 5. Refactor

Once the change works, recompute the planned part again and compare it with
the `Reviewed` line. Writing the cases can change the plan above `Assessment`,
such as an escalation for an outcome no source states, or a change to an
obligation's `Level`. A planned part that doesn't match means the testing
reviewer reassesses it before the refactor. With no BLOCKER open, go on to the
refactor. With an open BLOCKER, run `/test-planning` once with the IDs of the
open BLOCKERs and have the reviewer reassess, telling it the run follows the refinement. With a
BLOCKER still open after that, stop before the refactor and tell the person
each open finding and who decides it, as item 3 of step 4 says.

A restarted session tells where it is in that loop from the plan and the report.
Writing the cases leaves no BLOCKER open, since step 4 went on to code only
without one. So a planned part that doesn't match while the report holds an open
BLOCKER means step 5's refinement ran, and the reassessment is told it follows
the refinement. With the planned part matching and a BLOCKER open, read the
`Review type` line as step 4 says: `after the refinement` means stop before the
refactor, and no marker means run `/test-planning` once first, with the IDs of
the open BLOCKERs.

Then make one behavior-preserving pass over the diff with
`.agents/skills/clean-code`. Add `.agents/skills/pattern-selection` when a
pattern name comes to mind, in any language, and
`.agents/skills/python-package-layout` when the change creates a Python
package, changes what one exports, or splits a module inside one. Each refactor
is its own commit, so a reviewer can see that behavior didn't change. If there
is nothing to refactor, say that.

Then run the gap analysis in `implementing-the-plan.md` over the changed
lines, and finish the plan's `Implementation` section before step 6 hands the
change off. The analysis comes after the refactor because a refactor can add
or move a decision in those lines. This route has no completion record, so
this is the last point before a reviewer reads the section. A later fix, such
as one for a review finding, updates the section as `implementing-the-plan.md`
says.

Resolve a failing check or a finding by
`.agents/skills/resolving-engineering-findings/SKILL.md` before the next
fix.

### 6. Hand off

Open the change with `.agents/skills/opening-a-change`. The "Needs a spec?"
section repeats the answer from step 1, and `wfctl check-body` fails a body that
leaves it empty, writes N/A, or gives a yes or no with no reason.

## Verification

- [ ] The spec question was answered before any code was edited, and the reason
      answers each of the three spec questions by name.
- [ ] A no was recorded with `wfctl spec none` before any code, and the PR's
      "Needs a spec?" section carries the same reason.
- [ ] A yes went to `/speckit.brainstorm` and ran none of the passes below.
- [ ] A question answered yes after the answer was no deleted the `wfctl spec none`
      file and went to `/speckit.brainstorm`.
- [ ] `wfctl arch context` and the domain model were read before step 2 decided
      anything.
- [ ] A change inside an existing boundary wrote no file under the arch root.
- [ ] `test-plan.md` was written before any code.
- [ ] The testing reviewer assessed the plan before any code, and no BLOCKER
      was open when the failing test was written.
- [ ] Each case marked `yes` under `Fails before` had its test seen failing
      before the fix, committed first where the plan's `Policy` section asks
      for it, and the plan's `Implementation` section records its
      `failed at <commit>` or `failed before <commit>`.
- [ ] The plan's `Implementation` section was finished after the refactor and
      before the hand-off, and updated after each later fix to production code.
