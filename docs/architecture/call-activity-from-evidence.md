---
status: accepted
diagram: data-flow
governs: evidence-and-derivation
---

# wfctl attributes each call's activity from evidence

## Decision

`wfctl measure` gives every delivery call two labels, computed from the retained records alone. The pipeline position is the step the branch was at when the call was made. The engineering activity is what the agent was doing: planning, implementation, review, correction, or verification. Each activity label carries its basis: `recorded` when a record names the call or its agent, `inferred` when the label follows from the same agent's own records around the call, or `unattributed` with a reason when the records can't tell. A review starting on the branch never sets the activity of another agent's call.

## Boundary

```mermaid
flowchart LR
  subgraph Agent["Agent (Claude Code logs)"]
    A1["calls, sessions,<br/>subagents, tool flags"]
  end
  subgraph Wfctl["wfctl's own records"]
    W1["pipeline step events"]
    W2["review runs, reports,<br/>and passes"]
    W3["commits and their<br/>Corrects trailers"]
  end
  subgraph Measure["wfctl measure"]
    M1["retained records"]
    M2["position and activity,<br/>each with its basis"]
    M3["measurement summary"]
  end
  A1 -.->|"read later"| M1
  W1 -.->|"read later"| M1
  W2 -.->|"read later"| M1
  W3 -.->|"read later"| M1
  M1 --> M2 --> M3
  A1 --x|"an activity the agent reports about itself"| M2
  W1 --x|"the branch's first review start, applied to every later call"| M2
  M1 -. "no record names the call or its agent" .-> M4["activity unattributed, with a reason"]
```

A dotted arrow is a file read later, and a solid arrow is a computation inside `wfctl measure`. A crossed edge is evidence the classifier refuses to use: an activity an agent writes about itself, and a branch-wide event applied to calls that nothing ties to it.

## Context

`wfctl measure` splits a branch's tokens and agent time by stage, and the maintainer uses those figures to decide which engineering practices to keep, simplify, or remove. Currently, the stage comes from one rule. A call linked to a reviewer is review, a call that runs a verification command is verification, and every call after the branch's first `review-start` event is correction if it is a subagent, writes a file, or commits, and review otherwise.

The rule never ends. On three delivered branches, review took 60 - 77% of every call. On the #1167 branch, 382,000 output tokens of coordinator work with no write, commit, or verification after the first review were all counted as review. A branch reviewed early therefore reports most of its build work as review or correction, and its stage figures can't be compared with a branch reviewed once at the end.

Resetting the rule when `implement` resumes doesn't fix it. On #1167, each `start` with step `implement` after a review came from a session restart in the middle of a fix loop, with every task done. The step stays `implement` while review fixes are uncommitted, so the pipeline position alone doesn't establish what the agent was doing.

The drivers, ranked:

1. A figure that isn't supported by a record isn't presented as measured. The maintainer's direction is to report it as `unattributed` and to name the basis of every inference.
2. Two branches can be compared stage by stage, whatever point in the pipeline each was reviewed at.
3. The labels stay reproducible from the records file after the logs are deleted, the same as every other figure in the summary (`1143-summary-derives-from-records`).
4. Measuring adds no model calls, and agents don't write activity reports.

## Direct baseline

Reset the existing rule when a `start` or `resume` event for `implement` follows a completed review run. Calls after the reset take the pipeline position's stage until the next `review-start`. It's a few lines in `_stage`, and it fixes the example in the issue. However, it labels the #1167 fix loop as implementation, since those restarts resumed `implement` with every task done, and it still gives an unflagged coordinator call the activity of whatever window it falls in.

## Owns truth

wfctl owns "what was this call doing, and which record shows it?". The agent shouldn't compute it: a self-report costs tokens on every call, can't be checked against anything after the logs are deleted, and lets the agent grade the method it's being measured on. The evaluating agent that reads the summary can't compute it either, since it reads figures, not the records file, and two evaluators classifying the same records differently would make their comparisons disagree.

## Considered

- The direct baseline, a reset on resume. We didn't choose this because it relabels a fix loop that restarts on `implement` as new build work, which on #1167 would move most of the correction into implementation.
- Record activity transitions through workflow commands. This closes the one gap existing records leave. When `implement` reopens after a review, the step comes back for a new task and for uncommitted fixes alike, and no record says which. We didn't make it part of this decision, because the issue requires new evidence to wait for the maintainer's design approval. `step-events-carry-task-counts` proposes the smallest form of it separately. Until it's accepted, coordinator work after a completed review that no correction evidence covers reads as `unattributed`, with the reason `no-evidence-after-review`.
- Agents report their own activity. We didn't choose this because the issue rules it out, and it fails the first driver for the reasons in Owns truth.
- Always assign a best guess, such as the pipeline position's stage. We didn't choose this because it presents an unsupported label as a measurement, which is what the maintainer asked to stop.

## Consequences

The classification rules version moves to `classify 3`, and a summary under `classify 2` stays readable but isn't compared stage by stage with one under `classify 3`. `breakdowns.stage` keeps its name and its buckets, so a consumer that reads it keeps working, and each row now carries its calls and tokens by basis. The summary gains a `position` breakdown and an `attribution` block giving the recorded, inferred, and unattributed shares by calls and by tokens. It also gains `agent_effort`, which adds each subagent's working time to the coordinator's turns. It's kept apart from `agent_time`, because subagents run inside a coordinator's turn and often side by side, so adding their time would overstate how long the delivery took. It's a lower bound, since a subagent's time starts at its first reply.

The records gain evidence that wfctl already writes but the collector drops: the duration of each verify run. Commit records gain whether the commit carries a `Corrects` trailer. An event keeps the record ID it had before this change, so collecting a branch again doesn't count its events twice. A plan review that found something opens a correction window the same way a completed review run does, so fixes to `plan.md` count as correction before any code review starts. A review that found something doesn't establish that all later work is correction. If `implement` also reopens with an incomplete task inside that window, the records support neither label, so the call reads as `unattributed` with the reason `conflicting-evidence`, unless a commit or a command names what it did. A testing review records no finding counts, so the coordinator's work after one made at a planning step reads as `unattributed`, with the reason `pass-findings-not-recorded`, until the next review or the next step. A testing review made at `implement`, as the design passes do on a change with no spec, leaves the calls after it to the pipeline position, since no step event ends a window before code review. Records collected before this change lack those fields, so an older branch reclassified under `classify 3` has more unattributed calls than a new one, and the report says so.

The `end` event's `step` field holds the status line, which can include a command. The records keep only the step's name, since measurement records never hold a command (`measurement-evidence-kept-with-specs`).

## Log

- 2026-12-14  proposed    — #1180: stage figures overstated review and correction on every branch reviewed early
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — #1180: events keep no session, since no rule reads one, and keep their record IDs, since a new ID counts a re-collected event twice
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — #1180: fixes after a plan review that found something count as correction, and the summary reports agent effort apart from agent time, from two criteria #1039 added
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — #1180 code review round 4: a testing review at `implement` opens no window, and agent effort is a lower bound
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — #1180: new tasks can open while a correction window does, and a window alone read that build work as correction
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
