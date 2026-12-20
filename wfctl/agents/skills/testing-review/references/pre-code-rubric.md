# Pre-code rubric

The pre-code review reads a test plan against its sources and the testing
policy. Each section below is one thing the review examines, with the question
it answers and the gaps it reports. A gap is a finding with the fields
`SKILL.md` lists.

## Which parts run at each depth

The plan's `Depth` header decides how much of the rubric runs:

| Depth | Parts that run |
| --- | --- |
| `exemption claim` | Check 5 of the cross-references, then Exemption claims |
| `light` | The cross-references; Requirement and risk coverage and Expected outcomes, over the obligations the sources state; the walkthrough rule from Test levels; Failure families, over P1, P2, P3, P4, and P7, which a light plan considers first; Completion criteria |
| `full` | The cross-references, then every part below |

A light plan that leaves out a family outside those five isn't a finding. A
light plan whose change has a risk a full plan would cover, such as a new
gate or a security control, is a finding about its depth.

## Before the parts: the cross-references

Before any part below, check the plan's own references, one row at a time.
Checks 1 - 4 run at `light` and `full` depth, and check 5 runs at every depth:

1. Each obligation's `Cases` cell names only cases that exist in `Cases`.
2. Each case's `Shows` cell names only obligations that exist in
   `Obligations`.
3. Each case a `Failure families` row or a completion criterion names exists.
4. Each obligation a case's `Shows` cell names lists that case in its own
   `Cases` cell.
5. The first line reading exactly `## Assessment`, `## Open clarifications`,
   or `## Implementation` is the plan's own section heading, after the whole
   of `Completion criteria`. A line like that anywhere earlier, including one
   inside a fenced block, ends the planned part there, so every line below it
   falls outside the identity the review records.

Check 5 runs at every depth, `exemption claim` included, since an exemption
plan's checks are part of its identity too.

A `planned` obligation whose case is missing is a BLOCKER, since nothing would
show it. A cut heading that comes too early is a BLOCKER, since a later edit
to any line below it leaves the identity unchanged and passes the planned part
check. Any other
dangling reference is a MAJOR. A one-way reference, where both ends exist and
only one names the other, is a MINOR. Check every row, not a
sample, since a full plan can have thirty obligations and one missing case
reads the same as the rest.

## The parts

### Requirement and risk coverage

Every requirement the sources state, and every risk they name, traces to an
obligation. On the spec route, that means each `FR-` line in `spec.md`, each
acceptance scenario, and each success criterion. On the no-spec route, the
issue's scope and the review that found the bug are the sources. On both routes,
each `answered:` line that gives an outcome is a source too, and so is one that
says the maintainer has the outcome.

A requirement no obligation traces is a BLOCKER when code could ship without
showing it, and a MAJOR when another obligation shows it in passing.

Each acceptance criterion in the agreed scope gets its own answer: would the
obligations naming it, and their cases, show the agreed behavior if every case
passed? wfctl checks only that a covering obligation exists. A criterion whose
cases could pass with the behavior missing is a BLOCKER, and one shown only in
part is a MAJOR that names the part nothing shows.

### Invariants

A rule that has to hold across every run, such as "the reviewer never edits the
plan" or "an ID is never reused", has an obligation whose case tries to break
it. An invariant the sources state and the plan never tests is a MAJOR.

### Expected outcomes and their sources

Each obligation's expected outcome comes from a source the row names. An
`answered:` line under the plan's `Open clarifications` from the person the
`Decides` of the question it closes names, or the maintainer, is a source, as
the test plan contract says, and a line from anyone else isn't. An outcome no
source states is a BLOCKER, and the finding names who decides it. The reviewer
doesn't supply the outcome, since that would be inventing a requirement.

An `answered:` line about a security finding follows "What a security finding
puts in the plan files" in the `/plan-review` command, since the test plan is
pushed. Where that rule is on, an `answered:` line that says who answered,
where, and that the maintainer has the outcome is a source too. Where it's off,
the line gives the outcome like any other. Where it's on, an obligation for that
answer can say only `the maintainer has the outcome`. Don't raise the missing
outcome, or a case that gives only IDs, as a finding.

The plan's `Escalations` section is where such a gap belongs, so an escalation
that names who decides and what the plan does until then is already the right
answer.

### Scenario selection and techniques

The cases cover the boundaries and the error paths of what the obligation
describes, not only the path where everything works. Look for the technique a
case needs and doesn't use: a boundary value, an equivalence class, a state
the code passes through, or a pair of inputs that interact. A case that shows
only the happy path for an obligation about a failure is a MAJOR.

### Test levels

Each case sits at the level its obligation gives: unit, integration, contract,
end to end, or walkthrough. A case one level too low to see the behavior, such
as a unit test for a wiring change two modules have to agree on, is a MAJOR.
A change the testing policy says needs a walkthrough, such as wfctl's own
rule for a change under `wfctl/agents/`, needs one in the plan, and a plan
without one is a BLOCKER.

### Reuse of existing tests

A case marked `reused` names a test that exists and shows the outcome. A
`reused` case naming a test that doesn't exist, or one that tests something
else, is a BLOCKER, since nothing would then show the obligation. A new case
that duplicates an existing test is a MINOR.

### Failure families

The plan gives every family a row, P1 to P11 from the test-planning skill's
`references/techniques-and-families.md`, with the case that guards against it
or `no` and a reason. A row marked `no` whose reason doesn't hold for this
change is a MAJOR. A family that applies with no case at all is a BLOCKER when
the change touches what the family describes, such as a new text check and P1.

### Completion criteria

The criteria name what has to be true before the change is done, in a form a
reader can check: the cases that pass, the checks that run, and each
escalation answered. A criterion nobody can check, such as "the tests are
good", is a MINOR.

### Exemption claims

A plan at `exemption claim` depth claims the testing policy's exemption for a
change with no runtime or agent-facing effect. Check the claim against the
policy's conditions:

1. The files the plan says the change edits are all of a kind the policy's
   exemption names, such as `README.md`, `docs/`, an architecture record, a
   code comment, or a release note.
2. None of them is of a kind the policy says never qualifies, such as a file
   under `wfctl/agents/` in wfctl's own policy.
3. The plan says which checks still run.
4. The files the plan lists cover the change the issue describes. A claim
   that leaves out a file the issue asks the change to edit is outside the
   conditions, the same as one listing a file that never qualifies.

A claim that meets the conditions gets no finding. The code review group and
the maintainer still confirm it at the PR, and the review doesn't replace
them. A claim outside the conditions is a BLOCKER, and the finding ends with
`Decides: maintainer`:

```
- TR-001 (BLOCKER) The plan claims the testing policy's exemption, and the
  change edits wfctl/agents/, which the policy says never qualifies.
  Decides: maintainer.
```

A claim outside the conditions gets no finding once the plan's `Policy`
section cites, by path, an accepted record holding the maintainer's exception
for this change, since the testing policy puts that exception in an accepted
record. A record doesn't close it while the last `accepted` line in its `Log`
is the agent's, which reads `by the agent under auto-approve, with no person
asked`, since no person has accepted it yet.

The reviewer doesn't refuse the claim or grant it. With no testing policy, a
claim has no rule to rest on, and the finding says so.
