---
status: accepted
diagram: data-flow
governs: evidence-and-derivation
---

# Pre-open checks run as their own pipeline step

## Decision

wfctl adds `pre-open` as a built-in step after `review`. The `wfctl pre-open`
command runs every pre-open check against HEAD and prints every result. It also
writes a pre-open result recording HEAD, whether the tree was clean, and what
each check found. The step reads that result, never the agent's report.

Each result is one of two kinds:

1. A result to fix, such as a level-2 record that contradicts the branch's "no
   boundary moved" answer. The agent fixes it and runs the step again.
2. A result that needs a person, such as a record nobody has accepted. The
   agent can't settle it.

The step is done when the pre-open result names the current HEAD on a clean
tree and holds no result to fix, and the agreed scope and test plan in the spec
folder haven't changed since the run. That folder can sit outside the checkout,
where an edit changes neither HEAD nor the tree. A result that needs a person
keeps the step in progress, unless auto-approve is on. wfctl reads the approval mode every time
it reads the step, the same way it skips a check that needs a person under
auto-approve (`autonomous-agent-skips-human-checks.md`). Turning auto-approve
off makes the step stop again, with nothing to clean up.

Under auto-approve, the PR body lists every result that needs a person. `wfctl
check-body` reports one the body doesn't mention.

The step ships with the two record checks the worktree guard calls at `gh pr
create`, and the guard still calls them. Each later check, such as the import
check in #810 or the second boundary question in #811, is added to the step's
list of checks.

## Boundary

![wfctl records what the pre-open checks found, and the step reads that result, not the agent's report](drawings/pre-open-is-pipeline-step-data-flow.svg)

Solid edges are calls. Dotted edges are values read later: the pre-open result
on disk and the branch's HEAD. The red edge is the claim wfctl never accepts
from the agent. The record checks are the guard's existing checks, and both the
guard and `wfctl pre-open` call them.

## Context

Currently, the checks that read the whole branch run in two places. The design
passes run before any code exists, and the worktree guard runs the record
checks when the agent runs `gh pr create`. The review groups commit fixes in
between, so a check that ran before the reviews hasn't seen those fixes.

The guard isn't a good place to report a problem. It refuses at the first
failure and leaves the agent to work out what to do. If a branch has two
problems, the agent learns about the second only after fixing the first.

Under auto-approve, a refusal also stops the run. An unattended run stops
locally only where it could loop, as described in #816. A check result can't
loop, so a result that needs a person belongs in the PR body, where the user
reviews it anyway.

## Direct baseline

Leave the checks in the guard and add nothing. The `opening-a-change` skill
already runs every review group, and the guard refuses `gh pr create` when a
record check fails.

This costs nothing, but it keeps both problems above. The agent learns about one
problem at a time, after it has written the PR body. Under auto-approve, a
record waiting on a person stops the run at the guard instead of reaching the
PR body.

## Owns truth

wfctl records which pre-open checks ran against which commit, and what each one
found. It runs the checks itself and records HEAD and whether the tree was
clean beside the results.

The agent shouldn't report that the checks passed, since it would be grading
its own work. wfctl's verification already ignores self-reported results for
the same reason (`wfctl-runs-the-verification.md`). That's why the step has no
completion command. The agent can run `wfctl pre-open` and fix what it finds,
but only the pre-open result can mark the pre-open step done.

wfctl also decides whether a result that needs a person stops the step. It
reads the approval mode when it reads the step, so the agent can't keep a stale
answer by turning the mode off after the run.

## Considered

- **The direct baseline above.** We didn't choose it because the agent learns
  about one problem at a time, and an unattended run stops at the guard on a
  result that only a person can settle.
- **A section in the `opening-a-change` skill.** This is simpler and adds no
  new file. We didn't choose it because nothing in `wfctl status` names the
  checks, so an unattended run skips a skill that nothing triggers. The agent's
  report would also be the only sign that the checks ran.
- **Its own step, read live with no pre-open result.** The review step works
  this way (`review-step-reads-guard-state.md`), so there's no file to go
  stale. We didn't choose it for two reasons. First, the architecture question
  in #811 is an agent's answer, and wfctl can't recompute it when it reads the
  step. Second, the import check in #810 runs a script, and `wfctl status`
  would run it on every call.
- **Move the record checks out of the guard into the step.** This keeps one
  place for each check. We didn't choose it because it loosens the guard. An
  unattended run that skips the step could open a PR with a contradicting
  record, and that change would need its own threat model. Whether the
  proposed-record check moves to the PR under auto-approve is decided in #812.

## Consequences

Until #812 merges, the guard still refuses `gh pr create` while a record is
proposed. That means an unattended run reaches the step, lists the record for
the PR body, and then stops at the guard. The step still finds the record, and
#812 removes the stop at the guard.

Any commit after the step, such as a fix, gives the
branch a new HEAD and makes the pre-open result stale. It also makes the
verification and the reviews stale, so the order after a fix is `wfctl verify`,
the review groups, and then the step.

`opening-a-change` runs after the step and copies each result that needs a
person into the PR body.

## Log

- 2026-11-30  proposed    — #809: the checks that need the final branch run
  only in the guard, one at a time, after the PR body is written
- 2026-11-30  accepted    — approved at the permission prompt · drawing drawings/pre-open-is-pipeline-step-data-flow.svg sha256:4c39ecb4e0df
- 2026-12-19  amended     — #1278: an edit to the agreed scope or test plan after a run makes the result stale
- 2026-12-19  accepted    — approved at the permission prompt · drawing drawings/pre-open-is-pipeline-step-data-flow.svg sha256:4c39ecb4e0df
