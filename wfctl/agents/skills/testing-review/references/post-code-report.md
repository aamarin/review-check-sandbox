# Post-code report

A post-code testing reviewer writes one report per run, at
`<reports folder>/<id>.md`, such as `t2.md`. It writes nothing else. Three
readers depend on the report's shape:

1. `wfctl review check`, which reads only the `Reviewed` line and the verdict
   at the end.
2. The agent running the panel, which reads the statuses and findings at
   `fanning-out-code-review` Steps 4 and 5.
3. The maintainer, who reads what the coordinator relays and the PR body.

## Form

````markdown
## Testing review: <branch>

Reviewed: <the run's head, 7 or more hex digits>
Plan: <git blob id of test-plan.md, or "none: no test-plan.md">
Policy: <comma-separated record paths, or "none">
Verification: <"full pass at <head>", "light pass at <head>", "none declared", or "none recorded at <head>">

| Obligation | Status | Evidence | Finding |
| --- | --- | --- | --- |
| O1 | verified | C1 tests/test_x.py::test_y, failed at a1b2c3d (`AssertionError: …`, not replayed), passes at 9f8e7d6 | |
| O2 | unresolved | C2 asserts only the exit code | 1 |
| O3 | exempted | testing-policy.md, Exemptions: a docs-only change | |
| O4 | accepted risk | maintainer, issue comment on #42, read: "I accept O4 untested until #50 lands" | |
| O5 | withdrawn | merged into O1 | |
| O6 | verified | C6 tests/test_x.py::test_z, failed before 4c5d6e7 (`AssertionError: …`, not replayed; the case came after its code), passes at 9f8e7d6 | 3 |
| O7 | unresolved | withdrawn as "merged into O12", which isn't in the plan | 2 |

### Requirements and risk coverage

<Each source the plan names, and any behavior a source states with no
obligation. Open pre-code findings. "Found nothing" is written out.>

### Plan fulfillment

<Each obligation's status, and why each one that isn't verified isn't. Then
the tests the run's commits remove, skip, or change an expectation in, each
with the obligation that accounts for it. It ends with the residual risk:
every obligation that is exempted, accepted risk, or unresolved.>

### Structural coverage

<The plan's `Coverage` line and `Gaps` table, checked against the decisions in
the changed lines. Whether a percentage threshold applied, and which policy set
it.>

### Defect detection

<For each case marked `Fails before`, whether its recorded failure shows the
behavior. Then any mutation or exploration evidence the plan cites, or "No
mutation or exploration evidence was recorded.">

### Findings

BLOCKER  tests/test_x.py:L40 — C2 asserts only the exit code, not the message O2 expects → assert the message
BLOCKER  test-plan.md — O7 is withdrawn into O12, which the plan doesn't have → restore O7 or name an obligation that covers it
WARNING  test-plan.md — O6's late case can't meet the policy's separate failing commit → ask the maintainer · Decides: maintainer

Verdict: Request changes (2 unresolved obligations)
````

## Statuses

Each obligation gets exactly one of four statuses:

1. `verified`: a named test shows the expected outcome at the head, and a case
   marked `Fails before` has a failure claim that holds.
2. `exempted`: an accepted testing policy grants the exemption, and the change
   meets its conditions.
3. `accepted risk`: the plan names a person, not an agent, and where they
   accepted the risk, and the reviewer reads the acceptance there and quotes
   it (rule 20).
4. `unresolved`: anything else.

`withdrawn` is a marker, not a fifth status. It goes in the Status cell of an
obligation the plan withdrew, with the reason in Evidence, so the row count
still matches the plan.

## How a plan disposition maps to a status

The plan's disposition says what the planning agent intended. The status says
what the reviewer found at the head.

| Plan disposition | Status when the evidence holds | Status otherwise |
| --- | --- | --- |
| `planned`, `reused` | `verified`, as above | `unresolved` |
| `exemption claimed` | `exempted` | `unresolved` |
| `accepted risk (<person>, <where>)` | `accepted risk`, when the row names a person and a place, and the place holds the acceptance where the reviewer can read it | `unresolved` |
| `escalated` | once rule 21 reads its `answered:` line, or rule 22 closes it: for a deferral, `accepted risk`, quoting the answer where rule 21 read it, as `read: "<words>"`; for an answer that gives the outcome, the status of the obligation whose `Source` cites that line | `unresolved`, with Evidence naming the `Escalations` entry |
| `withdrawn (<reason>)` | the `withdrawn` marker, when the reason holds, such as an obligation merged into one still in the plan | `unresolved`, with a finding saying why the withdrawal doesn't hold |

## Rules

1. The `Reviewed` line names the run's head from `run.json`, at the path on the
   `run:` line. A report naming another commit doesn't count.
2. The verdict is the last non-blank line, or `### Verdict` with the verdict on
   the next line.
3. The table has one row per obligation in the plan, in the plan's order.
4. The report has the four dimension sections, under these exact headings,
   whether or not each one found anything.
5. Every failing-commit claim in the Evidence column carries `not replayed`,
   unless #961's check recorded a result for it, which the Evidence cell names
   instead.
6. When the `Verification` line reads `none recorded`, the findings include
   one `WARNING` saying no verification is recorded at the head.
   `none declared` adds no finding. If the fact reads `met` but the commit
   the fact names isn't the run's head, or it names no commit, such as
   "passed on this tree", the line reads `none recorded at <head>`, since
   nothing shows the pass was for the run's head.
7. `exempted` and `accepted risk` mean nobody tests the obligation, by a
   policy rule or by a person's decision. If a test exists and the reviewer
   finds that it doesn't meet the obligation, the row is `unresolved`, never
   `exempted` or `accepted risk`.
8. A finding that leaves an obligation unresolved is a `BLOCKER`. Its location
   is the test file when a test exists, and `test-plan.md` otherwise.
9. The verdict is `Request changes` while any row reads `unresolved`, or any
   `BLOCKER` or `WARNING` stands, a `WARNING` alone included. Otherwise it's
   `Approve`.
10. A missing `test-plan.md` gives a table with no rows, one `BLOCKER` against
    `test-plan.md`, and `Request changes`.
11. A plan whose `Implementation` section reads pending gives every row
    `unresolved`, a withdrawn obligation's row included, with one `BLOCKER`
    naming the section. This rule wins over the `withdrawn` marker under
    Statuses, since with no evidence recorded the reviewer can't tell what
    the change delivered in the withdrawn obligation's place.
12. A plan input whose identity no longer matches its file is a `WARNING`
    against `test-plan.md`, naming the input.
13. The `Structural coverage` section applies no percentage threshold unless an
    accepted policy sets one, and says which it did.
14. A Status cell holds exactly one of `verified`, `exempted`,
    `accepted risk`, `unresolved`, or `withdrawn`, and nothing else. A finding
    only a person can decide ends its line with ` · Decides: <who>`, such as
    `BLOCKER  test-plan.md — O4 claims an exemption the policy doesn't grant
    → ask the maintainer · Decides: maintainer`. Both forms stay fixed, so a
    check can read them.
15. An obligation named in the `About` field of an open `BLOCKER` or `MAJOR`
    finding in `testing-review.md` reads `unresolved`, and its Evidence cell
    names that finding's ID. Every other open pre-code finding is listed under
    `Requirements and risk coverage`, not under `Findings`, and changes no
    status. An open pre-code finding with a `Decides` field, whatever its
    priority, is also an open finding here, at `WARNING` or above, ending
    ` · Decides: <who>`, with the person it names.
16. A missing `testing-review.md`, or an `Assessment` that is pending or carries
    only `Reviewed: plan.md <id>`, is one `WARNING` against `test-plan.md`
    saying no pre-code testing review is recorded. An `Assessment` whose
    `Reviewed: test-plan.md (planned part)` identity differs from the planned
    part at the head is one `WARNING` naming both identities.
17. A surviving mutant in #880's evidence is a finding unless a later test
    kills it, the reviewer confirms the equivalence from the code, or a person
    accepted it as a risk. The `Defect detection` section says which, and an
    equivalence claim the implementing agent wrote isn't enough.
18. A supplemental case for behavior the change adds, recorded as unable to
    fail before the change, is a note in `Defect detection` for the
    maintainer, not a finding, until #1046 decides whether it counts as a late
    case.
19. A row in the plan's `Implementation` that names who decides is an open
    finding, at `WARNING` or above, ending ` · Decides: <who>`, with the
    person the row names. That
    covers a `Case evidence` row reading `not written: <why>. Decides: <who>`,
    a case or walkthrough that wasn't run, a late case's `escalated: <why>.
    Decides: maintainer`, and an `escalated:` `Gaps` row. A case that wasn't
    written or run leaves its obligation `unresolved`. A late case keeps the
    status its evidence gives it. An `escalated:` `Gaps` row is never read as a
    justified exclusion.
20. An `accepted risk` row's Evidence names the person and the place, and
    quotes what the reviewer read there as `read: "<words>"`. The quote has
    to be the words of the person the row names, or the maintainer, such as a
    comment posted under their account. If the reviewer can't read the
    acceptance at the place the plan names, or someone else wrote it, the row
    is `unresolved`, with a `BLOCKER` ending ` · Decides: <person>`, located
    at `test-plan.md`. The plan's disposition is text an agent writes, so the
    quote is the only evidence that a person accepted the risk.
21. A question with an `answered:` line under the plan's
    `Open clarifications`, written by the named person or the maintainer, is
    answered, as `plan-contract.md` says. The plan is text an agent writes,
    so as in rule 20 the reviewer reads the answer where the line says it was
    given and quotes it. An answer the reviewer can't read there, or that
    someone else wrote, leaves the question open. Otherwise rules 15 and 19,
    and the rubric's items that carry a `Decides` question as open, don't
    make it an open finding, and `Requirements and risk coverage` quotes the
    answer. A finding the reviewer raised itself, with no plan row behind
    it, is answered through the `Open clarifications` item the coordinator
    added for it, which names the finding by its dimension and what it
    says. The obligation's status still comes from its disposition and evidence, so
    an answer that changes what the plan expects reaches the report once the
    plan's disposition changes. Rule 22 is the exception, for a private answer.
22. An obligation whose outcome is `the maintainer has the outcome` has a
    private answer. The `answered:` line it cites, naming who answered, where,
    and that the maintainer has the outcome, closes its question without being
    read or quoted. Never quote a private answer or describe what its test
    checks, and name only IDs and commits. Read its status from the commits, and add one `WARNING` asking the
    maintainer to confirm that the test shows their answer, ending
    ` · Decides: maintainer`, unless an `answered:` line says they confirmed
    it. The confirmation isn't private, so rule 21 applies to it.
