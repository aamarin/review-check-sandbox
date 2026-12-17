# Post-code rubric

The post-code reviewer judges the tests a change added against the test plan,
in four dimensions. Each dimension has its own section in the report, and each
section says what it checked, including when it found nothing. The report's
shape and its rules are in `post-code-report.md`.

The reviewer runs nothing. It reads the plan, the commits in the run, the
plan's `Implementation` section, and the suite's recorded result, and judges
the evidence they hold.

## 1. Requirements and risk coverage

This dimension asks whether the plan covers what the sources state.

1. **Traceability.** Every requirement, acceptance scenario, accepted record,
   and policy rule the plan's sources state has an obligation. Name each one
   that doesn't.
2. **Missing scenarios.** Each technique and failure family the plan marks as
   applying has a case, and a family marked `no` has a reason that holds for
   this change.
3. **Unchanged code the change affects.** Read the diff for each function or
   value the change modifies, then look for unchanged code that calls or reads
   it. Each one needs an obligation, or a reason in the plan that it's
   unaffected. Report a missing one as a missing scenario. Once #986 adds that
   list to the plan, check the list instead of building your own.
4. **Open pre-code findings.** Read `testing-review.md` and the plan's
   `Assessment`.
   1. An open `BLOCKER` or `MAJOR` pre-code finding whose `About` names an
      obligation keeps that obligation `unresolved`, and its Evidence cell
      names the finding's ID.
   2. List every other open pre-code finding here, and not under
      `### Findings`. It changes no status and adds no severity.
   3. An open pre-code finding with a `Decides` field stays with the person it
      names, whatever its priority. Carry it as an open finding at `WARNING`
      or above, with the same ` · Decides: <who>`, unless an `answered:` line
      closes it (`post-code-report.md` rule 21). The coordinator doesn't
      settle it.
5. **No pre-code review recorded.** If `testing-review.md` is missing, or
   `Assessment` is pending or carries only `/plan-review`'s
   `Reviewed: plan.md <id>` line, report one `WARNING` saying no pre-code
   testing review is recorded. Then check every obligation's selection
   yourself, under this dimension.
6. **A stale `Assessment`.** If `Assessment` carries
   `Reviewed: test-plan.md (planned part) <id>`, compute the planned part's id
   at the head, as `SKILL.md` says. If the two differ, report one `WARNING`
   naming both, and check every obligation's selection yourself rather than
   relying on `Assessment`.

## 2. Plan fulfillment

This dimension asks whether each obligation is met at the head.

1. **Status.** Give each obligation one status, by the mapping in
   `post-code-report.md`. The status follows the plan's disposition: an
   `exemption claimed` obligation reads `exempted` or `unresolved`, never
   `verified`, even when a test happens to show it, since the plan asked
   for an exemption and the reviewer judges that claim. A supplemental case has no row in `Cases`, so find
   it in its `Case evidence` row and judge it against the obligation that row
   names.
2. **Assertions.** A test meets its obligation only when its assertion checks
   the expected outcome, not a stand-in such as an exit code or a file's
   presence. Judge the assertion by what `clean-code/references/tests.md`
   says makes a test valuable. Don't restate that list here or in a report.
3. **Changed, removed, and skipped tests.** Run `git show` on each commit in
   the run. A test the commits remove or skip, or one whose expectation
   changed to match new behavior, is a finding unless an obligation in the
   plan accounts for it.
4. **Rows that wait on a person.** A `Case evidence` row carrying a `Decides`
   becomes an open finding with the same `Decides`, unless an `answered:` line
   closes it (`post-code-report.md` rule 21). That covers
   `not written: <why>. Decides: <who>`, a case or walkthrough that wasn't
   run, and a late case's `escalated: <why>. Decides: maintainer`. A case that
   wasn't written or run leaves its obligation `unresolved`. A late case keeps
   the status its evidence gives it, and its question still reaches the
   person.
5. **Residual risk.** End the section with every obligation that is exempted,
   accepted risk, or unresolved, since the maintainer decides on those.

## 3. Structural coverage

This dimension asks whether the plan's `Gaps` table accounts for every decision
in the changed lines.

1. The `Coverage` line names what was read. Each decision the diff shows in
   the changed lines is either covered by a case or has a `Gaps` row.
2. **Justified exclusions.** A `no test` reason has to hold under the testing
   policy. A reason the policy doesn't support is a finding.
3. **Escalated gaps.** An `escalated:` `Gaps` row stays open until the person
   its `Decides` names answers it. It isn't a justified exclusion. Carry it as
   an open finding with the same `Decides`, unless an `answered:` line
   closes it (`post-code-report.md` rule 21).
4. **No default threshold.** Apply no coverage percentage unless an accepted
   policy sets one, and say in the section which it was.

## 4. Defect detection

This dimension asks whether the tests would catch the defects the plan worried
about.

1. **Failing-commit claims.** Each case marked `Fails before` names a failure
   line and a commit. Judge the claim without a replay, and mark it
   `not replayed`. A claim supports `verified` when the failure line is an
   assertion about the expected behavior, not a setup error such as a missing
   import, and the commit holds what the claim's form says:
   1. `failed at <commit>`: the commit holds the test without the code that
      makes it pass.
   2. `failed before <commit>`: the commit holds the test and the code
      together.
   3. `failed before <commit>` with a note that the case came after its code:
      the commit holds the code, the test comes from the branch, and the row
      says why the case came late.
   A case for an obligation whose outcome is `the maintainer has the outcome`
   gives only IDs and commits. Don't ask for its failure line, and judge the
   claim from the commits, as `post-code-report.md` rule 22 says.
   If the testing policy asks for a separate failing commit and grants no
   exemption for the case, a `failed before` claim of either form doesn't
   meet it. The claim still supports `verified` when it holds, and the
   departure from the policy is a `WARNING` naming the policy rule, ending
   ` · Decides: maintainer`, unless an `answered:` line closes it
   (`post-code-report.md` rule 21).
2. **#961's recorded result.** Once #961's check has recorded a result for a
   failing-commit claim, use that result instead of `not replayed`.
3. **Regression protection.** A regression case's failure line reproduces the
   defect it guards against.
4. **Mutation and exploration evidence.** Read the evidence #880 records when
   the plan cites some. If there is none, write "No mutation or exploration
   evidence was recorded." The absence counts as neither a pass nor a failure.
5. **Surviving mutants.** A survivor in #880's evidence is a finding unless a
   later test kills it, you confirm from the code that the mutant is
   equivalent, or a person accepted it as a risk. The implementing agent's
   equivalence claim doesn't close a survivor on its own, so check the code.
6. **A supplemental case that can't fail before.** A supplemental case for
   behavior the change adds, whose row says it can't fail before the change,
   is a note here for the maintainer, not a finding, until #1046 decides
   whether such a case counts as a late case.
