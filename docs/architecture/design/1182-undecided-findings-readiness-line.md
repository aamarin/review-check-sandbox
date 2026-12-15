---
status: accepted
governs: evidence-and-derivation
---

# Undecided plan findings show as a readiness line

## Context

`wfctl status` has to report a plan review pass that reads `done` while a MAJOR finding in its report has no disposition. It must not hold the pipeline, since #100 decides that. `readiness-is-not-a-step-state` already separates whether a step may advance from whether the branch is ready.

## Verified

- `wfctl/agents/commands/plan-review.md` section 1 chooses the mode from the pass's state and annotation. Its two `done` rows require `done` with no annotation.
- `wfctl/_evidence.py`, `facts`, returns four readiness lines in a fixed order. `records committed` was added at the end in #180.
- `wfctl/cli.py` prints the lines and copies them into the JSON payload. No gate reads them.

## Assumed

- No tool outside this repository requires exactly four readiness lines. One that does would fail on the fifth.

## Direct baseline

The `plan_review` reader returns `done` with the annotation "2 MAJOR findings undecided".

## Decision

`facts` returns a fifth line at the end, `plan findings decided`. It's `unmet` when an open MAJOR finding in `plan-review.md` has no disposition, `met` when every one has, and `n/a` when there's no plan review report. It reads the report and the round file and no step state, so it shows the same answer while the pass is `done` and before. The pass itself doesn't change.

## Diagram

```mermaid
flowchart TB
  subgraph Baseline
    direction TB
    BF["round file"] -->|read by| BP["plan_review reader"]
    BP -->|annotation| BS["status"]
    BP -->|annotation| BC["/plan-review mode table"]
  end
  subgraph Decision
    direction TB
    DF["round file"] -->|read by| DL["plan findings line (new)"]
    DL -->|line| DS["status"]
    DP["plan_review reader"] -->|annotation| DS
    DP -->|annotation| DC["/plan-review mode table"]
  end
```

The decision adds one component and removes the arrow from the round file to the mode table. When the warning's wording changes, the baseline has to change the mode table too, and the decision doesn't.

## Considered

- The direct baseline. We didn't choose this because `done` with an annotation matches no row of the mode table, so `/plan-review` would have no mode to run. #1039 is changing that table at the same time.
- A line that appears only while the pass is `done`. We didn't choose this because `readiness-is-not-a-step-state` derives no readiness line from a step state, and an undecided MAJOR is just as undecided before the pass finishes.
- The `attention` field. We didn't choose this because it stops an unattended run, which would make the report a gate.

## Consequences

A branch planned before this change shows the line as `unmet` if its report has an open MAJOR, since nothing recorded a decision. The line holds nothing, so that branch still moves on.

## Verification

- A test checks that the line is `unmet` while the pass reads `done`, and that the next command doesn't change.
- A test checks that a recorded disposition makes the line `met`.

## Log

- 2026-12-15  proposed  — #1182: status has to report an undecided MAJOR without holding the pipeline
- 2026-12-15  proposed  — #1182: the plan review found that the line read a step state, so it now reads only the report and the round file
- 2026-12-15  accepted  — #1182: the maintainer accepted it in the #1182 session, after the final checks on PR #1225 passed
