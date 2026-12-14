---
status: proposed
governs: evidence-and-derivation
---

# Activity is chosen by an ordered list of evidence rules

## Context

`call-activity-from-evidence` asks for an activity and a basis on every call, from the retained records alone. Currently, `_stage` in `wfctl/evidence/_measure/_summary.py` makes that choice in four `if` statements, and the first `review-start` event on the branch decides every later call.

Two things change after this. The rules grow, since each kind of evidence adds one: a reviewer's report link, a review pass writer, a review run's window, a `Corrects` trailer, and, if `step-events-carry-task-counts` is accepted, the task counts. And #1159 is editing the same `_summary.py` file in parallel to add finding records, so the attribution needs a place that its edits don't touch.

`1143-summary-derives-from-records` constrains where the logic can read from: the records, never a log, the state folder, or git.

## Verified

- `_summary.py:166` `_stage(call, events, review_began)` returns one of six stage names, and `_breakdowns` at line 196 computes `began` once for the whole branch, as the first `review-start` event.
- `_summary.py:16` `RULES = "classify 2"` is written to every summary as `rules`.
- `_sources.py:23` `_EVENT_FIELDS` keeps `step`, `group`, `run`, `head`, `sha`, `exit`, `duration`, `auto_approve`, and `continued`. The raw `start` event carries `session_id`, the `prompt` and `mode` events carry `session`, and the `verify` event carries `seconds`, and the collector drops all three.
- `_sources.py:41` `commit_records` keeps only each commit's sha and time.
- `_claude.py` gives each call `session`, `subagent`, `role`, `slot` (when a subagent wrote exactly one run's report), and the `review`, `verify`, `commit`, and `writes` flags.
- The raw `end` event's `step` is the status line, such as "implement 27/27 done  light pass needed at 2cdae44 — run `wfctl verify --light`" on #1167, and the collector stores it unchanged.

## Assumed

- Coordinator sessions on one branch rarely overlap in time. If they often do, many calls read as `unattributed` with the reason `concurrent-sessions`. The comparison over the 1078, 354, and 1167 branches would show it.
- A review run's window, from its `review-start` to its `review-complete`, covers the coordinator's dispatch and reconciliation. If the coordinator reconciles after `review-complete`, those calls fall into the correction window instead, which `resolving-engineering-findings` counts as correction anyway.

## Direct baseline

Grow `_stage` in place. Each kind of evidence becomes one more `if` before the existing ones, and the windows it needs are computed in `_breakdowns` and passed in as arguments. It's the least code. However, every new rule widens the function's argument list, the basis and reason have to be threaded back through each `return`, and each edit lands in the file #1159 is changing.

## Decision

The attribution moves into its own private module, `wfctl/evidence/_measure/_activity.py`. Its one public function, `attribute`, takes the branch's calls, events, review runs, review passes, and commits, and returns a label for each call ID. A label holds the position, the activity, the basis, and a reason when the basis is `unattributed`.

Inside the module, `attribute` reads the branch's evidence once into local values: the review windows, the correction windows, the coordinator spans in each, the fix calls, and each session's first call. Each rule is a plain function that takes a call and only the values it reads, and returns a label or `None`. `attribute` tries the rules in a fixed order, and the first label wins. The order is the evidence ranking: a record that names the call comes first, then the same agent's surrounding records, then the pipeline position. The last rule for each role always returns a label: the pipeline position for a coordinator, and the coordinator's label for a subagent. So every call gets one, and a call no evidence covers gets `unattributed` with the reason that last rule gives. `attribute` labels coordinators before subagents, since a subagent takes its coordinator's label.

`_summary.py` calls `attribute` once and builds the `stage`, `position`, and `attribution` breakdowns from the labels. `RULES` moves to `_activity.py`, since the rules version describes that module.

## Diagram

```
             baseline                                   decision

stable    ┌──────────────┐                     ┌──────────────┐
          │ records file │                     │ records file │
          └──────────────┘                     └──────────────┘
                 ▲ reads                         ▲ reads     ▲ reads
═════════ summary derives from records ═════════════════════════════════
                 │                               │           │
          ┌──────┴───────────────┐        ┌──────┴─────┐ ┌───┴──────────────┐
volatile  │ _summary.py          │        │ _summary.py│ │ _activity.py     │
          │  _breakdowns         │        │ _breakdowns│ │ (new)            │
          │  _stage (+1 if per   │        │            │ │ rules, windows,  │
          │   kind of evidence)  │        │       calls│►│ attribute, RULES │
          └──────────────────────┘        └────────────┘ └──────────────────┘
```

The change the decision absorbs is one more kind of evidence. In the baseline it touches 3 places in `_summary.py`: the window computed in `_breakdowns`, the argument passed to `_stage`, and the new `if`. In the decision it touches 2 places in `_activity.py`, the value `attribute` computes for it and the new rule function, and none in `_summary.py`. The decision adds one module and one arrow, the call from `_summary.py` to `attribute`.

## Considered

- The direct baseline, growing `_stage`. We didn't choose this because each new rule changes three places in a file another stream is editing, and the basis and reason have no natural place in a function that returns a string.
- A per-session state machine that walks each session's calls and changes state on each event. We didn't choose this because the issue says no state machine is required, and the windows are branch-wide spans that a lookup answers without carrying state from call to call.
- A Strategy class per rule. We didn't choose this because each rule is one function with no state of its own, and a list of callables gives the same order and the same test seam with no class hierarchy (`pattern-selection`).
- Rules as a data table, matching flags and windows to activities. We didn't choose this because several rules compare times and sessions, and a table that can express those comparisons is a small interpreter.

## Consequences

Each rule can be tested on its own, with hand-built windows and records, and the order can be tested by giving one call evidence for two rules. The failure this structure introduces is a rule placed in the wrong order. A test that pins the order, rule by rule, and a test per acceptance criterion catch it.

One pair isn't ordered. A correction window and a reopened `implement` with an incomplete task contradict each other, so a coordinator call that both cover is `unattributed` with the reason `conflicting-evidence`.

## Verification

- A test gives a call a reviewer's report link and a verification flag, and gets `review` with basis `recorded`, which pins that the report link outranks the flag.
- A test reclassifies a records file twice and gets identical labels, and the summary digest doesn't change between the two runs.
- `check_imports.py` passes with `_activity.py` inside `wfctl/evidence/_measure/`, since it imports only `_records`.

## Log

- 2026-12-14  proposed  — #1180: the stage rule grows one kind of evidence at a time, in a file #1159 also changes
- 2026-12-14  amended  — #1180 code review: the rules take their own arguments rather than one `Context`, the position rule always answers, and coordinators are labelled first
- 2026-12-14  amended  — #1180 code review round 2: a subagent's last rule is its coordinator's label, not the position
- 2026-12-14  amended  — #1180 PR review: a correction window and a reopened task no longer rank against each other, since neither record shows which one the call was doing
