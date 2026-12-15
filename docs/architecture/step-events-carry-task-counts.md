---
status: accepted
diagram: data-flow
governs: evidence-and-derivation
---

# Step events record how many tasks are open

## Decision

When `wfctl start` or `wfctl resume` logs the pipeline step, the event also records two numbers from `tasks.md`: how many tasks it lists, and how many of them are incomplete. `wfctl measure` keeps both numbers. If `implement` reopens after a completed review run with an incomplete task, the calls after it are implementation, unless a review's findings also cover them. Then the records conflict, and the calls are `unattributed`. If every task is done, the reopening came from uncommitted fixes, and the calls take whatever correction evidence covers them.

## Boundary

```mermaid
flowchart LR
  subgraph Status["wfctl start and resume"]
    S1["reads tasks.md<br/>for the pipeline step"]
    S2["logs the step event<br/>with the two task counts"]
  end
  subgraph Log["state directory"]
    L1["events.jsonl"]
  end
  subgraph Measure["wfctl measure"]
    M1["keeps the two task counts"]
    M2["implement reopened<br/>with an incomplete task"]
    M3["implementation"]
  end
  S1 --> S2 --> L1
  L1 -.->|"read later"| M1 --> M2 --> M3
  S2 --x|"task text or file paths"| L1
  L1 -. "an event from before this change, with no counts" .-> M4["activity unattributed, with a reason"]
```

A solid arrow is a write, and a dotted arrow is a file read later. A crossed edge is what never reaches the log: the event holds two counts, never the text of a task.

## Context

`call-activity-from-evidence` labels each call from the records wfctl already keeps, and leaves one case `unattributed`. When the `implement` step reopens after a completed review, the records can't say why. The step reopens when a new task appears (`new-task-reopens-implement`) and also while review fixes are uncommitted. On #1167, every `start` for `implement` after the first review came from a session restart in the middle of a fix loop, with every task done. A branch that adds a second wave of tasks after an early review looks the same in the event log, so its build work after the review reads as `unattributed`.

The status command already reads `tasks.md` to decide the step, and prints the result, such as `27/27 done`. Nothing keeps those numbers once the line is printed.

## Direct baseline

Leave that case `unattributed`. The report shows the share of tokens nobody can attribute, so the gap is visible, and no event changes. However, #1180's first acceptance criterion asks that build work after a completed review reads as implementation, and the baseline can't meet it.

## Owns truth

wfctl owns "did the branch have incomplete tasks when this step was logged?". It computes the answer when it logs the step, from the same `tasks.md` the status command reads. The measurement can't compute it later, since it reads only the records file, and the records file doesn't keep `tasks.md` as it stood at each event. The agent shouldn't report it, since its report would decide how its own work is measured.

## Considered

- The direct baseline, leaving the case unattributed. We didn't choose this because it can't meet the acceptance criterion for build work after a review.
- A new `activity` event that the implement and review skills log when they change what the agent is doing. We didn't choose this because it asks every skill to report its own activity, which the issue rules out, and a skill that forgets to log it leaves the label wrong rather than missing.
- Reading the history of `tasks.md` from the spec store when measuring. We didn't choose this because the summary would then depend on a second Git repository that doesn't travel with the records file (`1143-summary-derives-from-records`).
- A digest of `tasks.md` on each event. We didn't choose this because a changed digest can mean an edited task as well as a new one, and two counts say which.

## Consequences

The two counts are integers, so the event log and the records hold no task text. A branch whose events predate this change keeps the `unattributed` label for that case, and the report names the reason.

## Log

- 2026-12-14  proposed    — #1180: the maintainer's approval is required for new evidence, and the first acceptance criterion depends on it
- 2026-12-14  accepted    — approved at the permission prompt
- 2026-12-14  amended     — #1180: an open task inside a correction window contradicts the findings, so it decides neither way
- 2026-12-14  accepted    — approved at the permission prompt
