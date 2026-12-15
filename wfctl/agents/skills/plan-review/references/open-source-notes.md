# Where this method came from

This skill is a clean-room synthesis of patterns observed in several open-source
spec-driven development (SDD) projects, and of the governance model of the
workflow it was first written for. It vendors none of their implementation code.

## GitHub Spec Kit: kept and extended

Repository: `github/spec-kit`

Spec Kit already splits its later stages usefully:

- planning produces the technical strategy
- a checklist can test the quality of the requirements
- tasks break the planning artifacts down into implementation work
- analyze runs a read-only consistency and coverage review after tasks exist

Adopted: review responsibilities stay separated by lifecycle stage, rather than
one large reviewer replacing the existing analysis.

This skill fills the earlier gap in that split. It reviews the specification,
the plan, and the durable design context before tasks exist.

Licence observed during design: MIT.

## Foundry: the strongest current plan-review reference

Repositories:

- `foundry-works/foundry-mcp`
- `foundry-works/claude-foundry`

Foundry is the active successor the archived `tylerburleigh/claude-sdd-toolkit`
names. It has current plan-review prompts and workflows, support for review by
several models, structured review artifacts, iterative review, and an explicit
human approval stage in its workflow.

Adopted:

- structured, categorized review output
- independent reviewer perspectives, when they are available
- review early, before anything downstream is formalized or implemented
- review artifacts stored apart from the plan
- feedback and approval treated as distinct concepts

Adapted rather than copied:

- Foundry's plan representation and lifecycle are not the artifacts this skill
  reviews.
- A workflow should not take on a Model Context Protocol (MCP) server or another
  runtime dependency only to obtain the review method.
- This skill does not self-edit the plan or self-iterate until the findings
  disappear, because review is kept apart from mutation, and evidence apart from
  certification.
- This skill does not use model-generated time estimates as governance
  evidence.

`foundry-mcp` licence observed during design: MIT.

## claude-sdd-toolkit: a historical source, not a vendoring target

Repository: `tylerburleigh/claude-sdd-toolkit`

The repository holds the original `sdd-plan-review` skill and a Python
implementation with parallel reviewers run through AI command-line tools,
synthesis, Markdown and JSON reporting, and full, quick, security, and
feasibility review modes.

It is no longer maintained, and its README sends users to Foundry. It is
provenance, not a dependency.

Adopted:

- a reviewer that only advises
- categorized findings
- specialized review modes, as an option
- a synthesis that keeps which reviewer said what

Not vendored:

- the upstream is inactive
- its toolchain assumptions are tied to that toolkit
- it couples a runtime dependency to a workflow a skill can express

## sdd-superpowers: verification discipline

Repository: `hllj/sdd-superpowers`

Its `sdd-review` skill separates a check of the specification's completeness
before planning from a check of the implementation's alignment with the
specification afterwards, and it asks for verification evidence before anyone
claims completion.

Adopted: a checked box or a reviewer's assertion is not proof, and a finding
cites evidence someone else can observe.

Not vendored, because its review stages do not match the seam between planning
and task breakdown that this skill reviews.

Licence observed during design: MIT.

## specfact-cli: an evidence and governance reference

Repository: `nold-ai/specfact-cli`

Useful pattern: durable planning and validation evidence, the identity of each
source, and independent proof boundaries.

Adopted: a review is bound to the exact inputs it examined, and evidence is kept
distinct from authority.

Not vendored, because the workflow around this skill already owns its
control-plane semantics and needed only the review method.

Licence observed during design: Apache-2.0.

## Deliberate departures from the research this method was built from

### The review sits before tasks

The strategy is reviewed after the plan exists and before it is broken into
tasks. The cross-artifact consistency and coverage analysis stays after tasks,
where it already runs.

### Agreement between reviewers is not a blocking threshold

"Two reviewers said it" does not make a claim true, and one reviewer can find
an objective contradiction. The report keeps who said what, and the evidence
decides a finding's impact.

### EARS syntax is not required

The Easy Approach to Requirements Syntax (EARS) is useful for diagnosing
ambiguity in a trigger, a state, or a response. Requiring every existing
requirement to be rewritten into EARS would turn a review skill into a
requirements migration.

### The reviewer does not certify progression

The reviewer says what it found. It does not edit the plan, clear its own
BLOCKER findings, or declare the work approved. An agent may produce evidence,
and it does not certify that evidence itself.

## Convergence (#1039)

These notes record how the method treats the techniques the #1040 evaluation
tied to its findings 7, 8, and 10. Those findings are about open findings that
reach tasks with no disposition, plans that add more than they need, and what
the user sees when the review reaches its cap. Each row number is the
evaluation's.

### Row 16: a person sets each finding's disposition

Adapt. The invoking command gives every open BLOCKER and MAJOR a disposition:
fixed, deferred to a filed issue, rejected with the check that settled it, or
put to the user. When auto-approve is off, the user approves each MAJOR's
disposition before the agent acts. A decision reserved for the maintainer
becomes a BLOCKER until the plan records the answer. We didn't add a
disposition field to the report, since the durable finding record (#1159)
owns that.

### Row 17: a declined finding isn't raised again unless its evidence changed

Adopt. A deferred MAJOR counts at any plan identity, so later runs don't file
it again. A rejected one counts only at the plan identity it names, so an edit
to the plan sends it back for a new check.

### Row 19: at the cap, rule on every open finding and record each ruling

Adapt. Every hand-back that leaves a BLOCKER or MAJOR open lists each one with
its disposition, so the third review's hand-back is the table the user reads at
the cap. The method adds no step of its own for the cap.

### Row 21: the reviewer lists what it set aside, and why

Adapt. The reviewer still sets nothing aside and edits nothing. The planning
agent records each MAJOR it defers or rejects, with the issue or the check, so
a finding set aside has a home someone can find.

### Row 22: challenge the plan's scope first

Adapt. Lens 8 is required on every review and starts from the simplest
approach that meets the requirements. It doesn't run as a separate first pass,
which would cost another run.

### Row 23: admit an addition only when the work goes wrong without it, or adding it later is expensive

Adopt. Each addition beyond the simplest approach cites a requirement, a
future need the repository has written down, or a cost that grows if it waits.
An addition that cites none of them is a MAJOR `Scope Expansion`.

### Row 25: read the plan's complexity table

Adopt. Lens 8 reads the plan's own table of justified complexity first, and a
row whose rejected alternative is empty or restates the need counts as an
addition with no justification.

### Row 27: a decision worth recording is hard to reverse, surprising, and a real trade-off

Adapt. These signs help the planning agent tell a finding that needs a
decision from one that needs a fix. Any one of them can be enough, and none is
required. Who makes the decision follows the maintainer rule in row 16 and
#874.
