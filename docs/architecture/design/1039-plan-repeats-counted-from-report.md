---
status: accepted
governs: design-method
---

# The plan review report counts repeated findings

## Context

The shared method in `resolving-engineering-findings` stops a third correction of one rule until the agent reassesses the approach. It counts corrections with `wfctl corrections`, which reads `Corrects` trailers on the branch's commits. Plan revisions are edits to `plan.md` in the spec folder, which is gitignored and never committed on the branch, so that count is always empty for a plan. The #1174 snapshot says the method's commit trailers don't apply to plan review, and nothing replaces them.

This matters because the pattern the rule exists for happens in plan review. On #622, runs 2 - 10 each found one more way of writing a `gh` command that got past a text-matching check, and each revision patched that one instance.

The count needs a source that records every correction of a plan finding across rounds, and that the planning agent can't shape to avoid the rule.

## Verified

- `.agents/skills/resolving-engineering-findings/SKILL.md` step 4 counts with `wfctl corrections <rule>`, which reads the `Corrects`, `Reassessed`, and `Counted` trailers of each commit the branch adds to the trunk.
- The #1174 snapshot's `plan-review.md` revise step 2: "Its checking, materiality, and disposition steps apply here, and its commit trailers don't."
- `wfctl/agents/skills/plan-review/SKILL.md` step 3 item 5: a re-review carries every earlier finding forward under its earlier ID and marks it `fixed` or `open`.
- `wfctl feature-paths` puts this branch's spec folder at `/home/pfms/wfctl-specs/1039-plan-review-convergence`, outside the working tree.

## Assumed

- The reviewer recognizes a repeat of an earlier finding's family. This would be false if #1038's replay of #622 shows the reviewer marks no `Repeats` link on the runs where the history shows one.
- A family named by the reviewer matches the rule the fix changes closely enough for the count to be useful. A reviewer that links too broadly makes the agent reassess early, which costs one section of `plan.md` and no round.

## Direct baseline

The planning agent names a rule for each plan fix, the way the shared method names one for a commit, and writes it on a handoff line. Before each fix, it counts the earlier handoff lines with the same rule name.

## Decision

Before each fix, wfctl now gives the count, as `plan-corrections-from-round-records` decides. The count described below is only the reviewer's check afterward, which reads the report and can miss a finding that reopened. `1190-plan-files-security-exception` now covers the whole security exception, including who reads the setting.

The reviewer marks a new finding `Repeats PR-NNN` when it's the same kind of defect as an earlier finding in the report that a revision fixed, using an #871 family name where one fits. The links group findings into a family, and the count for a finding is the number of `fixed` findings in its family, read from the report. `references/report-format.md` is the one definition of which findings form a family and how they're counted. A revise run leaves the report unchanged, so its findings stay `open` until the next review. That's why the agent also counts the findings of the family that the current run has already fixed, or will fix before this one.

When the count reaches two, the agent writes the shared method's reassessment, `references/reassessment.md` unchanged, into a `## Reassessment` section of `plan.md` before the third fix. A security family is the exception. Its section holds only the finding IDs, the choice, and a line saying the maintainer has the answers, because the spec store is pushed. The exception is off only where the trunk's `wfctl.json` sets `file_security_findings` to `true`, as in this repository. If the agent can't read the trunk's copy, the exception stays on. A review that carries an earlier report's findings and finds a family with three fixed findings and no reassessment for it in `plan.md` raises a MAJOR `Assumption Challenge` finding.

## Diagram

```
             baseline                                  decision

          ┌─────────────────┐                       ┌─────────────────┐
skill     │ reviewer        │──writes──► report     │ reviewer        │──writes──► report
(stable)  │                 │                       │                 │   + Repeats (new)
          └─────────────────┘                       └───────▲─────────┘
═══ skill read-only / command edits (plan-review-boundaries) ╪═══════════════════
                                                            │ reads plan.md
          ┌─────────────────┐                       ┌───────┴─────────┐
command   │ planning agent  │──writes──► handoff    │ planning agent  │──reads───► report
(volatile)│ (names a rule)  │   (rule line, new)    │                 │──writes──► plan.md
          │                 │──reads───► handoff    │                 │  ## Reassessment (new)
          └─────────────────┘                       └─────────────────┘
```

Both graphs have the same two components and one divider. The baseline adds a loop where the planning agent writes the count and then reads it. The decision has no such loop: the reviewer, on the read-only side, writes the count's source, and the agent reads it. The change it absorbs is a new instance of a family the agent didn't expect. In the baseline, a new rule name restarts the count. In the decision, the reviewer links the instance, whatever name the agent would have given it.

## Considered

- `wfctl corrections` over commits. We didn't choose this because plan edits are never commits on the branch, so the count is always empty, and the shared method says an absent count must not be read as zero.
- The direct baseline, a rule name the agent writes. We didn't choose this because the agent that wrote the plan both names and counts its own corrections, so a new name restarts the count. The handoff is also shared by every branch when `WFCTL_STATE_DIR` is set.
- A wfctl reader of the `Repeats` links that warns in `wfctl status`. This is sound, and `a-rule-is-expressed-as-a-check` prefers it. We didn't choose it now because `plan-edit-requires-new-review` fixes wfctl's reader of the report at two lines, and adding a third is a change to that record. It's the next step once the maintainer agrees to extend that record or #1159's finding record lands.
- A new dispositions file in the spec folder holding the family. We didn't choose this because the report already carries every finding forward by ID, and a second file overlaps #1159's record.

## Consequences

A plan gets a decision about its approach by the third instance of one defect family, and the decision is in `plan.md`, where the next reviewer and the person read it. The count needs no new state and no change to wfctl.

The count depends on the reviewer's judgment, and the rule is checked by a reviewer finding, not deterministically. A reviewer that misses a repeat leaves the agent patching instances, which is today's behavior.

## Verification

- A test that `report-format.md` documents the `Repeats` field and the skill's step 6 lists it.
- #1038's replay of #622: whether the reviewer links runs 2 - 10's findings to PR-004, and whether the reassessment comes at run 3.
- Exercise a re-review on a fixture report with a family of two fixed findings and a third open: the agent writes `## Reassessment` before editing for the third.

## Log

- 2026-12-14  proposed  — #1039 plan-review convergence design
- 2026-12-14  revised  — the count reads the whole family, defined once in `report-format.md`, after plan review round 3
- 2026-12-14  revised  — the count also includes the current run's own fixes, after CodeRabbit's review of PR #1195
- 2026-12-15  revised  — a security family's answers stay out of `plan.md`, after security review run 003
- 2026-12-15  accepted  — Andre, in the #1039 session, after the final checks on PR #1195 passed.
- 2026-12-15  amended   — #1190 gap 6: the exception reads the trunk's setting, and stays on when that read fails
- 2026-12-15  amended   — #1190 gaps 9 and 10: wfctl counts before each fix, the reviewer's count stays as a check afterward, and the security exception has its own record
- 2026-12-15  accepted  — Andre, in the #1190 session, for the gaps 9 and 10 amendment
