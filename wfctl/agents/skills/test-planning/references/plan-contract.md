# The test plan's shape

Every test plan is one file, `test-plan.md`, in the folder `wfctl
feature-paths` prints as `FEATURE_DIR`. This page gives its header, its eleven
sections in order, and what each pipeline step does with it. It's guidance an
agent follows and a reviewer reads. wfctl reads four of its tables: `Inputs`,
`Obligations` for `Source`, `Disposition`, and `Cases`, `Cases` for the
walkthroughs, and `Case evidence`. Keep those
column names and give every row the header's number of cells, since wfctl
leaves a shorter row out.

Two checks read them, and `wfctl pre-open` runs both.
`acceptance-coverage`, which `wfctl scope check` also prints, numbers the
criteria `AC1`, `AC2`, and so on, in the order `agreed-scope.md` lists them, and
reports each one that no obligation covers. An obligation covers a criterion
when its disposition is `planned` or `reused` and it lists a case, or is
`exemption claimed` or `accepted risk`. A criterion an `escalated` obligation
names is reported as waiting on the maintainer, even when another covers it.
`stale-walkthrough` reports each `Case evidence` row whose `ran at <commit>` is
older than a change to code outside `tests/`, `docs/`, and `changes/`. It also
reports each walkthrough case that no row says `ran at`, until it runs or the
obligations it shows are `accepted risk (<person>, <where>)` or `withdrawn
(<reason>)`. Neither check accepts either one written another way, or marked as
pending. A row that names
`Decides: <who>` goes to that person, and any other is the agent's to fix.

## Header

```markdown
# Test plan: <feature or change title>

Route: spec | no-spec
Depth: exemption claim | light | full
```

The route is `no-spec` when `wfctl spec none` recorded that the change needs
no spec, and `spec` otherwise. The depth follows from the route and the
repository's testing policy:

1. `exemption claim` only when an accepted testing policy grants an exemption
   and the change meets its conditions, or the plan cites, under `Policy`, an
   accepted record holding the maintainer's exception for this change. A
   policy can rule out parts of the code, and a change there claims the
   exemption only through such a record.
2. Otherwise `full` on the spec route and `light` on the no-spec route.

A plan may go deeper than its route calls for, and never shallower.

## Sections

The eleven sections appear in this order, each as a `##` heading. The planning
agent writes the first ten, except `Assessment`, and the implementing agent
fills in the last. A light plan or
an exemption claim writes "None." under a section with nothing in it, and keeps
the heading.

### Inputs

```markdown
| Input | Identity |
| --- | --- |
| spec.md | 3f1c9e… |
| agreed-scope.md | 691d84… |
| docs/architecture/testing-policy.md | a07e51… |
```

One row for each file or issue the plan was derived from. A file is written
relative to the spec folder when it's there, such as `spec.md` or
`contracts/cli.md`, and relative to the repository root otherwise, such as
`README.md` or `docs/architecture/testing-policy.md`. Every file row is looked
up in the spec folder first and then under the repository root, as
`/plan-review` does for its own inputs.

The issue's row is `agreed-scope.md`, the copy of its title and body that
`wfctl scope save` writes. It changes only when the maintainer amends the
scope, so fixing a typo in the issue doesn't make a reviewed plan out of date.
A plan written before that file existed lists the live issue instead, as
`issue #<n>`. That row still counts and is checked the way item 2 below says.
Don't replace it or add a second row for the same issue, since either edit
would send a reviewed plan back to review. The one exception is a row whose id
differs from `agreed-scope.md`'s. The scope changed after the plan was written,
so the refinement replaces the row with an `agreed-scope.md` row.

A file the change will edit gets no row, since the plan states what that file
must do and isn't derived from it. Implement recomputes the rows once the code
is written, so a row for an edited file always mismatches and sends a finished
change back to `/test-planning`. `plan-review.md` and `testing-review.md` get
no row either, since each review replaces them. The findings they hold reach
the plan only when a step that runs this skill names them by ID, and the skill
fixes only those.

Each identity is a git blob id:

1. For a file, `cat <path> | git hash-object --stdin`, run from the repository
   root, with the spec folder's path written out for a file there. The pipe
   prints a hash even when `cat` finds no file, so read `cat`'s error, not the
   hash, to tell whether the file is there before trying the repository root.
2. For an issue, `wfctl issue content <n> | git hash-object --stdin`. The
   `content` verb prints the issue's title and body and nothing else. The pipe
   prints a hash even when the lookup fails, so read
   `wfctl issue content`'s output, not the hash. An error, or a line saying
   the tracker doesn't support `content`, is a failed lookup. A failed lookup
   stops the step. Report it, and record no identity for that row,
   since a refinement can't read an issue the lookup couldn't reach. Don't
   hash `wfctl issue view` instead, because it prints links, labels, and the
   comment count, which change while the issue's text stays the same.

For a file, the first command prints the same id as `/plan-review` records
for its own inputs, since it hashes them the same way.

Every step that refines or reads the plan recomputes each row first. A row
whose id differs means that input changed after the plan was written, and the
step sends the agent to `/test-planning` to refine it. The issue's id changes
only when someone edits its title or body. A new comment, a label, a project
board move, or a linked issue leaves the id the same. A decision made in a
comment reaches the plan once it's written into the issue body or the spec,
or recorded as an `answered:` line under `Open clarifications` with who made
it and where.

A planning file in the spec folder with no row counts as changed. The planning
files are `design.md`, `spec.md`, `plan.md`, `research.md`, `data-model.md`,
`quickstart.md`, and each file under `contracts/`, wherever they exist. For
example, a `contracts/` file added after the plan was written has no row, so
the step sends the agent to `/test-planning`, which adds one. The issue and the
records are checked only through the rows the plan already has, since which
records apply is a judgment, and a sub-feature branch reads its parent's plan,
which names the parent's issue.

### Policy

The accepted testing policy records that apply, by path, or the line "No
accepted testing policy applies; the existing rules apply and no exemption is
assumed."

An exemption claim names the rule it relies on here and lists the existing
checks that still run, such as the test suite and the linters. An exemption
outside the policy's conditions cites here, by path, the accepted record
holding the maintainer's exception, since only that record grants it.

### Obligations

```markdown
| ID | Source | Expected outcome | Level | Disposition | Cases |
| --- | --- | --- | --- | --- | --- |
| O1 | FR-012 | Analyze reports an obligation with no task as HIGH | walkthrough | planned | C3 |
| O2 | FR-008 | A plan for a change the policy rules out has no exemption | unit | planned | C1 |
| O3 | issue #42 | A key containing `$(…)` is quoted | unit | withdrawn (merged into O1) | — |
```

1. **ID**: `O1`, `O2`, and so on. An ID is never reused, and a rerun never
   renumbers one.
2. **Source**: the requirement, record, policy rule, issue, or `answered:`
   line that states the behavior. An `answered:` line counts only when it's
   from the person the `Decides` of the question it closes names, or the
   maintainer, as `Open clarifications` says. A source that cites one names
   its id, the person, and where they said it, such as `E1 answered
   (maintainer, issue #42 comment)`, so the reviewed part keeps who answered
   even if the line below it is edited later. An obligation that delivers a
   criterion in the agreed scope also names its number, such as `AC2`, and a
   `withdrawn` obligation covers none. A criterion an `escalated` obligation
   names waits on the maintainer, whether or not another obligation covers it.
3. **Expected outcome**: what a test observes. A source states it, never the
   agent. An obligation for a private answer says only `the maintainer has the
   outcome`, as "What a security finding puts in the plan files" in the
   `/plan-review` command says.
4. **Level**: `unit`, `integration`, `end-to-end`, or `walkthrough` for a skill
   a person exercises.
5. **Disposition**: `planned`, `reused`, `exemption claimed`, `escalated`,
   `accepted risk (<person>, <where>)`, or `withdrawn (<reason>)`. A withdrawn
   obligation keeps its row with the reason. Only a person gives `accepted
   risk`, and the row names them and where they accepted it, such as an issue
   comment. `accepted risk` names the person the escalation's `Decides` named, or the
   maintainer.
6. **Cases**: the case IDs that show it, or the reason it has none.

### Cases

```markdown
| ID | Test | Shows | Fails before |
| --- | --- | --- | --- |
| C1 | new: plan for a change the policy rules out has no exemption | O2 | |
| C2 | tests/test_session_report.py::test_pointer_key_is_quoted | O1 | yes |
| C3 | walkthrough: drop a task, run analyze | O1, O4 | |
```

A case is one test, new or existing. `Test` is `new: <what it does>` or an
existing test as `path::name`. A case that shows several obligations is one row
naming all of them. Case IDs follow the same rule as obligation IDs, and a new
one comes after the highest id in both `Cases` and `Implementation`'s `Case
evidence`, since a supplemental case has a row only in the second.

`Fails before` is `yes` when the case is expected to fail on the code before
the change, and blank otherwise. That covers a regression and every new case
for behavior the change adds or fixes, and each of them has its test seen
failing before the code, committed first where the testing policy asks for it.
A case for behavior the change keeps, or an existing test reused as it is, is
blank. A supplemental case the gap analysis adds after the code isn't listed
here. It's recorded under `Implementation`, as that section says.

### Failure families

```markdown
| Family | Applies |
| --- | --- |
| P1 text check misses alternate forms | C4 |
| P2 silence reads as success | C5 |
| P8 second host behaves like the first | no: the change runs on one host |
```

One row for each of P1 to P11 in `techniques-and-families.md`, and one for
each family an accepted testing policy adds. `Applies` names the case that
guards against the family, or says `no` with the reason. A light plan
considers P1 to P4 and P7 first, and still gives the rest a row.

### Escalations

```markdown
- E1  The spec doesn't say what decompose does with an obligation no
      sub-feature delivers. Decides: maintainer. Held: decompose stops.
```

Each expected behavior that no input states, with who decides it and what the
plan does until then. No obligation states an outcome for an escalated gap
while it's open, since the agent would be inventing the rule its own tests then
confirm.

An entry stays open until the person its `Decides` names, or the maintainer,
answers it. Filing an issue tracks the question, but it doesn't answer it. A
person can answer by deferring the question to an issue they name, or by
giving the outcome. Record either answer under `## Open clarifications`, as
the section below says, and leave the entry as it is. An answer that gives the
outcome also gets an obligation, whose `Source` cites the `answered:` line, so
the answered outcome has a test.

The test plan is pushed, so an entry about a security finding follows "What a
security finding puts in the plan files" in the `/plan-review` command.

A late case whose replay shows no failure about the behavior, or that the
testing policy can't take, doesn't get an entry here. Its question comes after
the code, so its own row under `Implementation` holds it, as
`implementing-the-plan.md` says.

### Assumptions

What the plan relies on that it didn't check, one bullet each.

### Completion criteria

What has to be true for the plan's obligations to count as met, such as every
`planned` case passing and every escalation answered.

### Assessment

Only the testing reviewer writes this section, on both routes, as
`.agents/skills/testing-review/SKILL.md` says. The planning agent never does,
since it would be judging its own plan.

The section reads `Verdict: adequate`, or `Verdict: gaps` with one bullet per
open `TR` finding, and its last line is `Reviewed: test-plan.md (planned part)
<id> on <timestamp>`.

The planned part is the plan's text above the first line reading
`## Assessment`, `## Open clarifications`, or `## Implementation`. The review's
own write and the later `Implementation` write don't change it, so its identity
says whether the plan changed since the review. A step recomputes it in the
spec folder with:

```bash
cat test-plan.md | sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' -e '/^## Implementation$/,$d' | git hash-object --stdin
```

and compares it with the `Reviewed` line. Where you can't `cd` into the spec
folder, give `cat` the plan's full path instead. The bytes are the same, so
the id is too. A different id means the plan was refined after its review. A
plan reviewed before the testing review shipped reads `Reviewed: plan.md <id>
on <timestamp>`, which names no planned part, so a reader treats it as not yet
assessed by a testing review rather than as stale.

A new plan starts with its route's pending line:

1. On the spec route, "Pending: plan review hasn't assessed this plan yet."
2. On the no-spec route, "Pending: the testing review hasn't assessed this
   plan yet."

### Open clarifications

Questions raised while planning, or by a post-code testing finding with no
plan row behind it, that a person still has to answer, each with
where it was asked and who decides it, as `Decides: <who>`, numbered `Q1`,
`Q2`, and so on, so an answer can name one. An item with no `Decides` is the
maintainer's to decide. #874's capture mechanism writes here once it ships. A
rerun keeps every `E` and `Q` id and every `answered:` line, and gives a new
question the next id, since an `answered:` line closes a question by id.

A person's answer that changes nothing the plan shows, such as deferring the
question to an issue, is recorded here too, one line per question: `- <id>
answered: <person> deferred to #<n> (<where they said it>)`. The id is the
`Escalations` entry, the `Implementation` row, the item in this section, the
plan review finding (`PR`) that an item in `plan.md` names, or the testing
review finding (`TR`) that the answer closes. An exemption outside the
policy closes only once the plan cites the maintainer's accepted record, as the
testing policy requires. A record doesn't close it while the last `accepted`
line in its `Log` is the agent's, which reads `by the agent under auto-approve,
with no person asked`, since no person has accepted it yet. This section sits
below the reviewed part, so recording an answer doesn't read as a refinement.
An answer that changes what the plan must show, such as an expected outcome, is
recorded the same way, as `- <id> answered: <person>: <the answer> (<where they
said it>)`, and the refinement through `/test-planning` cites that line as the
outcome's source. A question with an `answered:` line here counts as answered.
An `answered:` line isn't itself an open item. The person who answers is the
person the `Decides` of that entry, row, item, or finding names, or the
maintainer, and anyone else's words don't answer it, such as a comment from
someone else on a public issue.

An `answered:` line about a security finding follows "What a security finding
puts in the plan files" in the `/plan-review` command, for the same reason as an
`Escalations` entry.

### Implementation

The evidence the implementing agent records as it writes the tests, read by
the post-code testing reviewer (#879) and the maintainer. Only the implementing
agent fills it in, following `implementing-the-plan.md`. The planning agent
writes only its pending line on a new plan and never changes or removes it.
The implementing agent never writes `accepted risk` or calls its own tests
adequate. Until implement starts, it reads
"Pending: implementation hasn't started." A plan written before this section
existed has no heading, and the implementing agent adds it at the end.

It opens with a `Coverage` line, then two `###` subsections, `Case evidence`
and `Gaps`, each holding one table. The example shows the line and both tables
without their headings:

```text
Coverage: branch, `pytest --cov --cov-branch` on the tests below, read against the changed lines

| Case | Test | Evidence |
| --- | --- | --- |
| C1 | tests/test_status.py::test_stale_plan_stops_implement | failed at a1b2c3d: `AssertionError: 'stale' not in '...'`; passes at 9f8e7d6 |
| C2 | tests/test_plan.py::test_inputs_rehash | reused, unchanged; passes at 9f8e7d6 |
| C3 | tests/test_plan.py::test_inputs_rehash_marks_issue | reused, changed for O4: expected `ok` became `stale`; passes at 9f8e7d6 |
| C4 | tests/test_cli.py::test_help_lists_new_flag | can't fail before: shows behavior the change keeps; passes at 9f8e7d6 |
| C5 | tests/test_status.py::test_missing_plan_stops_implement | failed before 4e5f6a7: `AssertionError: 'missing' not in '...'`; passes at 9f8e7d6 |
| C6 | tests/test_status.py::test_stale_tasks_stop_implement | failed before 2b3c4d5: `AssertionError: 'stale' not in '...'`; came after its code when a refinement added it; escalated: the testing policy asks for a failing commit and grants no exemption for a late case. Decides: maintainer; passes at 9f8e7d6 |
| C9 | tests/test_plan.py::test_issue_lookup_timeout_is_reported, for O4 | can't fail before: the gap analysis added it after the code was committed; passes at 9f8e7d6 |

| Gap | Where | Disposition |
| --- | --- | --- |
| G1 | wfctl/_plan.py:88, the branch where the issue lookup times out | supplemental case C9 |
| G2 | wfctl/_plan.py:120, `else` after an exhaustive match | no test: unreachable, the caller validates the route first |
| G3 | wfctl/_plan.py:140, an unknown family name in the policy | escalated: no source says whether an unknown family is a finding or ignored. Decides: maintainer |
```

1. Every case gets a row in `Case evidence`, by its id. A case that wasn't
   written says why in its row: `escalated as <E id>` when `Escalations`
   already holds its question, or `not written: <why>. Decides: <who>`. A
   row also gives the reason its obligation's `Level` changed, when writing
   the case changed it.
2. A case marked `yes` under `Fails before` names the failure line, which is
   an assertion about the behavior, and the commit it failed at. A test
   committed failing is `failed at <commit>`, which a testing policy can
   require. A test that shares a commit with its code is
   `failed before <commit>`. So is a case a refinement adds after its code
   is committed, naming the first commit of that code, with the test taken
   from the branch and a note that the case came after the code. The
   post-code reviewer runs nothing in the shared tree, so it judges each
   form from the failure line and `git show` on the commit, and marks the
   claim not replayed. A replay runs at the commit's parent with the test
   restored from the commit, and it belongs to #880's isolated execution. A case for behavior the change keeps says "can't fail
   before" and why.
3. A late case goes to the maintainer in two situations. Its row's evidence
   says so as `escalated: <why>. Decides: maintainer`, before `passes at`,
   rather than adding an `Escalations` entry, since the question comes after
   the code. In either situation, name the case in the PR body so the
   maintainer sees it before the merge. A case in both gets one escalation
   that says both.
   1. If the replay fails on a missing import, name, file, or fixture instead
      of an assertion, that error isn't evidence. The row records the failure
      `wfctl fault run` shows. Only if that shows none, it records
      `no failure about the behavior before <commit>: <error>` and why neither
      way worked.
   2. If the plan's policy asks for a separate failing commit and grants no
      exemption for a late case, the case can't meet it, even after `wfctl fault
      run` shows the failure.
4. A reused test is `reused, unchanged` or `changed for <obligation>`, with the
   old and new expectation.
5. Every test row names the commit the test last passed at (`passes at`). A
   walkthrough row names the commit it ran at and what it showed (`ran at`),
   and a review row the commit it read (`read at`). A walkthrough or review
   that wasn't run says in its row what blocks it and `Decides: <who>`, and the PR body's
   validation section, `Validation` or `Test Details` on an older template,
   names it.
6. A supplemental case the gap analysis adds tests code that's already
   committed. It has a row here and no row in `Cases`, so its row names the
   obligation it shows at the end of its `Test` cell, such as `, for O4`, and
   says "can't fail before" with that reason.
7. `Gaps` lists every decision in the changed lines with a branch no test
   took, each with one choice: `supplemental case <id>`, `no test: <reason>`,
   `escalated as <E id>` when `Escalations` already holds the question, or
   `escalated: <what no source states>. Decides: <who>` for one the analysis
   found. An `escalated:` row stays open until the person its `Decides` names, or the maintainer, answers it, the same
   as an `Escalations` entry, and the PR body's section for limitations and
   decisions, `Limitations and decisions` or `Additional Context` on an older
   template, names it.
   Filing an issue tracks the question, but it doesn't answer it. With none, the table is replaced by "The analysis
   ran and found no uncovered decision in the changed lines." A later
   analysis, such as one after a fix or in a later wave, keeps every row
   already there and adds its own. It writes the no-gap sentence only when
   the table is still empty, since a row it dropped could hold an open
   question.
8. Nothing written while filling in this section goes above `## Assessment`,
   whether the gap analysis found it, a late case needs the maintainer, or a
   case or walkthrough didn't run. The section is filled in once the code
   exists, and the testing review recorded the part above that heading, so a
   row added there would read as a refinement to every later check. The rule
   holds for everything except two edits made while writing a case: an
   `Escalations` entry for an outcome no source states, and a change to
   an obligation's `Level`. Each is a refinement, as `implementing-the-plan.md`
   says. On the spec route implement sends the plan back to `/plan-review`, and
   on the no-spec route the testing reviewer reassesses it.
9. The `Coverage` line says which coverage was read, branch or line, and the
   command, or "none: no coverage tool; decisions read from the diff".
10. After a rebase or an amend, the agent reruns each affected test at its new
    commit and records the new ids. After a squash merge, the branch's commits
    are fetched through the PR, such as GitHub's `refs/pull/<n>/head`.
11. A sub-feature from decompose writes only the rows for the cases it
    delivers, and stores the spec folder before the next wave starts.
12. The section is complete before `wfctl step complete implement` on the spec
    route, and before step 6 of the design passes on the no-spec route. A later
    fix to production code, such as one after a failed verification or one for
    a review finding, reruns the gap analysis over the lines it changed and
    updates the rows it affects.

## How each step uses the plan

| Step | What it does |
| --- | --- |
| brainstorm | Seeds the plan once `design.md` is written |
| specify, clarify, plan | Recompute the identities and refine the plan |
| `/plan-review` | Recomputes the identities, refines the plan on a mismatch or a planning file with no row, compares the planned part with the last testing review, then runs the testing review, whose reviewer fills in `Assessment`, and reads the plan as an input |
| tasks | Recomputes the identities, refines the plan on a mismatch or a planning file with no row, stops for `/test-planning` and `/plan-review` when an answered outcome has no obligation, then puts the obligation IDs each test task carries in its line, as `[O1, O4]` |
| analyze | Reports, as HIGH, a `planned` obligation with no task, and an input whose identity doesn't match or that has no row |
| decompose | Recomputes the identities, refines the plan on a mismatch or a planning file with no row, then assigns each `planned` obligation to one sub-feature, gives a spanning one to the sub-feature that joins them and names it in both issue bodies, and stops on one no sub-feature delivers |
| implement | Recomputes the identities, stops on a mismatch or a planning file with no row, checks the planned part against `Assessment` and stops naming `/plan-review` when the planned part changed, when `Assessment` is in no named state, and when it reads a pending line or the older `Reviewed: plan.md` line with no plan-review skip recorded, writes each obligation's cases by `implementing-the-plan.md`, and writes `Implementation` |
| design passes, steps 4 and 5 | Runs `/test-planning` and then the testing review before the failing test on the no-spec route, holds while an open BLOCKER's `Reviewed` line matches the planned part, writes the cases by `implementing-the-plan.md`, and finishes `Implementation` before step 6 |

A step that needs the plan and finds no `test-plan.md` stops and runs
`/test-planning`. It doesn't read the missing file as nothing to test.
