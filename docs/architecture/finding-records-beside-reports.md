---
status: proposed
diagram: data-flow
governs: evidence-and-derivation, design-method
---

# wfctl records each review finding beside its report

## Decision

After the agent reconciles a review run, it hands its disposition table to wfctl (using `wfctl review findings`), and wfctl writes one finding record per finding into the run's folder, as `findings.json` beside the reports. wfctl gives each finding its identity, checks that every finding in the counted reports has a record, and checks that each correcting commit is on the branch. The agent decides each disposition, and wfctl never judges whether a finding is right. `wfctl measure` copies the structured fields into its own records and leaves the typed text where it is.

## Boundary

```mermaid
flowchart LR
  subgraph Agent["Reconciling agent"]
    A1["reads the counted reports"]
    A2["decides each disposition,<br/>links repeats and duplicates"]
    A3["writes the table as JSON"]
  end
  subgraph Wfctl["wfctl (review)"]
    W1["numbers each finding<br/>from the report's severity lines"]
    W2["checks every finding has an entry<br/>and every commit is on the branch"]
    W3["writes findings.json<br/>in the run folder"]
  end
  subgraph Measure["wfctl measure"]
    M1["copies ids, dispositions,<br/>links, and commits"]
    M2["counts distinct, duplicate,<br/>rejected, and fixed findings"]
  end
  A1 --> A2 --> A3
  A3 -->|"wfctl review findings"| W2
  W1 --> W2 --> W3
  W3 -.->|"read later"| M1 --> M2
  A3 --x|"a finding wfctl didn't number"| W2
  W3 --x|"typed text"| M1
  W3 -. "no findings.json" .-> M3["dispositions read as unavailable"]
```

A solid arrow is a call, and a dotted arrow is a file read later. A crossed edge is what the receiving side refuses: wfctl refuses a table with an entry for a finding it didn't number or missing one it did, and `wfctl measure` never copies typed text.

## Context

When a review run is reconciled, the agent reports a disposition table in the conversation (`fanning-out-code-review` Step 5), and nothing stores it. Reports are free text with no finding ID. As a result, the baselines recovered for #1062 had per-finding dispositions only in a transcript, or not at all. #1038 needs counts of distinct, duplicate, rejected, and fixed findings to measure review yield, and #696 needs to know what earlier rounds found so a later round can skip rebuilding that context.

A review run's folder, `reviews/<group>/runs/<NNN>/` in the branch's state directory, already holds `run.json` and one report per reviewer. `wfctl measure` reads both, and counts each report's findings by matching its severity lines (`_sources.run_records`).

## Direct baseline

The agent appends its disposition table, as Markdown, to a `dispositions.md` file in the run folder, and `wfctl measure` counts the rows by disposition. No command, no identity, no check. A re-raised finding is recognized only by a person reading two tables, and a table with a missing row looks the same as a complete one.

## Owns truth

The agent decides what each finding is worth: whether it holds, which disposition it gets, and whether it's the same defect as another finding. wfctl can't decide this, since it takes reading the code. wfctl decides which findings exist and what each one is called, and checks that each has an entry. The agent shouldn't decide that, because a table with a row left out is the failure #1159 exists to catch, and the agent that left the row out can't catch it.

## Considered

- The direct baseline, a Markdown table in the run folder. We didn't choose this because nothing can tell a complete table from one missing a row, and the acceptance criteria need a test that fails on a missing record.
- Finding records in the spec folder, beside the measurement. We didn't choose this because the spec folder is published to the spec store, and a finding's summary and reason are text someone typed, which can describe a security defect. The run folder already holds the same text in the reports.
- Commit trailers on each fix commit, extending `Corrects`. We didn't choose this because a rejected or deferred finding has no commit to carry it, and those are the dispositions #1038 needs counted.
- An identity computed from the finding's text or its file and line. We didn't choose this because reviewers word one defect differently, and a fix moves the lines. `1159-finding-identity-from-report-position` explains the identity chosen.
- Requiring the record before `review check` completes the run. We didn't choose this because it would add a condition to review completion, and changing what a review requires is out of scope for this issue.

## Consequences

`fanning-out-code-review` Step 5 gains one step: after the table is reported, the agent records it. A run with no `findings.json` stays complete, and `wfctl measure` reports its dispositions as unavailable rather than zero.

A security finding is a finding in the `security` group or one marked `security`, and it uses the same record. Not every security finding is a vulnerability, so an entry can carry `vulnerability`, which is `confirmed`, `weakness`, or `not-security`, and reads as unknown when absent. The agent sets it, and wfctl stores it without judging it.

Until #1175 decides where security findings may be stored, a security finding's record keeps only metadata that discloses nothing. wfctl refuses its summary, evidence ref, and rule name, checks its commits are on the branch, and stores their count instead of the SHAs, since a SHA beside "security finding" names the fix before it ships. The entry lists each field wfctl withheld, so `wfctl measure` reports it as withheld rather than missing. One function picks the withheld fields, so #1175 replaces it with the project's policy without changing the format. The details stay in the conversation, as `resolving-engineering-findings` already says. The run folder is in the state directory, which `wfctl store state` pushes, so a summary in an ordinary finding record has the same exposure as the report it came from, and #1175 covers both.

Plan-review findings and PR comments don't have a run folder, so they get no finding record here. They are counted as today, by severity only.

## Log

- 2026-12-14  proposed    — #1159: the record format is the maintainer's decision, written for them to choose
