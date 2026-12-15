---
name: architecture-design
description: 'Run one driver-to-structure architecture design iteration and hand a proposed boundary decision to architecture-decisions. Use during design-levels level 2 when a feature may draw or move a component boundary, ownership rule, public contract, data boundary, or deployment relationship, or when it must preserve a quality under stated conditions. Not for diff review, implementation verification, local pattern selection, or work whose boundaries are already settled.'
---

# Architecture design

## Overview

Turn **what must remain true** into a proposed structural decision. Elicit and
rank the drivers for one iteration, compare credible approaches, draw the
responsibilities and crossings, and analyze the result before a boundary is
accepted.

This skill runs inside `design-levels` level 2, before
`architecture-decisions`:

```
design-levels              architecture-design          architecture-decisions
selects level 2       ───► driver → structure loop ───► writes one proposed record
owns the level gates       proposes; never accepts      owns the durable decision
```

`.agents/skills/design-levels` routes here from its level-2 gate, and a human
may open the skill directly. The current-state architecture view is an input
this skill locates rather than requires — *Inputs* item 3 says what to do in a
repository that has none.

It does not write `design.md`, run verification, review a diff, define gate
verdicts, or accept a record. An observation is not policy: a dependency graph
can find a cycle, but only an accepted decision can say which property that
cycle violates.

## When to use

Use this skill when level 2 is active and the change may:

- draw, move, remove, or expose a component or deployment boundary;
- assign or move authority for state, a derived value, or persisted data;
- establish or change a public API, protocol, event, or compatibility promise;
- introduce coupling whose failure, release, scaling, or ownership consequences
  cross components;
- depend on a quality such as availability, latency, security, modifiability,
  deployability, or integrability under specific conditions.

**Not for**: a change that moves no boundary, whatever its kind or size. Most
bug fixes, copy edits, dependency bumps, renames, and refactors are like that.
Such a change skips this method and goes on to level 3 of the skill that sent
it here, either `design-levels` or `.agents/skills/design-passes`. A change
that came from neither starts at `.agents/skills/design-passes`. A bug fix that
does move a boundary belongs here. Nor for work whose boundaries are already
settled in an accepted record or an existing spec.

**Nor for a capability that earns domain modeling** — a core or supporting
subdomain whose complexity is in its business rules, or one term doing two
jobs anywhere. Being core is not enough on its own. That goes to
`.agents/skills/model-the-domain` first, which names the parts this method's
drivers need and hands a crossing that carries a quality back here
(`level-2-routes-by-what-is-contested`). Ownership where the rules are simple
stays here.

File size, unfamiliar code, a named pattern, or an unfavorable metric is not by
itself an architecture question. Neither is smallness: the test is whether a
boundary moves, and a two-line change can move one.

If the change is local and preserves every existing boundary and contract,
declare **no record** with `wfctl arch none --reason "<why>"` and return to
`design-levels`. A declared absence is the result; do not manufacture a boundary
to complete the method. The command writes the answer to the spec folder, where
the design gate reads it, and the reviewer reads the same reason in the PR body.
Saying it in the transcript leaves the gate exactly where it was. In a repo
whose domain page lists contexts, add `--context <name>` and run it once for
each context that needs no record. The bare form is refused there.

## Authority

- Project instructions and accepted architecture records outrank this method.
- Read the in-force set through `wfctl arch context`, which prints the accepted
  records and only those. A record found any other way is not in force.
- The agent may derive observations, compare options, and draft a proposal. A
  human decides whether a proposed record becomes accepted.
- Unknown driver priority or conflicting accepted constraints requires a human
  answer. Do not assign equal weights or quietly choose one.
- Gate verdicts, and what inconclusive evidence means, are owned outside this
  skill and are not settled yet. This skill mints no verdict vocabulary of its
  own and grants no waiver.
- Escalation to a human is always available.

## Inputs

Before choosing structure, gather only what this iteration needs:

1. The behavior already agreed at level 1.
2. Project instructions and the accepted records from `wfctl arch context`.
3. The current-state architecture view, if the repository has one. Locate it;
   do not assume a path. The views every repository needs are listed at the end
   of `wfctl arch context`: a system context view, a container view, and one
   component view for each context on the domain page. Open the ones that
   exist before drawing a boundary. A view that's missing or marked stale is
   drawn or updated from the templates in this skill's `views/` folder:
   `system-context.md`, `container.md`, and `component.md`.
4. Relevant code, contracts, deployment facts, and constraints checked against
   the repository rather than recalled.
5. Open questions and assumptions that could change the boundary.

For greenfield work, declare that there is no current structure. In an existing
system with no trustworthy current-state view, establish only the affected
boundary from checked repository evidence. If the decision depends on structure
outside that verified scope, name the missing input and stop. Do not infer a
whole architecture from directory names.

## Run one iteration

One iteration answers one architectural question. Do not design the whole
system because one boundary is open.

### 1. State the iteration goal

Write one sentence naming:

- the element or boundary being designed;
- the drivers this pass must address;
- the decision this pass must make.

If the sentence contains several independent decisions, split them and run one
at a time.

### 2. Elicit and rank the drivers

A driver must be specific enough to be disproved. Capture the smallest fields
that make the pressure concrete:

```
driver
  stimulus       what happens or changes
  condition      the operating state in which it happens
  affected part  the element or boundary under pressure
  response       what the system must do
  criterion      how someone could tell whether it did
  source         checked evidence or named stakeholder assumption
```

Constraints may instead state a choice the design is not free to make and its
source. Do not turn every desirable quality into a driver.

Rank the drivers **for this iteration** and explain the ordering. Keep only the
few that can change the decision. "Must be scalable," "must be maintainable,"
and an unranked list of `-ilities` are not usable inputs.

When no honest numeric threshold exists, use an observable review criterion.
Do not invent a number merely to make the driver look measurable.

### 3. Compare credible approaches

Compare two or three approaches that could actually satisfy the behavior —
never one, and never more than three. One must be the current or direct
**no-new-structure baseline**. If literally doing nothing cannot satisfy the
required behavior, say so; an impossible option is not a credible alternative.

The floor and the ceiling answer opposite failures. One option is the decision
already made, written up as a comparison. A fourth is usually one of the first
three restated, and the effort of generating it comes out of the analysis that
makes any of them trustworthy.

Before comparing, ask once whether a known solution already fits: a pattern, a
platform feature, a dependency the project already carries, or a shape used
elsewhere in this codebase. One that fits is the cheaper answer, and a structure
invented beside an existing one is the more expensive kind of wrong. Record the
answer either way, including a pattern considered and rejected. That is a fit
check at the moment of choice, and it is not the catalog refused below.

Go through every material driver and every business invariant the change
touches, not only the top-ranked driver. Each need below adds an approach to
compare with the direct design:

1. **A rule must be decided or tested without the technology that supplies its
   facts.** Compare functional separation: the rule takes plain facts,
   including "unknown" and "stale", and returns a result. The caller does the
   I/O.
2. **An external dependency must be replaceable, or tests can't run it or make
   it fail on demand.** Compare Ports and Adapters: the application owns the
   contract in its own terms, and one adapter per technology translates.
   Source dependencies point toward the rule, as in Clean Architecture,
   without requiring its layers.
3. **Capabilities must ship independently of the core.** Compare configuration
   and built-in dispatch first, as one approach, then an extension contract (a
   microkernel). Say who versions the contract, what happens when an extension
   fails, and which decisions an extension can't make. A contract isn't a
   sandbox.

When more than one need applies, each alternative to the direct design covers
all of them, so the comparison stays at three or fewer.

Keep the direct design when it already meets the need, or when no driver or
invariant states one. Wanting easier tests justifies the first approach, not a
port. Separating a rule inside one component moves no boundary, so on its own it
needs no level-2 record. Don't move a transaction or an authorization check just
to make a rule easier to test. `.agents/skills/clean-code` covers how to arrange
the code once the boundary is settled.

For each approach, state:

- responsibilities and their owners;
- structures or interfaces added, removed, or changed;
- which ranked drivers it addresses and which it compromises;
- the property gained;
- at least two material liabilities or costs;
- checked evidence, assumptions, and the cheapest way to resolve uncertainty;
- what makes the choice hard or easy to reverse.

When the approaches trade places as one variable grows, name that variable and
draw the cost of each approach over it, with the point where they cross. The
crossing is the finding; a comparison that states which option wins without
saying at what size has answered for one point on the curve. Percival and
Gregory draw their domain model's trade-off this way (*Architecture Patterns
with Python*, Figure 2-6).

Use patterns, tactics, frameworks, or platform features only when they explain a
real structural choice. A pattern name is vocabulary, not an argument. Do not
consult or create a catalog merely to fill this step.

If no known concept fits, there are two honest outcomes:

- choose the direct design because more structure earns no property the drivers
  require; or
- escalate because the problem is significant and the available approaches do
  not satisfy the ranked drivers.

Never invent an abstraction as a third outcome.

When the approach under comparison is a **boundary between modules that ship
together**, this claim is one of the positions on the table, and it is
examined rather than inherited:

> An interface is *published* only when it is used outside the codebase that
> defines it — when you cannot reach the calling code. Inside one codebase a
> name can be renamed mechanically, so the boundary does not need to be stable;
> it needs to be legible. Making a boundary checkable is not an abstraction:
> Yagni exempts "effort to make the software easier to modify" from its own
> rule.

**It gates nothing.** The step produces a recorded argument, not a verdict, and
either outcome closes it. What fails the step is passing the claim through
unexamined — adopting it and refusing it both count.

Argue it either way. It is refuted by a consumer outside the package, by an
expression that costs current readers comprehension, or by a driver that ranks
understanding above refactoring cost — and where none of those holds, adopting it
with the argument written down is the same outcome as refusing it with one. The
conservative form then wins on the record rather than by default, which is what
this step exists to make available.

Sources: Fowler, [Published Interface](https://martinfowler.com/bliki/PublishedInterface.html)
and [Yagni](https://martinfowler.com/bliki/Yagni.html). A repository may also keep
its own index of what would refute the claim locally; wfctl's is
`docs/references/README.md`, which is not shipped with this skill.

### 4. Draw responsibilities and crossings

For each credible approach, show:

- which side owns each responsibility or piece of truth;
- why the other side cannot compute or own it;
- what crosses the boundary, in which direction, and under whose contract;
- failure, release, data, and deployment coupling when they affect a driver.

When a driver names a future change the boundary has to absorb, draw each
approach's dependency graph and count the arrows that change would have to
touch. When something crosses the boundary later than it was caused (an event,
a poll, a retry), draw the sequence as well, including the row where a step
fails halfway. The boundary sketch shows who owns what; neither of these two
questions is answered by it.

Follow `design-levels` rendering rules: a compact ASCII boundary sketch, not
Mermaid and not a table chosen by default. Label current and proposed views.
Arrows mean only actual crossings; state their meaning if it is not obvious.

Do not place schemas, classes, functions, or implementation machinery into the
sketch unless one is itself the public boundary being decided.

### 5. Analyze against the drivers

Walk the ranked drivers through the proposed structure:

- Does the response criterion still hold in the stated condition?
- Which claim was checked against code, a contract, measurement, or accepted
  record?
- Which claim remains an assumption?
- What could falsify the recommendation?
- Did a lower-level finding invalidate behavior or an existing boundary?

Performance, scale, latency, availability, and cost claims require measurement
or remain explicitly marked assumptions. A metric is diagnostic evidence; it
does not choose the architecture.

When the decision protects an architectural characteristic, name the fitness
function that guards it, meaning the check that fails when a later change
breaks it, or say why none can exist and the rule stays prose
(`a-rule-is-expressed-as-a-check`). A contract that another tool reads names
who writes the test for it, the provider or the consumer. The term is Ford,
Parsons, Kua, and Sadalage's, *Building Evolutionary Architectures*, ch. 2.

From this list, name only the checks for what the chosen approach uses. They add
to the fitness function above and never replace it:

1. **Functional separation**: the rule on its own, and its integration with the
   surrounding application.
2. **Ports and Adapters**: the contract the application owns, and the adapter
   against the real dependency.
3. **Microkernel**: extension compatibility, failure behavior, and the
   decisions the core keeps.

Don't ask for an adapter test where no adapter exists. One check doesn't stand
in for another, and a check nobody has run stays an assumption.
`.agents/skills/test-planning` chooses the cases, levels, and techniques.

If a finding invalidates an earlier level, return to that level and revise. Do
not work around the contradiction inside this iteration.

### 6. Close and hand off

Document the alternatives, up to three, each with the reason it was not chosen.
"It was worse" is not the only reason and often is not the true one: an approach
can be equally sound and still lose to the ranked drivers, and "equally good —
this one fits the condition in driver 1" is a better record than a manufactured
criticism. An alternative dismissed for a weakness it does not have reads as
diligence and misleads the next reader into rejecting it again.

Recommend one approach only when the evidence supports it. Present:

```
iteration goal
ranked drivers
current/direct baseline
credible alternatives and trade-offs
proposed boundary sketch
checked evidence | assumptions | open questions
recommended decision and why
```

Then do exactly one of the following:

- If no boundary was drawn or moved, run `wfctl arch none --reason "<why>"` and
  return to `design-levels`. The reason is the whole artifact — it is what a
  reviewer disagrees with — so a placeholder is refused. In a repo whose domain
  page lists contexts, add `--context <name>` for each context that needs no
  record, since the bare form is refused there.
- If evidence is missing, name what must be checked and stop. Ask the human
  rather than proceeding on the weaker evidence.
- If a boundary is proposed, invoke `.agents/skills/architecture-decisions` and
  hand it one proposed ownership decision. That skill resolves `wfctl
  arch-root`, writes the record, and owns its status lifecycle.

Drivers remain feature-local design input until promotion. Where this
iteration's output lands is answered once, by `.agents/skills/design-levels`'
"Where the levels land" — read it there. Carry the ranked drivers in context and
give a record only the ones its own decision rests on. Do not create a separate
drivers artifact or restate the full decision in two places.

**The level-2 record is the only record this iteration produces.** Comparing
credible alternatives is what this method does on every run, so it cannot also
be the signal that a second record is owed — "Where the levels land" states that
rule for level 3, and reading it as a rule about *this* iteration sends a
boundary decision into `<arch-root>/design/`. Two things then go wrong at once:
`.agents/skills/software-design-decisions` refuses it by name — *"Not here: a
choice that draws or moves a boundary"* — and `wfctl arch context` never
projects that directory, so a binding ownership decision would read as durable
and bind nothing. A level-3 record is earned by a structural choice that draws
no boundary, and that choice is made at level 3, not here.

## Common rationalizations

| Rationalization | Reality |
|---|---|
| "All of these qualities are high priority." | Then none is prioritized. Ask which failure costs more in this iteration. |
| "The pattern solves the architecture." | A name does not show which driver it satisfies or which coupling it introduces. |
| "We can document the current architecture while proposing the new one." | That makes an unverified inference the baseline. Establish current state first. |
| "The metric is bad, so the boundary must move." | A metric is evidence. Only drivers and accepted constraints make the choice. |
| "The direct solution has no architecture." | Preserving the current boundary can be the correct architectural decision. |
| "We can write the record after implementation." | Then it describes what happened instead of constraining what happens next. |
| "The answer is obvious, so I can accept it." | Obviousness does not transfer authority from the human to the proposing agent. |

## Verification

Before handing off from this skill:

- [ ] The question is architecture-significant, or its absence was declared.
- [ ] The current-state view and accepted records were read; or the affected
      boundary alone was established from checked evidence, with the structure
      outside it named as missing; or missing evidence stopped the iteration.
- [ ] The iteration has one goal and one decision.
- [ ] The few drivers that can change the decision are specific and ranked.
- [ ] Two or three credible approaches were compared, including the direct
      no-new-structure baseline.
- [ ] Whether a known solution already fits was asked and answered, and the
      answer was recorded even when it was no.
- [ ] Every approach names the property gained and at least two material
      liabilities.
- [ ] Each documented alternative carries the true reason it was not chosen,
      including where that reason is fit rather than fault.
- [ ] Responsibilities, ownership, and actual boundary crossings are visible.
- [ ] Evidence, assumptions, and open questions are separated.
- [ ] No pattern, abstraction, threshold, or artifact was invented to complete
      the method.
- [ ] The skill produced no verification verdict and accepted no decision.
- [ ] A proposed boundary was handed to
      `.agents/skills/architecture-decisions`, or **no record** was explicitly
      declared.
