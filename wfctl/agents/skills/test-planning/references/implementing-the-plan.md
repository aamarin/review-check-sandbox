# Implementing the test plan

This page is for the agent that writes the code, not the one that writes the
plan. It says how to turn each case in `test-plan.md` into a test, how to show
the test failed for the right reason, and what to record in the plan's
`Implementation` section so a reviewer can check it. The spec route reaches it
from `/speckit.implement`, and the no-spec route from step 4 of the design
passes.

How to write a good test in any repository, such as which level it belongs at,
what it asserts, and when to use a test double, is in `clean-code`'s
`references/tests.md`. Read it before the first test. This page doesn't repeat
it.

## What you start from

The plan lists obligations, each a behavior a source states, and cases, each a
test that shows one or more obligations. Each obligation's `Level` says where
its cases go. Each case's `Test` is either `new: <what it does>` or an existing
test as `path::name`. `Fails before` is `yes` when the case is expected to fail on the
code before the change, which covers a regression and every new case for
behavior the change adds or fixes.

Write each case at the level its obligation gives. If you find that level
can't show the behavior, such as a unit test for something that only happens
across a subprocess, write it at the level that can, change its obligation's
`Level` in `Obligations`, and give the reason in the case's `Case evidence`
row. The new level applies to every case the obligation names, so check that
each of them can be written at it. If one of them can't, give it its own
obligation at the level it needs, which is part of the same refinement. If a
case turns out to need an outcome no
source states, don't pick one. Add an entry to the plan's `Escalations` with
who decides it, and leave the case unwritten until they do. Both edits sit
above the plan's `Assessment`, so each one is a refinement. On the spec route
implement sends the plan back to `/plan-review`, and on the no-spec route the
testing reviewer reassesses it, as step 5 of the design passes says.

An obligation's expected outcome can be private. If the outcome reads `the
maintainer has the outcome`, ask the maintainer for it before writing the test,
and never infer it. Keep it out of the plan, since `wfctl store specs` pushes
that file: the case's row gives only its IDs and commits, with no test name and
no failure line. Don't push the failing test before the fix, since the test
describes the weakness.

## Write each failing test before its code

For each case marked `yes` under `Fails before`:

1. Write the test.
2. Run it and read the failure. It has to be an assertion about the behavior
   the case shows, such as an expected value that doesn't match. A failure from
   a missing import, an undefined name, a missing file, or a broken fixture
   isn't evidence, because it shows only that something didn't exist yet.
3. If the code under test doesn't exist yet, add the smallest stub that does
   exist and gives a wrong result, such as a function that returns an empty
   list, and run the test again.
4. Commit the test, with the stub if you needed one, before the code that
   makes it pass, when the plan's `Policy` section names a testing policy that
   requires it. Otherwise the test can share a commit with its code.
5. Write the code, run the test until it passes, and commit.
6. Record the failure line in the case's row. A test committed failing is
   `failed at <commit>`, naming its own commit. A test that shares a commit
   with its code is `failed before <commit>`, naming that shared commit.

A case marked `yes` can also arrive late: a case a refinement adds after its
code is committed. Its test can't come first, so replay it instead:

1. Find the first commit of that code. When the code spans several commits,
   that commit's parent is the last one that holds none of it, so a later
   commit's parent can pass the test or fail it on half the code.
2. Check out that parent, restore the test from the branch, and run it.
3. Record the failure you see there as `failed before <commit>`, naming the
   first commit of that code.

If the replay fails on a missing import, an undefined name, a missing file, or
a broken fixture instead of an assertion, it isn't evidence, for the same
reason as when you write a failing test first. A stub can't help here, because
it would have to be committed before the code. Try `wfctl fault run` next, as
"Show the failure before you escalate the order" says below. If it shows the
assertion failing, put that failure line in the row, with the commit the run
used. Only if it can't, record the error you saw as `no failure about the
behavior before <commit>: <error>`, and escalate the case to the maintainer in
its row, saying it has no failure to show and why neither way worked, such as a
repository that declares no fault command.

If the plan's policy asks for a separate failing commit and grants no
exemption for a late case, the case can't meet it. Its row says the case came
after the code and why, and escalates the case to the maintainer, who decides
whether the evidence is enough. Don't claim an exemption the policy doesn't
grant. The case still needs that decision even after `wfctl fault run` shows the
failure, since the run shows that the test can fail and not that it came first.

**Show the failure before you escalate the order.** The maintainer needs to see
that the test can fail, so show its assertion failing without the behavior. Use
the replay above, or commit your work and remove the behavior with `wfctl fault
run`, which applies a patch to a copy of `HEAD` and runs the tests there. Put
the result in the row, and then ask the maintainer for the exception. If
neither way works, such as a replay that stops on a missing import in a
repository that declares no fault command, say why in the row and ask without
it. Don't rewrite commits or ask for a full review because of the test's order.
The exception isn't granted until the maintainer answers.

In either situation, write the escalation in the row's evidence as
`escalated: <why>. Decides: maintainer`, before `passes at`, and name the case
in the PR body so the maintainer sees it before the merge. Don't add an
`Escalations` entry. The question comes after the code, and an entry above
the plan's `Assessment` would read as a refinement nobody reviewed, the same
as the gap analysis's rows. A case in both situations gets one escalation that says
both. For example, the row for a case the policy can't take:

```markdown
| C6 | tests/test_status.py::test_stale_tasks_stop_implement | failed before 2b3c4d5: `AssertionError: 'stale' not in '...'`; came after its code when a refinement added it; escalated: the testing policy asks for a failing commit and grants no exemption for a late case. Decides: maintainer; passes at 9f8e7d6 |
```

When two or more `yes` cases share the code that makes them pass, write and run
all their failing tests before that code, and commit them together where the
policy asks for a separate commit. Otherwise the code for the first case turns
the second test green before it ever fails. Each case's row names the same
commit with its own failure line.

Write the test and see it fail before the code on every repository, since a
test written after the code can pass without ever having failed. Whether the
failing test also gets its own commit is the repository's choice, and the
plan's `Policy` section says which testing policy applies. wfctl's own policy
requires the separate commit, and a repository with no testing policy doesn't.

The separate commit is the stronger evidence, because the commit holds the
failing test on its own and anyone can see the failure there. For
`failed before <commit>`, a replay runs at the commit's parent with the test
restored from the commit, taking the test from the branch for a case that came
after its code. That replay shows the failure only when the code under test already
existed there, so a failure seen against a stub that was never committed can't
be replayed, and the row says so. The post-code reviewer doesn't replay either
form in the shared tree. It judges the failure line against `git show` on the
commit and marks the claim not replayed, until #880's isolated execution can
run it. In #947, a
test and its code shared one commit in wfctl, and splitting it later would
only have shown the test failing on a missing module.

A new case for behavior the change keeps, such as a test added around code the
change moves, can't fail before the change. Its row says "can't fail before"
and why, rather than naming a commit. Don't contrive a failure to fill the
row.

## Reuse the tests the plan names

A case that names an existing test runs it as it is. If it passes, its row says
`reused, unchanged`.

If the change alters what that test expects, it's now a changed test, and a
changed expectation is the one edit that can make a test agree with the code
whatever the code does. Edit it only when an obligation states the new value,
and record it as `changed for <obligation>` with the old and new expectation.
When no obligation states it, escalate instead of editing.

## Find what the changed code leaves untested

Once every case passes, run the coverage tool on the tests the change touches,
and read what it reports for the changed lines only: the lines this branch adds
or changes, from `git diff` against where the branch started. Use branch
coverage where the tool has it, since a line that ran can still hide a decision
whose other side never did. The command comes from the repository's own
instructions or its testing policy. If the repository has no coverage tool,
read each decision in the diff by hand and say so.

A decision a test reached on one side only, such as a permission check tested
on its allowed path and never on its denied one, still has a branch no test
took. For each decision in the changed lines with a branch no test took, pick
one:

1. Add a supplemental case when the decision carries risk, such as a business
   rule, a permission check, a state change, or failure and recovery. Give it
   a new case id and record it as a row in `Implementation`'s `Case evidence`,
   naming the obligation it shows. The code it tests is already committed, so
   its row says "can't fail before" with that reason.
2. Write `no test` with the reason, such as a branch no caller can reach.
3. Escalate it when the expected outcome isn't stated anywhere. Write the
   question and who decides it in the gap's own row, not to the plan's
   `Escalations`. Don't write a test that confirms what the code does today,
   since the test would then confirm a rule you made up.

Everything the analysis writes goes under `Implementation`, below the part of
the plan the testing review recorded. The analysis runs once the code exists,
and a row it added above `## Assessment` would read as a refinement to every
later check, including the next wave of a decomposed feature, which shares
this plan.

There is no coverage target. The analysis exists to find untested decisions in
this change, and a number for the whole repository says nothing about them.

## Record the evidence as you go

The plan's last section, `Implementation`, is yours. If the plan has no such
heading, because it was written before the section existed, add it at the
end. The contract,
`plan-contract.md`, gives its shape. Write each row in `Case evidence` when you
commit its test, not at the end, so a session that restarts partway sees what
is already done. Each test row names the test, its `failed at <commit>` or
`failed before <commit>` and the failure line where it was expected to fail,
and the commit it last passed at.
A walkthrough row names the commit it ran at and what it showed instead.
List every gap in `Gaps` with its choice, or say the analysis ran and found
none.

The implementing agent never writes `accepted risk`, and never calls its own
tests adequate. The testing reviewer and the maintainer judge the evidence, and
only a person accepts a risk.

If you rebase or amend after recording a row, the recorded commits no longer
exist on the branch. Run each affected test again at its new commit and record
the new ids. After a squash merge, the branch's commits can still be fetched
through the PR, such as GitHub's `refs/pull/<n>/head`.

A sub-feature from decompose writes only the rows for the cases it delivers,
and stores the spec folder before the next wave starts.

## When the section is done

Finish the section before handing the change on. On the spec route, that's
before `wfctl step complete implement`. On the no-spec route, it's before step
6 of the design passes opens the change.

A later fix to production code, such as one after a failed verification or one
for a review finding, can add a decision no test takes, and it leaves each
`passes at` commit behind the code. After such a fix, rerun the gap analysis
over the lines the fix changed, rerun the tests it affects, and update the rows
it affects with the new commit. Leave every other row as it is, since the fix
doesn't change what they show.

Run tests the way the repository already does: the tests you're changing while
you write them, the light verification list at the end of implement, and the
full definition of done once before the PR. This page adds no step to that.
