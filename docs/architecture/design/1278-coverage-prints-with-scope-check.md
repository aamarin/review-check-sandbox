---
status: proposed
governs: evidence-and-derivation, design-method
---

# Acceptance coverage prints with the scope check

## Context

`plan-covers-agreed-criteria.md` decides that wfctl checks every agreed criterion against the test plan, and that plan review, analyze, and pre-open report the result. This record decides where the code goes and which command prints it.

Eight skills and commands already run `wfctl scope check` and carry a permission rule for it: both copies of test planning, clarify, plan review, analyze, implement, and both copies of orchestrate. Each new command a skill runs needs its own `allowed-tools` entry in that skill's wrapper, and a wrapper that misses one asks the user for permission every time.

`walkthrough-evidence-goes-stale.md` adds a second reader of the test plan. With the `Inputs` reader in `_scope.py`, that makes three readers of the same table format.

## Verified

- `wfctl/agents/commands/plan-review.md`, `speckit.analyze.md`, `speckit.implement.md`, `test-planning.md`, `speckit.clarify.md`, `speckit.orchestrate.md`, `wfctl/agents/skills/speckit-orchestrate/SKILL.md`, and `wfctl/agents/skills/test-planning/SKILL.md` each list `Bash(wfctl scope check*)` in `allowed-tools`.
- `wfctl/evidence/_scope.py:331` maps the scope state to the exit code: 0 for `matches` and `settled`, 1 for `changed`, and 2 otherwise.
- `wfctl/evidence/_scope.py:469` reads the test plan's `Inputs` table with its own loop over `## ` headings and `|` rows.
- `wfctl/evidence/_pre_open.py:65` lists pre-open's checks in `CHECKS`, and adding a check is one function and one entry there.
- `wfctl/evidence/_scope.py` is 638 lines long.

## Assumed

- Callers of `wfctl scope check` decide what to do about the scope from its exit code. If a skill reads the code as "the scope changed" and coverage also set it, an uncovered criterion would send the agent to record a scope change. That's why coverage leaves the exit code alone.
- A plan review or analyze run turns a `✗ acceptance-coverage` line into a finding. If a run ignores the line, pre-open still reports it before the PR, and the cost is a criterion found after the code.

## Direct baseline

A new command, `wfctl scope coverage`, prints the coverage and exits 1 when a criterion is uncovered. Its code goes in `_scope.py` beside the scope check, and each of the eight wrappers gains a permission rule for it. Pre-open calls the same function.

## Decision

`wfctl scope check` prints the coverage after its scope lines. The code goes in a new module, `wfctl/evidence/_coverage.py`, and `_scope.py` calls it. The exit code stays the scope's, so a caller that reads it sees no new meaning. Pre-open runs coverage as its own `acceptance-coverage` check, where an uncovered criterion is a problem the agent fixes.

The test plan's tables get one reader, `plan_table(text, heading)`, in a new module, `wfctl/evidence/_plan_tables.py`. The coverage check and the stale walkthrough check use it. The `Inputs` reader in `_scope.py` uses `table_lines` from the same module, which reads every row under the heading, since its save refusals must not miss a row that follows a blank line. The stale walkthrough check goes in `wfctl/evidence/_walkthrough.py` and runs only in pre-open, since it compares the evidence with HEAD.

## Diagram

```
            baseline                                decision

skills      ┌──────────────┐ ┌──────────────┐     ┌──────────────┐
(stable)    │ 8 wrappers   │ │ 8 wrappers   │     │ 8 wrappers   │
            └──────┬───────┘ └──────┬───────┘     └──────┬───────┘
                   │ runs           │ runs (new)         │ runs
════ wfctl command line ════════════╪════════════════════╪══════════════
            ┌──────▼───────┐ ┌──────▼───────┐     ┌──────▼───────┐
            │ scope check  │ │scope coverage│     │ scope check  │
            └──────┬───────┘ └──────┬───────┘     └──┬────────┬──┘
                   │ calls          │ calls          │ calls  │ calls
            ┌──────▼────────────────▼──────┐  ┌──────▼──┐ ┌───▼────────┐
            │ _scope.py (+ coverage)       │  │_scope.py│ │_coverage.py│
            └──────────────┬───────────────┘  └────┬────┘ └───┬────────┘
                           │ reads Inputs          │ reads    │ reads
                      test-plan.md          ┌──────▼──────────▼───┐
                                            │ _plan_tables.py(new)│
                                            └─────────────────────┘
```

Both graphs keep the eight wrappers above the command line. The baseline adds one command and eight `runs` arrows, one per wrapper, and puts a second reason to change in `_scope.py`. The decision adds no command and no wrapper arrow, and adds two modules below the command line. The change it absorbs is a ninth skill that needs the coverage. In the baseline, that skill needs two permission rules and has to know to run both commands. In the decision, it needs the one rule it already has.

## Considered

- **The direct baseline above.** We didn't choose it because every wrapper needs a second rule, and a skill that runs only the scope check never sees the coverage.
- **Make an uncovered criterion set exit code 1.** We didn't choose it because callers read 1 as "the scope changed" and would try to record a scope change.
- **Keep coverage in `_scope.py`.** We didn't choose it because the scope check reads the issue and the agreed copy, while coverage reads the test plan, so the two change for different reasons.
- **Check coverage only at pre-open.** We didn't choose it because the code is already written by then, and the issue asks for the gap before implementation.

## Consequences

Every skill that already runs the scope check shows coverage with no wrapper change. Plan review and analyze each gain one line in their skill text, saying that a `✗ acceptance-coverage` line is a finding.

A skill can read the scope check's exit code as 0 while coverage reports a gap. Pre-open is what enforces coverage, and the plan review finding is what stops it earlier.

Before a test plan exists, the scope check prints one `ℹ` line for coverage and nothing else.

## Verification

- A test runs `wfctl scope check` with one uncovered criterion and asserts the `✗ acceptance-coverage` line and exit code 0.
- A test runs pre-open with the same plan and asserts an `acceptance-coverage` problem of kind `fix`.
- `_scope.py` no longer contains its own table loop, and `.github/scripts/check_imports.py` passes with the two new modules in `evidence`.

## Log

- 2026-12-18  proposed  — #1278 level 3, choosing where the coverage check lives and which command prints it
