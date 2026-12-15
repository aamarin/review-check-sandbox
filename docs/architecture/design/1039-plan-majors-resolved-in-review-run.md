---
status: accepted
governs: design-method
---

# The review run resolves open MAJOR findings itself

## Context

A plan review with no open BLOCKER sends the plan straight to tasks, however many MAJOR findings are open. The revise mode is chosen only when a BLOCKER is open, so a MAJOR nobody decided on looks the same as one the agent chose to leave. The shared method in `resolving-engineering-findings` says a material finding is applied or taken to the maintainer, and never left open by an agent. So every open MAJOR needs a decision before tasks run.

Three records constrain where that decision can run:

1. `plan-review-boundaries` keeps the skill read-only and puts every edit to `plan.md` in the command.
2. `plan-edit-requires-new-review` fixes what wfctl reads from the report at two lines, the plan identity and the open BLOCKER count.
3. `check-rework-loop` says a problem found before a check's gate holds the step, and one found after the gate is a warning.

Whether the pipeline holds on anything new is #100's decision, and this branch doesn't change gates or verification requirements.

## Verified

- `wfctl/agents/commands/plan-review.md` section 1, mode table: revise is chosen only on rows whose annotation is `N BLOCKER findings open`.
- `wfctl/agents/commands/plan-review.md` section 7: "`satisfied` otherwise, however many MAJOR and MINOR findings are open."
- `wfctl/_plan_review.py:89` `read_report` returns the plan identity and the open BLOCKER count, and nothing else.
- `wfctl/agents/commands/plan-review.md` section 6 starts the plan reviewer in a fresh context and writes the scan file from its report afterwards, in the invoking session.
- `.agents/skills/speckit-brainstorm/SKILL.md` reads `auto_approve` from `wfctl status --json`, treats any answer other than `true` as `false`, and moves the user's approval to the PR only when it's `true`.
- The #1174 snapshot's revise step 2 checks each open BLOCKER with `resolving-engineering-findings`, and writes a rejected one under `## In Flight` in the handoff as `rejected: plan review <feature> <ID> "<title>" at plan.md <identity>: <check>`.

## Assumed

- The invoking session can run the revise steps after its subagent reviewer finishes. This fails on a host that can't start a subagent, where the planning session reviews in place. That is today's fallback, and the review is already not independent there.
- Fixing material MAJORs costs fewer rounds than it saves once repeats are reassessed. This would be false if #1038's replay shows more runs per feature with the change than without it.

## Direct baseline

The revise row is widened from "a BLOCKER is open" to "a BLOCKER or a MAJOR is open", and nothing else changes. The pipeline still reads the pass `done` when no BLOCKER is open, so it never routes to `/plan-review` to reach that row. The baseline therefore resolves a MAJOR only when a BLOCKER happened to be open in the same report.

## Decision

The `/plan-review` review run continues into the revise steps when its report has no open BLOCKER and has an open MAJOR. The planning session, not the reviewer, takes each open MAJOR through the shared method after the scan file is written. When a BLOCKER is open, the run hands back as today, and the revise row resolves the BLOCKERs and MAJORs together.

Who approves each disposition depends on the approval mode, read from `auto_approve` in `wfctl status --json`:

1. If auto-approve is on, the agent sets each disposition itself. Each one stays traceable in an artifact that outlasts the session: the finding in `plan-review.md` under its ID, a deferral as a filed issue, and a reassessment as a section of `plan.md`. The PR body lists them once #1159's finding record exists.
2. If auto-approve is off, the agent shows the user a table with each open MAJOR, the disposition it proposes, and the reason or check behind it. It applies none of them until the user answers. The user can accept a row, change it, or say a finding stands.

In either mode, a decision reserved for the maintainer becomes an item in the plan's "Open for the maintainer" section, and the reviewer grades each unanswered item a BLOCKER. This includes a decision that was only escalated in the test plan, whichever command wrote it there. A review run adds that item to `plan.md` before its reviewers start, so they read the question. The command makes the edit and the skill stays read-only. A material security weakness the plan leaves unresolved is a BLOCKER too. Both reuse wfctl's existing hold, which reads the report on disk, so the hold outlasts compaction and a restart, and auto-approve doesn't let the agent waive it.

If the key is absent or the command fails, the agent treats auto-approve as off, since that mode keeps the user in the loop. This matches how brainstorm already moves approval to the PR only under auto-approve.

An applied fix edits `plan.md`, so the pass reads stale and the next run reviews it. A deferred or rejected MAJOR is a handoff line in #1174's form, and `plan.md` stays unchanged, so the pass reads done and no round is spent. wfctl reads nothing new.

## Diagram

```
             baseline                                  decision

wfctl     ┌─────────────────┐                       ┌─────────────────┐
(stable)  │ plan-review pass│ reads identity,       │ plan-review pass│ reads identity,
          │  (_evidence.py) │ BLOCKER count         │  (_evidence.py) │ BLOCKER count
          └────────▲────────┘                       └────────▲────────┘
═══ skill read-only / command edits (plan-review-boundaries) ═╪══════════════════
                   │ reads                                   │ reads
          ┌────────┴────────┐                       ┌────────┴────────┐
command   │  review run     │──writes──► report     │  review run     │──writes──► report
(volatile)│                 │                       │  + MAJOR resolve│──edits───► plan.md
          └─────────────────┘                       │    (new)        │──appends─► handoff
          ┌─────────────────┐                       └─────────────────┘
          │  revise row     │──edits──► plan.md     ┌─────────────────┐
          │ (BLOCKER|MAJOR) │──appends► handoff     │  revise row     │──edits───► plan.md
          └─────────────────┘                       │ (BLOCKER+MAJOR) │──appends─► handoff
          reached only with a BLOCKER open          └─────────────────┘
```

The two graphs have the same components and the same divider, and wfctl's reader has the same two arrows in both. The decision adds three arrows from the review run, and leaves the baseline's arrows in place. The change it absorbs is a MAJOR open with no BLOCKER: the baseline has no path that reaches it, and the decision reaches it with no arrow into wfctl.

## Considered

- A wfctl hold while an open MAJOR has no disposition. We didn't choose this because it adds a gate, which is #100's decision, and wfctl would have to read dispositions from the handoff, which is session state rather than evidence. It's the right shape once #1159's finding record gives wfctl a durable place to read them.
- A warning on the done pass, per `check-rework-loop`. We didn't choose this because a warning doesn't change routing, so an unattended run still goes to tasks, and it would need a third report line in wfctl's reader.
- The agent sets every disposition in both modes. We didn't choose this because, with auto-approve off, the user is present and expects to approve decisions about the plan, and a deferral or rejection made without them would only surface at the PR.
- The agent asks about every disposition in both modes. We didn't choose this because an unattended run would stop at every MAJOR, which is the stall auto-approve exists to avoid.
- The direct baseline. It's smaller, and it doesn't resolve the case the change exists for.
- A dispositions file in the spec folder. We didn't choose this because it's new stored state that overlaps #1159's record, and #1174 already gives rejected findings a place in the handoff.

## Consequences

Every open MAJOR gets a decision before tasks, and a material one is fixed or taken to the maintainer. A run with only nonmaterial MAJORs spends no extra round. With auto-approve off, the run waits for the user's answer on the table, so an attended review takes one exchange more than today.

A review run can now edit `plan.md`. The skill stays read-only, since the edit happens in the planning session after the reviewer has finished, but a reader of the command has one more path to follow.

The rule is prose. A run that skips the MAJOR resolution leaves the report with an open MAJOR and no handoff line, and nothing deterministic reports that until #1159's record exists. The maintainer accepted that gap until #1159, on the condition that every MAJOR is still resolved or escalated before tasks. Two prose steps meet that condition, and both read the report on disk, so they work the same after a restart or a context compaction:

1. A `/plan-review` over a `done` pass with an undecided MAJOR selects the revise row. This also picks up the MAJORs an in-place review leaves behind.
2. `/speckit.tasks` runs `/plan-review` first when the report still has an undecided MAJOR.

`/speckit.tasks` also stops on its own while a decision for the maintainer is unanswered, whether it's an item in `plan.md` or an escalation in the test plan. The reviewer's BLOCKER is still the hold wfctl reads. The second check covers a question written after the last review, since `/speckit.tasks` can refine the test plan itself.

The agent can still run `wfctl step sign-off`, which clears an open BLOCKER, and only the command text forbids it on a maintainer decision. Making that command wait for a person is #100's waiver-authority question.

## Verification

- A test that the command's mode table and the report format still agree, extended to the new continuation.
- Exercise `/plan-review` on a fixture plan whose report has one MAJOR and no BLOCKER: a material MAJOR edits `plan.md` and the pass reads stale, and a rejected one leaves a handoff line and the pass reads done.
- Exercise the same fixture with auto-approve off: the run shows the table and edits nothing until the user answers.
- `wfctl measure` review counts on the next features that run it, compared under #1038.

## Log

- 2026-12-14  proposed  — #1039 plan-review convergence design
- 2026-12-14  revised  — the maintainer asked that, with auto-approve off, the agent asks before acting on each MAJOR
- 2026-12-14  revised  — after plan review round 3, the maintainer approved holding maintainer decisions and material security findings as BLOCKERs, and dropping the PR body until #1159
- 2026-12-14  revised  — after plan review round 4, the maintainer accepted the E2 gap until #1159 on the condition that every MAJOR is resolved or escalated before tasks
- 2026-12-15  revised  — `/speckit.tasks` stops on an unanswered maintainer decision, and test plan escalations count, after a live walkthrough and code review run 004
- 2026-12-15  revised  — says that a review run adds those items before its reviewers start, after code review run 005
- 2026-12-15  accepted  — Andre, in the #1039 session, after the final checks on PR #1195 passed.
