---
status: approved
governs: evidence-and-derivation
---

# A finding's identity is its place in a report

## Context

`finding-records-beside-reports` has wfctl name each finding in a review run and check that every one has a record. That needs two things a free-text report doesn't give: a way to point at one finding, and a way to say that a finding in run 3 is the same one raised in run 1, so the second raising doesn't count as a new defect (#1159's second acceptance criterion).

Two readers depend on the answer. `wfctl measure` counts distinct, duplicate, and repeated findings for #1038, and #696 reads what earlier rounds found to brief a later round.

## Verified

- `wfctl/evidence/_measure/_sources.py:143` `_SEVERITY_LINE` matches one line per finding in a report: `BLOCKER`, `MAJOR`, `MINOR`, `WARNING`, or `NIT` written bare in capitals, or `CRITICAL` to `LOW` after `Severity:`. `run_records` (line 154) counts a report's findings with it, and the counts reach `measurement.json`.
- `wfctl/_review.py:1531` `check` completes a run by writing `completed_at` into `run.json`, and nothing rewrites a run folder after that.
- Reports are files named for the reviewer's slot, `<id>.md`, in `reviews/<group>/runs/<NNN>/`.
- `wfctl/_review.py` imports no measurement module, and `_sources.py` already imports `REASONS` and `verdict_at_end` from it, so a module beside the review code, `wfctl/evidence/_findings.py`, can own the parser and measurement can keep reading it. The agent's own approval check keeps its case-blind reader in `_review.py`, which stops on more forms than the count reads.

## Assumed

- Each finding in a report starts with one severity line. A report that puts two findings under one severity line, or one finding under two, numbers them wrong. The coverage check makes that visible, since the agent's table won't line up with wfctl's numbering, and the agent then reports the mismatch instead of recording.
- A report isn't edited after its table is recorded. A format correction happens before the table is recorded, so the stored digest is the corrected report's. If a report is edited later, the digest stored in `findings.json` no longer matches. `wfctl measure` then marks that run's findings partial, and `wfctl review findings` refuses to record the run again, since the new numbering would give an existing ID to a different finding.

## Direct baseline

The agent assigns each finding a free-form ID in its table, such as `F3`, and names an earlier ID when a finding repeats. wfctl stores whatever it's given.

## Decision

wfctl numbers the findings in each counted report by its severity lines, in order, and a finding's ID is `<group>/<run>/<slot>/<n>`, such as `code/003/c2/1`. The parser moves from `_measure/_sources.py` into a new module beside the review code, `wfctl/evidence/_findings.py`, and measurement imports it, so wfctl numbers and counts findings with one rule.

A finding that is the same defect as another carries `same_as`, naming the other finding's ID. The other finding is in the same run for a duplicate, or in an earlier run for a repeat. Following `same_as` back to a finding that has none gives the defect's identity, so a defect raised in runs 1, 2, and 3 has one identity, `code/001/c1/2`, and three findings. wfctl refuses a `same_as` that names a finding with no record, one in a later run, or one that would form a loop.

`findings.json` stores the SHA-256 of each report it numbered, so a later reader can tell whether the numbering still matches the report.

## Diagram

```mermaid
flowchart TB
  subgraph Baseline
    direction TB
    BA["agent's table<br/>(IDs it chose)"] -->|writes| BF["findings.json"]
    BM["measure"] -->|reads| BF
    BS["_sources.py<br/>severity parser"] -->|counts| BR["reports"]
    BM -->|calls| BS
  end
  subgraph Decision
    direction TB
    DA["agent's table<br/>(positions, same_as)"] -->|"wfctl review findings"| DC["_findings.py: number and check (new)"]
    DC -->|reads| DR["reports"]
    DC -->|writes| DF["findings.json"]
    DM["measure"] -->|reads| DF
    DM -->|"calls the same parser"| DC
  end
```

The two graphs differ by one component and one arrow. In the baseline, the IDs in `findings.json` come from the agent, and the parser that counts findings sits in measurement, so the count and the IDs can disagree with nothing to notice. In the decision, one parser in `_findings.py` produces both the numbering and the count. This is built to absorb a change to the report format: a new severity word changes one pattern, and both the coverage check and the measurement follow it.

## Considered

- The direct baseline, IDs the agent chooses. We didn't choose this because wfctl couldn't check that every finding has a record, since it wouldn't know how many findings there are.
- A fingerprint of the finding's text, or of its file and line. We didn't choose this because three reviewers word one defect three ways, and a fix moves the lines, so the same defect gets a new fingerprint each round. Deciding that two findings are the same defect takes reading the code, which is the agent's part of `finding-records-beside-reports`.
- A finding ID the reviewer writes into its report, such as a `### F1` heading. We didn't choose this because it changes every review rubric, and the rubrics are shared with #696 and upstream-derived skills. The severity line is already in every report.
- Two link fields, `duplicate_of` within a run and `repeats` across runs. We didn't choose this because the run in the ID already says which it is, and two fields can disagree.

## Consequences

A finding the reviewer didn't write in the recognized format can't be numbered, so wfctl refuses the table when a report holds a line that opens like a finding in another form, or ends in `Verdict: Request changes` with no recognized finding. The agent then asks the reviewer to correct the format, and no review reruns. The severity words and forms stay the ones the parser already reads. wfctl can't check that a reviewer wrote every concern as a finding, and a concern written only in prose stays unnumbered.

Moving the parser changes no count, so `measurement.json` from before the move still compares with one after it.

## Verification

- A test records a run whose table leaves out one numbered finding, and `wfctl review findings` refuses it, naming the finding.
- A two-run test links a finding in run 2 to one in run 1, and `wfctl measure` counts one distinct defect raised twice.
- A test gives `same_as` a later run's finding, and a loop, and both are refused.
- The existing measurement tests for severity counts pass unchanged after the parser moves.

## Log

- 2026-12-14  proposed  — #1159: depends on the maintainer's choice in `finding-records-beside-reports`
- 2026-12-14  proposed  — #1159: the PR review found that recording a run again after a report changed reassigned IDs, so that is now refused
- 2026-12-14  approved  — Andre, in the #1159 session on 2026-12-14 — https://claude.ai/code/session_01MHpF52ZCRV4Gumnapj4ZYe
