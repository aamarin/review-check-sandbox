---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, design-method
---

# wfctl records each review finding beside its report

## Decision

After the agent reconciles a review run, it hands its disposition table to wfctl (using `wfctl review findings`), and wfctl writes one finding record per finding to `findings.json`, beside the run's reports in the private folder (`review-reports-stay-local.md`). wfctl gives each finding its identity, checks that every finding in the counted reports has a record, and checks that each correcting commit is on the branch. The agent decides each disposition, and wfctl never judges whether a finding is right. `wfctl measure` copies the structured fields into its own records and leaves the typed text where it is. Plan review and testing review findings use the same record, stored in the spec folder beside their reports, as Consequences describes.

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

A security finding is a finding in the `security` group, one marked `security`, or one whose `vulnerability` is `confirmed` or `weakness`, and it uses the same record. Not every security finding is a vulnerability, so an entry can carry `vulnerability`, which is `confirmed`, `weakness`, or `not-security`, and reads as unknown when absent. The agent sets it, and wfctl stores it without judging it.

The run's `findings.json` and reports are in the private folder, outside the state directory. `run.json` stays in the state directory. A run from before #1175 keeps its files in the state directory, and readers check the private folder first. If an older run's record is written again, the new copy goes in the private folder.

By default, a security finding's record keeps only metadata that discloses nothing. A repository that already lets wfctl publish security findings to its tracker keeps the full record instead, since its findings are public once filed. wfctl reads that setting, `file_security_findings`, from `wfctl.json` on the trunk, the same way `wfctl issue create` does, so a branch can't turn it on for itself. If the setting is off, or wfctl can't read it from the trunk, wfctl withholds.

When wfctl withholds, it refuses the finding's summary, evidence ref, and rule name, checks its commits are on the branch, and stores their count instead of the SHAs, since a SHA beside "security finding" names the fix before it ships. The entry lists each field wfctl withheld, so `wfctl measure` reports it as withheld rather than missing. One function picks the withheld fields from the setting. The private folder doesn't change this rule, because `wfctl measure` copies from these records into files that are published, and plan review records are kept in the spec folder. If wfctl refuses to file the finding, the agent saves its details with `wfctl review hold`. A summary in an ordinary finding record has the same exposure as the report it came from, and `wfctl store state` never sends either one (`review-reports-stay-local.md`).

Plan review and testing review findings use the same finding record, at every priority. Today, a MAJOR or MINOR finding that no step fixes is carried from round to round with nothing showing it was never decided. On #434, 14 testing findings stayed open through four plan review rounds this way. The record differs from a code review's in three places:

1. A finding's identity is the ID the reviewer already gives it, such as `PR-043` or `TR-022`. The review skills keep that ID when a re-review carries the finding, so a finding raised again in a later round links to the earlier one without `same_as`. `same_as` is still used for a finding raised again under a new ID.
2. These reviews have no run folder. Each report is one file in the spec folder that the next round overwrites. As a result, wfctl writes one record file per round in the spec folder, beside the report. Each file lists every finding in that round's report with its priority and status, and the disposition the agent recorded for it. The spec folder already holds the report's text, so the record adds no new exposure. A security finding follows the same withholding rule as in a run folder.
3. A correction to the plan or the test plan has no commit. Its evidence is the plan's new identity, under evidence kind `doc`.

A finding with no recorded disposition reads as undecided, never as resolved. This holds when a re-review carries the finding unchanged, too. The record doesn't change any gate. Whether an undecided finding holds the pipeline is decided by #1039, which owns plan review progression. PR comments still get no finding record.

The same file shape serves all three review types, so `wfctl measure` reads them with one reader. Code review records ship first. Plan review and testing review records ship in a later PR built on the same shape, since they need two report parsers, a record file per round, and changes to both review skills.

## Threat model

### Defends against

In a repository that leaves `file_security_findings` off, the withholding rule stops an unfixed vulnerability's details from reaching someone who reads files wfctl can push, before the fix ships. Those readers are anyone with read access to the repository's spec store, since `wfctl store specs` pushes the measurement records, and anyone who can read the state directory once `wfctl store state` pushes it. The agent writing the table isn't trying to leak anything. It might paste a summary or a commit out of habit, since the table for every other finding carries both, or because the disposition table in the conversation does.

The rule doesn't defend against the reports themselves. A security report in the run folder already names the defect, and #1175 decides where those may be stored.

### Must keep catching

1. (W1) A summary on a security group entry: `{"slot": "s1", "n": 1, "summary": "the guard lets a notes push through"}`
2. (W2) An evidence ref on a security finding: `"evidence": {"kind": "test", "ref": "tests/test_guard.py::test_notes_push"}`
3. (W3) A rule name on a security finding: `"rule": "guard/notes-write"`
4. (W4) A correcting commit SHA in the stored record of a security finding: `"commits": ["3f2a9c1"]` stored as given
5. (W5) A finding marked `security: true` in another group: `a code entry with "security": true and a summary`
6. (W6) A finding the agent calls a vulnerability in another group without marking it security: `a code entry with "vulnerability": "confirmed" and a rule`
7. (W7) A custom group that runs the security rubric: `a group named audit whose skill is reviewing-security`
8. (W8) Measurement copying a summary or evidence ref from any finding record into the published records: `a code entry's summary in measurement-records.jsonl`
9. (W9) A branch that turns `file_security_findings` on in its own `wfctl.json` while the trunk leaves it off: `the branch's wfctl.json sets it to true, and a security entry carries a summary`
10. (W10) A trunk whose setting wfctl can't read, such as a clone with no default branch on `origin`: `a security entry carries a summary and the trunk read fails`
11. (W11) A run recorded again with a table that leaves off a security mark the run's earlier record held: `code/003/c1/1 first recorded with "security": true, then again without it and with a summary`

### Accepts

12. (A1) A security finding's severity, slot, disposition, evidence kind, and commit count, which show that a security finding exists and how serious it was: `security/002/s1/1 high applied commit_count 1`
13. (A2) An agent that leaves `security` and `vulnerability` off a security concern raised in another group: `a code entry describing an injection with no security marker`
14. (A3) A filed finding's issue number, which the withheld `ref` would have held, since the issue is public once filed: `Left-open: #1234 in a commit trailer`
15. (A4) The details in the security reports in the run folder, which #1175 decides: `s1.md naming the defect`
16. (A5) The full record of a security finding, summary and commit SHAs included, in a repository whose trunk turns `file_security_findings` on, since that repository already publishes its security findings to the tracker: `security/002/s1/1 with its summary and commits in findings.json`

wfctl can't catch A2, since deciding whether a code finding is a security concern takes reading it, and that's the agent's part. The reviewing skills ask the reviewer to mark it, and the user reads the disposition table in the conversation.

## Log

- 2026-12-14  proposed    — #1159: the record format is the maintainer's decision, written for them to choose
- 2026-12-14  proposed    — #1159: the maintainer asked that a repository opted in to filing security findings keep the full record, so withholding now follows `file_security_findings` on the trunk
- 2026-12-14  accepted    — approved at the permission prompt
- 2026-12-14  amended     — #1159: the maintainer added plan review and testing review findings to the issue's acceptance criteria, so those reviews use the same record, identified by the reviewer's own ID and stored one file per round in the spec folder, and ship in a later PR
- 2026-12-14  accepted    — approved at the permission prompt
- 2026-12-14  amended     — #1159: the PR review found that recording a run again could drop a security mark the first record held, so W11 names that case, and test_recording_again_keeps_the_runs_own_security_mark checks it
- 2026-12-14  accepted    — approved at the permission prompt
- 2026-12-15  amended     — #1175: `findings.json` moves to the private folder with the reports, the withholding rule stays the same, and `wfctl review hold` saves a refused finding's details
- 2026-12-15  accepted    — approved at the permission prompt
- 2026-12-16  amended     — #1175: finding records and reports never leave the machine through `wfctl store state`, as `review-reports-stay-local.md` decides. The withholding rule and the threat model don't change
- 2026-12-16  accepted    — approved at the permission prompt
