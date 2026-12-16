---
status: accepted
governs: design-method, evidence-and-derivation
---

# One rule keeps security details out of plan files

## Context

`plan.md` and `test-plan.md` are pushed to the spec store. If a repository keeps its security findings private, neither file can describe a weakness that isn't fixed. `/plan-review` has a rule for this, and it has three problems:

1. The design record `1039-plan-repeats-counted-from-report` covers the rule only for the reassessment. The rule also applies to an item for the maintainer, an escalation, and an answer.
2. The test plan contract and the testing rubric don't mention it. An answer that leaves out its details is graded a BLOCKER, and an escalation with no finding behind it has no ID to give.
3. The agent reads the setting with `git show origin/HEAD:wfctl.json`. After `git remote set-head origin <branch>`, that command reads the branch's own copy, so a branch can turn the rule off for itself.

`security-findings-filing-opt-in` already decides who reads this setting. wfctl reads it from the trunk, and its threat model covers the third problem as E4.

## Verified

- `wfctl/_review.py`, `trunk_security_findings`, refuses when the trunk or `origin`'s default branch is the branch checked out, on a detached HEAD, and when the clone doesn't fetch every branch.
- `wfctl/cli.py`, `_refuse_security_finding`, and `wfctl/evidence/_findings.py` both call it. No command prints its answer alone.
- `wfctl/agents/commands/plan-review.md` and `speckit.tasks.md` both grant `git show origin/*:wfctl.json`.

## Assumed

- The agent follows the rule once it has the answer. This would be false if a live run wrote a finding's details after the command refused.

## Direct baseline

Keep `git show`, and add the branch checks to the rule's text. The agent compares the default branch with the branch checked out before it trusts the copy it read.

## Decision

The rule stays in one place, "What a security finding puts in the plan files" in `/plan-review`, and covers five things: the item for the maintainer, the escalation, the reassessment, the answer, and everything the test plan and `tasks.md` say about testing that answer. The test plan contract, the testing rubric, and `/speckit.tasks` point to it.

wfctl tells the agent whether the rule is off (using `wfctl check security-findings`). The command calls `trunk_security_findings` and exits 0 only when the trunk allows security details. Any other exit, including a command that can't run, keeps the rule on. The `git show` grant is removed from both commands.

Where the rule is on:

1. An escalation with no finding behind it is named by its own `E` ID.
2. An `answered:` line says who answered and where, and that the maintainer has the outcome. The testing rubric accepts that line as the outcome's source.

A private answer still gets a test. The files that get pushed follow it by ID only:

1. The test plan has an obligation for the answer. Its `Expected outcome` says only `the maintainer has the outcome`, and its other rows give IDs and commits.
2. A task for that obligation names only the IDs. This holds even when the trunk allows security details, since that setting covers `plan.md` and `test-plan.md` and not `tasks.md`.
3. The implementing agent asks the maintainer for the outcome before it writes the test, and doesn't push the failing test before the fix.
4. The review after the code doesn't quote the answer or say what its test checks. It asks the maintainer to confirm that the test shows their answer. The `answered:` line closes the question without the reviewer reading the answer, so a private answer can't hold the review open.

## Diagram

```mermaid
flowchart LR
  subgraph Baseline
    direction TB
    BA["/plan-review and /speckit.tasks"] -->|"read with git show"| BT["wfctl.json on origin/HEAD"]
    BI["wfctl issue and wfctl review findings"] -->|call| BF["trunk_security_findings"]
    BF -->|"reads, after branch checks"| BT
  end
  subgraph Decision
    direction TB
    DA["/plan-review and /speckit.tasks"] -->|run| DC["wfctl check security-findings (new)"]
    DC -->|calls| DF["trunk_security_findings"]
    DI["wfctl issue and wfctl review findings"] -->|call| DF
    DF -->|"reads, after branch checks"| DT["wfctl.json on origin/HEAD"]
  end
```

The baseline has two readers of the setting, and the decision has one. If the branch checks change, the baseline changes the code and two commands' text, and the decision changes only the code.

## Considered

- The direct baseline. We didn't choose this because it copies the checks into text in two commands, where each copy can fall behind the code.
- A field in `wfctl status --json`, which `/plan-review` already reads. We didn't choose this because every status call would run extra git commands for an answer only these two commands need.
- Copying the rule into the test plan contract. We didn't choose this because the copies can drift apart, and a pointer is enough.

## Consequences

This doesn't need a threat model. The command reports the answer of an existing control, and what that control refuses doesn't change. The rule itself is guidance for the agent, which `references/threat-model.md` says isn't a control.

It keeps that control's known limit: an agent that points `origin/HEAD` at some other branch it pushed still turns the rule off (E3).

`plan-review.md` and `testing-review.md` still hold each finding in full. #1175 decides where those details can go.

## Verification

- A test points `origin/HEAD` at the branch checked out, with the setting on in that branch, and checks that the command refuses. Others cover a detached HEAD and the trunk's own checkout.
- A test checks that a trunk with the setting on exits 0.
- Text tests check the pointers, the `E` ID, the rubric's short answer, and that neither command still grants `git show`.
- A live run with the setting off writes only IDs in the plan files.
- Text tests check that a private answer gets an obligation, that its task and case rows give only IDs and commits, and that the review after the code closes its question without quoting it.

## Log

- 2026-12-15  proposed  — #1190 gaps 3, 4, 9, and 11: the rule was recorded for the reassessment only, and a branch could turn it off for itself
- 2026-12-15  accepted  — Andre, in the #1190 session, after plan review round 1 and before any code was written
- 2026-12-16  amended   — #1190 PR review: an answered question had no test, so the rule now also covers the obligation, the task, the test, and the review after the code for a private answer
- 2026-12-16  accepted  — Andre, in the #1190 session, to the amendment as written in 41e8bce9
