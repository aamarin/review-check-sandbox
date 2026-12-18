# Deciding whether more verification is worth it

Read this page in the situations step 1 of `SKILL.md` lists. It helps you
recommend the smallest step that settles what's still open, and it adds no
review, gate, or stage.

Nothing here removes or delays a required review, verification, security fix,
freshness check, or maintainer approval. Run those when they're due, even while
a recommendation waits for an answer.

## Before you recommend more verification

**A review round that no rule requires.** Name these three things first:

1. Each material obligation that's still unresolved.
2. Why the evidence you have isn't enough for it.
3. What the round is expected to show.

If no material obligation is unresolved, don't recommend the round. Rounds left
under the cap aren't a reason.

**Any other verification that no rule requires.** Name a failure the current
evidence can't distinguish: a wrong behavior it would accept, or a correct one
it would reject. For example, a test that checks only for exit code 1 accepts a
command that fails with no explanation. If you can't name a realistic failure,
don't recommend the verification.

If one test or criterion can't tell right from wrong, correct that one so it
shows the missing behavior. Leave the cases that already can, and don't expand
the rest of the test plan.

A recommendation isn't authorization. Ask the maintainer, and don't start the
round until they agree.

## Compare the options

Compare the ones that apply, and recommend the smallest one that would settle
the open obligation:

1. **Focused verification.** Run or correct one test or check.
2. **Targeted review.** Have reviewers read only the affected commits.
3. **Simplification.** Remove the part that keeps failing, when no requirement
   needs it.
4. **Redesign.** Change the approach or the component that owns the rule.
5. **Broader independent review.** Have reviewers read the whole change again.

Don't assume a targeted review costs less. Cite a cost you observed and where
you read it, or say the cost is unknown. A subagent's reported token total is
its final context size, so don't cite it as usage.

## When corrections have caused two material defects

Count the material defects that earlier corrections on this branch caused,
whether they're in one rule or several. A defect no correction caused doesn't
count, and neither does one whose cause you can't find. At two, reassess the
delivery before another correction. This is separate from the count for one rule
in step 4 of `SKILL.md`, which still applies.

Take the count from what wfctl saved, where a command or file gives it:

1. The `From fixes` line of each plan review in `scans/plan-review.md`, which
   `wfctl measure` also reads. It counts findings that came from fixes and
   doesn't say which were material, so check each one.
2. The finding records. A plan review or a testing review keeps them in the
   spec folder, as `findings/<review>/<round>.json`. A code review group keeps
   them in `findings.json` beside each run's reports, under
   `$XDG_STATE_HOME/wfctl-private/<project>/<branch>/reviews/<group>/runs/`,
   or `~/.local/state/wfctl-private/` when `XDG_STATE_HOME` isn't set. Look in
   both places and cite what you find. If neither has a record, go on without
   them.
3. The commits and the review reports.

Missing or incomplete history is unknown, not zero. If you can't recover it,
reassess as if the count had reached two, and say that's the reason. If the
saved rounds already show two, give those defects as the reason instead.

Then answer these:

1. Is the design still right for the agreed outcome?
2. Which component should own the rule? `reassessment.md` has the question.
   Check whether the change repeats a rule that another component, record, or
   skill owns.
3. Is the evaluation larger than the outcome needs?
4. Is the scope right? Check whether one supported setup causes most of the
   findings, and whether an agreed criterion needs that setup.
5. Was a better owner rejected only because another branch is changing it? That
   calls for coordinating with that branch. It isn't a reason to reject the
   owner.

Read the options reviewers gave outside their findings too, since a simpler
design often appears there first. Ask the maintainer before you narrow anything
a requirement names, and keep every security requirement.

The count restarts after a reassessment. The next time it reaches two, ask the
maintainer instead of reassessing again.

### Record the reassessment

A restarted session has to find it, so write it in one of these places:

1. Before any code, under a `### Delivery` heading in the `## Reassessment`
   section of `plan.md`.
2. Once there's code, in the body of the commit that carries it out, after a
   `Delivery reassessment` line. Don't add a `Reassessed` trailer, since that
   restarts the count for one rule.
3. If nothing is committed, under `## In Flight` in the handoff.

Leave an unfixed security case out of all three, as step 6 of `SKILL.md` says.

## When a check still misses cases

A detection rate or a pass rate isn't evidence that a check is enough. For each
kind of failure that remains, say:

1. What it could cause.
2. Whether it's realistic.
3. Whether another protection covers it.

If a realistic failure would let the agent act without required authorization
or would expose private data, and nothing else covers it, the obligation stays
open.

## When the rounds run out and some commits weren't read

Name the commits each group hasn't read, what they change, and what a missed
defect in them could cause. Passing tests don't replace the review, since they
show only what they check. Then recommend one of these:

1. **More review of those commits.** Recommend it when a realistic missed defect
   would break security, confidentiality, authorization, or another critical
   invariant, and nothing else covers it. Limit it to those commits and the
   behavior they affect, and keep the evidence from earlier rounds.
2. **Accepting the commits.** You can recommend it in any other case.

The maintainer decides either way. Authorizing a review and accepting commits
are two decisions, so "run one more round" accepts nothing. Don't run a sign-off
on the strength of it.

## When something is unresolved

A finding, an approval, or a dependency that's unresolved holds only the work it
affects. Name two lists:

1. The work that waits, including work that depends on the affected part.
2. The work that can go on under the existing requirements and authorization.

Go on with the second list, and don't repeat its reviews for this reason alone.
Required verification still runs, and so does an integration the work depends
on. Keep each open finding recorded, and resolve it before the affected work
starts. Don't open the PR while a mandatory obligation is unresolved.
