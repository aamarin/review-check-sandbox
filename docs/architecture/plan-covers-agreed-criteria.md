---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, design-method
---

# wfctl checks the test plan against the agreed criteria

## Decision

wfctl checks that every acceptance criterion in the agreed scope has at least one test plan obligation that covers it. It numbers the criteria `AC1`, `AC2`, and so on, in the order `agreed-scope.md` lists them under the heading titled "Acceptance criteria", or, with no such heading, the first one that mentions them. An obligation names a criterion by writing its number in the `Source` column.

The check is named `acceptance-coverage`. `wfctl scope check` prints it, and plan review and analyze already run that command. `wfctl pre-open` runs it as one of its checks. There is no review group for it, since the check needs no reviewer's judgment.

wfctl answers two questions about each criterion, and one answer doesn't hide the other:

1. **Is it covered?** It is when an obligation naming it is `planned` or `reused` and lists a case, or is `exemption claimed` or `accepted risk`. Any other disposition covers nothing, and wfctl reports it for the agent to fix.
2. **Is it waiting on the maintainer?** It is when any obligation naming it is `escalated`.

A criterion that is neither is **uncovered**. The agent adds an obligation, or asks the maintainer to remove the criterion by amending the issue.

## Boundary

```mermaid
flowchart LR
  subgraph maint ["maintainer"]
    issue["writes the acceptance criteria"]
    amend["amends the scope"]
  end
  subgraph agent ["agent"]
    plan["writes obligations, Source names ACn"]
  end
  subgraph files ["spec folder"]
    scope[("agreed-scope.md")]
    tp[("test-plan.md")]
  end
  subgraph wf ["wfctl"]
    check["numbers the criteria, reads Source and Disposition"]
    out["covered, waiting on the maintainer, or uncovered"]
  end
  issue -.-> scope
  amend -.-> scope
  plan -.-> tp
  scope -.-> check
  tp -.-> check
  check --> out
  agent --x|"every criterion is covered"| out
```

Dotted edges are files read later, and the solid edge is the check's result. The red edge is what wfctl never accepts: the agent's own statement that the plan covers every criterion.

If the test plan's `Inputs` row for `agreed-scope.md` doesn't match the current file, the check reports that the plan was written against an earlier scope and checks nothing. A plan with an older `issue #<n>` row is compared by that row's id in the same way. If the agreed scope has no acceptance criteria heading, the check says there is nothing to cover.

## Context

The maintainer repeatedly reopens the issue to compare each acceptance criterion with the delivery. In #1212 and #1181, a criterion went missing from the plan even though every planned task had a test. Currently, plan review compares the plan with `spec.md` only, and analyze traces criteria to tests within the spec, plan, and tasks. Neither reads the issue, so a criterion the spec dropped stays dropped.

#1183 saved the agreed issue text in the spec folder and added a pass at PR time that marks each criterion met or open. That pass comes after the code is written, when a missing criterion costs the most to add.

## Direct baseline

Plan review's deterministic checks gain one item. The reviewer reads `agreed-scope.md` beside `spec.md` and confirms that the plan addresses every criterion. Analyze gains the same item. No code changes.

## Owns truth

wfctl checks whether every agreed criterion has an obligation. The agent shouldn't answer, since it wrote the plan and would be grading its own work. A violation shows in two files the work already produces, so the rule becomes a check (`a-rule-is-expressed-as-a-check.md`).

The agent decides which obligation covers a criterion, and the testing reviewer judges whether it does so well. wfctl checks only that some obligation covers it, and the testing reviewer answers for each criterion whether its cases would show the agreed behavior.

The maintainer decides whether a criterion leaves the scope, by amending the issue (`agreed-scope-kept-with-specs.md`).

## Considered

- **The direct baseline above.** We didn't choose it because the same agent that wrote the plan would check it, and nothing shows when it skipped a criterion. That is the failure #1212 and #1181 showed.
- **A review group for the check.** The maintainer asked about this on 2026-12-18 and agreed to name the check instead. We didn't choose it because a group adds a review round on every commit for a result that needs no judgment.
- **Match a criterion by its text instead of a number.** We didn't choose it because an editorial fix to a criterion would break the match, and a table cell holds a short number better than a sentence.
- **Map criteria through the spec's requirements.** We didn't choose it because a change on the no-spec route has no `spec.md`, and a mapping through the spec hides a criterion the spec dropped.

## Consequences

The test plan contract no longer says wfctl's code doesn't parse the plan. wfctl reads the `Source`, `Disposition`, and `Cases` columns of `Obligations`, as it already reads `Inputs`. The `test-planning` skill writes `AC<n>` in `Source` for each obligation that delivers a criterion.

A criterion the maintainer adds later gets the next number and shows as uncovered. Inserting a criterion between two others renumbers the ones after it. In both cases `agreed-scope.md` changes, the plan's `Inputs` row no longer matches, and the check sends the agent to `/test-planning` before it reports coverage again.

The whole-delivery assessment stays with #1147, which can read this check's result.

## Log

- 2026-12-18  proposed    — #1278 narrowed to a plan-time coverage check and a stale walkthrough check (maintainer, chat)
- 2026-12-18  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-19  amended     — #1278: an older `issue #<n>` row is compared too (maintainer, chat)
- 2026-12-19  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-19  amended     — #1278: an escalated obligation shows beside a covering one, only listed dispositions cover, a planned one needs a case, and the titled heading wins (maintainer, independent acceptance review)
- 2026-12-19  accepted    — by the agent under auto-approve, with no person asked
