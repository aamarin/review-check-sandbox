# Report format

The testing review writes two things: `testing-review.md` in the spec folder,
and the body of the plan's `## Assessment` section. This file gives the shape
of both.

## `testing-review.md`

The report is replaced whole on each run. A re-review reads the earlier report
first and carries each finding forward under its ID.

````markdown
# Testing review: <the test plan's title>

## Reviewed inputs

| Input | Identity | Role |
| --- | --- | --- |
| test-plan.md (planned part) | 21b3195db965b79829e12ee26c95a78cda215843 | test plan |
| spec.md | 3b7e0a9c1d5f2e8a4c6b0d2f9e1a3c5b7d9f0e2a | requirements |
| issue #877 | d57efa7102fcaaa5a3a99e3e3809cafc660d85f1 | issue |
| docs/architecture/testing-policy.md | 2bd8277a1e642a19b5527aa39453c201d38ba3f1 | testing policy |

## Review scope

- Mode: pre-code
- Route: spec
- Depth: full
- Review type: first
- Context: fresh
- Rubric: every part

## Findings

### TR-001 · BLOCKER · open

- About: O3
- Evidence: test-plan.md § Obligations O3 says "the command prints the key
  unchanged"; no source states that outcome, and spec.md FR-004 says only
  that the key is shown.
- Why it matters: a test written from O3 pins a behavior nobody decided, and
  code that quotes the key would fail it.
- Response: move O3 to `Escalations` with who decides.
- Decides: maintainer

### TR-002 · MAJOR · fixed

- About: P2
- Evidence: test-plan.md § Failure families marked P2 `no` with no reason.
- Why it matters: a skipped step read as success is the change's main risk.
- Response: C4 now removes the file and asserts the step doesn't read done.

## Disagreements

None.
````

### Rules

1. `## Reviewed inputs` lists every input with its identity, written as the
   full 40-character id. The planned part row comes first and uses the command
   in `SKILL.md`. A file looked for and
   not found is `absent`. The report has no row for itself.
2. `## Review scope` gives the mode, route, depth, review type (`first`, or
   `re-review of <the earlier planned part id>`, with ` after the refinement`
   when the caller says the run follows one), context (`fresh` or `new session`, as
   `SKILL.md`'s `### Independence` says, since the session that wrote the plan
   never runs the review), and the rubric parts that ran.
3. Each finding's heading is `### TR-NNN · <priority> · <status>`, followed by
   its fields. `Decides` appears only for an outcome no source states, an
   exemption outside the policy, or a BLOCKER on an `accepted risk`, which
   takes the escalation's `Decides`, or the maintainer when the escalation
   names nobody. wfctl records each finding from its heading. It refuses a report
   that names a `TR` ID outside a code block when no heading in the report gives
   that ID, so a finding written as bold text or a list item isn't lost. It also
   refuses a finding outside `## Findings` and a code block that never closes.
   Give every finding an ID, since wfctl can't see one without it. wfctl reads
   nothing inside a code block, so when a block quotes another one, give the
   outer fence more backticks than the inner one.
4. A `fixed` finding stays in the report and says what fixed it in its
   `Response`.
5. With no finding, `## Findings` reads "No finding. Every rubric part the
   scope lists ran."
6. `## Disagreements` records where the reviewer read a source differently
   from the plan without calling it a gap, or "None."
7. The report never says the plan is approved, rejected, or ready, and it
   never says the tests are adequate. It reports gaps, and the gates that read
   it decide.

## The plan's `Assessment`

The reviewer replaces the body under `## Assessment` in `test-plan.md`, and
nothing else in the file. When the heading is missing, add it before
`## Open clarifications`, so it stays ahead of `Implementation`. If
`Open clarifications` is missing too, add it before `## Implementation`, or at
the end when the plan has neither.

With no open finding:

```markdown
## Assessment

Verdict: adequate

Reviewed: test-plan.md (planned part) 21b3195db965b79829e12ee26c95a78cda215843 on 2026-12-06T14:02Z
```

With open findings:

```markdown
## Assessment

Verdict: gaps

- TR-001 (BLOCKER) O3 states an outcome no source gives. Decides: maintainer.
- TR-004 (MINOR) C7 duplicates an existing test.

Reviewed: test-plan.md (planned part) 21b3195db965b79829e12ee26c95a78cda215843 on 2026-12-06T14:02Z
```

1. `Verdict: adequate` means this reviewer found no open gap in the scope it
   lists. It doesn't mean the tests pass.
2. One bullet per open `TR` finding, with its priority and a one-line summary.
   A plan review finding that cites `test-plan.md` stays in `plan-review.md`.
3. The `Reviewed` line is the section's last line. It names the planned part's
   identity, as the full 40-character id, and the time from `date -u +%Y-%m-%dT%H:%MZ`. The report is always
   `testing-review.md` beside the plan, so the section doesn't name it.
4. A reader recomputes the planned part and compares it with the `Reviewed`
   line. A mismatch means the plan changed after its review.
