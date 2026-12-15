---
status: accepted
governs: evidence-and-derivation
---

# Each review round's record is built from its report

## Context

Plan review and testing review each overwrite one report per round, so a finding nobody decided looks the same as one that was handled. On #434, 14 MAJOR and MINOR testing findings stayed open through four rounds this way. `finding-records-beside-reports` settles that these findings use the code review record, keyed by the reviewer's own ID, with one file per round in the spec folder.

Code review refuses a table that leaves out a finding, because its run is over when the agent records it. A plan review round isn't. Its findings are decided later, when the agent revises the plan, and some are never decided. The record has to hold those too.

## Verified

- `wfctl/evidence/_findings.py`, `_numbered`, refuses a table when a numbered finding has no entry.
- `wfctl/_plan_review.py`, `identity`, computes the git blob hash the report records for `plan.md`.
- Across the 69 plan review reports and 19 testing review reports in this machine's spec store, read on 2026-12-15, every finding starts with `### PR-<n>: <title>` or `### TR-<n> · <priority> · <status>`. One heading covers a range of IDs (`### PR-<n> to PR-012`), and three `Status` lines carry text after `fixed`.

## Assumed

- The agent records a round before the next round overwrites its report. If it doesn't, that round has no file, and measurement reads it as unavailable.

## Direct baseline

The agent writes the round's full table, one entry per finding, and wfctl refuses it when an entry is missing, as it does for code review. An undecided finding needs an entry that says so.

## Decision

wfctl reads the report, lists its findings, and writes one entry for each. The agent's table holds only the findings it decided. A finding the table leaves out is stored with no disposition, which every reader shows as undecided. wfctl refuses an entry whose ID isn't in the report.

The report's SHA-256 decides the round. If the report matches the latest record, wfctl updates that record and keeps the decisions the new table doesn't mention. If the report changed, wfctl writes the next file, such as `findings/plan-review/002.json`. A finding whose ID was in an earlier round links to it, and its earlier decision isn't copied.

wfctl refuses a report that names a finding ID when no heading in the report gives that ID, and prints the line. If a reviewer writes TR-002 as bold text, for example, the report is refused instead of recorded without it. Text in a code block isn't checked, and neither is a plan finding's `Repeats` link, which can name a finding the report no longer lists.

## Diagram

```mermaid
flowchart TB
  subgraph Baseline
    direction TB
    BA["agent's table<br/>(every finding)"] -->|checked against| BR["report"]
    BA -->|written to| BF["round file"]
    BM["measure and status"] -->|read| BF
  end
  subgraph Decision
    direction TB
    DR["report"] -->|"findings and round"| DW["wfctl builds the entries (new)"]
    DA["agent's table<br/>(decided findings only)"] -->|dispositions| DW
    DW -->|writes| DF["round file"]
    DM["measure and status"] -->|read| DF
  end
```

The graphs differ by one component. In the baseline, the entries come from the agent's table. In the decision, they come from the report. When a finding goes undecided, the baseline needs the agent to say so, and the decision needs nothing.

## Considered

- The direct baseline. We didn't choose this because the failure to catch is an agent that never looked at a finding, and that agent wouldn't write an entry saying so either.
- A round number the agent passes in. We didn't choose this because a wrong number would overwrite an earlier round, and the report's hash already says whether it changed.
- Copying a repeated finding's last decision into the new round. We didn't choose this because a decision made against an older plan may no longer hold, and #1039 owns which ones carry over.
- A pattern for each wrong way to write a finding. We didn't choose this because two fixes each listed more forms, and the next review found one they missed.
- Counts by priority in the testing report, as the plan report has. We didn't choose this because every stored testing report would stop reading.

## Consequences

Recording a round takes one command, and running it with an empty table right after the review is enough to show every finding as undecided. A finding deferred in round 1 has to be listed again in round 2, or it reads as undecided there.

If a reviewer edits a report after it was recorded, wfctl treats it as a new round. The rounds then count one more than the reviews that ran.

A report that mentions another review's finding, such as TR-004 of a different feature, is refused until the reviewer rewords the line. A testing finding with no ID still isn't detected.

## Verification

- A test records a report with an empty table and checks that every finding has an entry with no disposition.
- A test removes an entry from the written record and checks that the reconciliation fails, naming the finding.
- A test writes a finding in each form a reviewer used or could use, and checks that the report is refused. Another checks that prose naming a listed finding is still read.
- A two-round test checks that a repeated MAJOR links to the first round and has no disposition.

## Log

- 2026-12-15  proposed  — #1182: plan review and testing review rounds need a record that shows what nobody decided
- 2026-12-15  proposed  — #1182: corrected the count of testing review reports read, from 18 to 19
- 2026-12-15  proposed  — #1182: a report that names an ID no heading gives is refused, after two fixes that matched forms each missed one
- 2026-12-15  accepted  — #1182: the maintainer accepted it in the #1182 session, after the final checks on PR #1225 passed
