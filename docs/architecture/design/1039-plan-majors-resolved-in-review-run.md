---
status: proposed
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
- The #1174 snapshot's revise step 2 checks each open BLOCKER with `resolving-engineering-findings`, and writes a rejected one under `## In Flight` in the handoff as `rejected: plan review <feature> <ID> "<title>" at plan.md <identity>: <check>`.

## Assumed

- The invoking session can run the revise steps after its subagent reviewer finishes. This fails on a host that can't start a subagent, where the planning session reviews in place. That is today's fallback, and the review is already not independent there.
- Fixing material MAJORs costs fewer rounds than it saves once repeats are reassessed. This would be false if #1038's replay shows more runs per feature with the change than without it.

## Direct baseline

The revise row is widened from "a BLOCKER is open" to "a BLOCKER or a MAJOR is open", and nothing else changes. The pipeline still reads the pass `done` when no BLOCKER is open, so it never routes to `/plan-review` to reach that row. The baseline therefore resolves a MAJOR only when a BLOCKER happened to be open in the same report.

## Decision

The `/plan-review` review run continues into the revise steps when its report has no open BLOCKER and has an open MAJOR. The planning session, not the reviewer, takes each open MAJOR through the shared method after the scan file is written. When a BLOCKER is open, the run hands back as today, and the revise row resolves the BLOCKERs and MAJORs together.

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
- The direct baseline. It's smaller, and it doesn't resolve the case the change exists for.
- A dispositions file in the spec folder. We didn't choose this because it's new stored state that overlaps #1159's record, and #1174 already gives rejected findings a place in the handoff.

## Consequences

Every open MAJOR gets a decision before tasks, and a material one is fixed or taken to the maintainer. A run with only nonmaterial MAJORs spends no extra round.

A review run can now edit `plan.md`. The skill stays read-only, since the edit happens in the planning session after the reviewer has finished, but a reader of the command has one more path to follow.

The rule is prose. A run that skips the MAJOR resolution leaves the report with an open MAJOR and no handoff line, and nothing deterministic reports that until #1159's record exists.

## Verification

- A test that the command's mode table and the report format still agree, extended to the new continuation.
- Exercise `/plan-review` on a fixture plan whose report has one MAJOR and no BLOCKER: a material MAJOR edits `plan.md` and the pass reads stale, and a rejected one leaves a handoff line and the pass reads done.
- `wfctl measure` review counts on the next features that run it, compared under #1038.

## Log

- 2026-12-14  proposed  — #1039 plan-review convergence design
