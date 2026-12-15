---
status: accepted
diagram: component
governs: design-method
---

# Level 2 routes by the capability: one that earns domain modeling to `model-the-domain`, everything else to `architecture-design`

## Context

Before #464, level 2 had exactly one method. `design-levels` said "Use
`.agents/skills/architecture-design` for one iteration", and nothing else at
that level ran a design loop.

#464 added a second one. `model-the-domain` is a Domain-Driven Design method —
knowledge crunching over concrete scenarios, a Ubiquitous Language, Bounded
Contexts and a Context Map, then invariants and the Aggregates that protect
them. It ends where `architecture-design` ends: a proposed record under
`wfctl arch-root`, written with `architecture-decisions`.

Both skills are description-triggered, and their descriptions overlap.
`architecture-design` fires on "ownership rule" and "data boundary"; this one
fires on "Bounded Contexts" and "Aggregates", and on finding out "who owns"
a business concept. A prompt asking who owns a piece of state matches both. An agent
holding both descriptions, with nothing stating which one a question belongs to, runs two
design loops over one question or picks one arbitrarily.
`level-3-owns-structural-heuristics` was written to prevent that failure one
level down, and it is the same failure here.

Where the skill sits in the pipeline is settled separately, by
`a-repo-concern-earns-a-step-hook-or-method`. It is a method. It says how a
level-2 pass is performed, and knowledge crunching and driver ranking end at the
same kind of artifact, so nothing downstream can tell which route produced a
record. That record warns that the other test — does it leave a file — "admits
any discipline willing to write a file", and this skill ships a modeling
template, so the artifact test is the one not to reach for. This record decides
only what that placement leaves open: how an agent at level 2 chooses between
two methods.

## Direct baseline

Ship no second method. Fold the DDD vocabulary into `architecture-design` as a
reference, so level 2 keeps one method with a second entry point, and route
nothing.

The baseline does not fail because the vocabulary is unwelcome there. It fails
because `architecture-design` cannot run on the input this method exists for.
Its step 2 needs drivers specific enough to disprove, and each one names an
*affected part*. When one term is doing two jobs — an empty *filter window*
and an empty *workspace* rendered as one state, `design-levels`' own level-2
example — there is no agreed part to name yet. The driver loop has nothing to
rank until the concept has been split. A reference that said "first, settle
what the words mean" would be a step that runs before the method's own step 1,
filed inside the method — a second method with no entry of its own.

## Decision

`design-levels` routes a level-2 question by the capability it touches, not
by how large the change is:

- **A capability that earns domain modeling** goes to `model-the-domain`. It
  earns it when its complexity is in the business rules rather than the
  technology and it is a core or supporting subdomain — the test both books
  give, and the skill's own first section, which starts by finding the core
  product. One term doing two jobs earns it in any capability: a broken
  language is not a property of how complex the rules are.
- **Anything else at level 2** goes to `architecture-design`: a quality under
  stated conditions — availability, latency, deployability, a compatibility
  promise — and ownership in a capability whose rules are simple.

The capability is classified once and the answer is written down, in the
model document's domain vision statement, so the question after it is routed
by reading rather than by asking again. An earlier draft of this record routed
per question by "is a meaning contested?". That test is right as a signal and
too narrow as the whole: it sent an unmodeled Core Domain with agreed words to
the driver loop, which is the investment Evans and Vernon both say belongs in
the core.

The two methods chain rather than compete. `model-the-domain` runs first when
both apply, because it finds the contexts and names the parts. It hands a
crossing that carries a quality driver to `architecture-design`, and hands a
boundary with no quality in contention straight to `architecture-decisions`.
Each question goes through exactly one loop, and the record at the end is
written once.

## Owns truth

`design-levels` owns *"which level-2 method does this question go to?"*.
Neither method can compute it. Each skill's description is written against its
own triggers, so an agent holding both sees two matches and neither description
has a tie-break for the other. The router has to sit above both, and
`design-levels` already owns the gate where the choice is made.

`model-the-domain` owns *"does this capability earn domain modeling?"* — the
core-product questions are its first section — and *"what does this term mean,
and in which context?"*.
`architecture-design` cannot compute it: each of its drivers names an affected
part, and a term doing two jobs is not one part yet.

## Boundary

![A capability that earns domain modeling goes to model-the-domain, and anything else goes to architecture-design](drawings/level-2-routes-by-what-is-contested-component.svg)

Two refusals. `architecture-design` never hands a question back into a second
loop over the same meaning — once the contexts are named, the ranking is its
own. And the size of the change never picks the method: `design-levels` tests
whether a boundary moves, not how big the change is, and routing a "full" DDD
engagement by scale would reinstate the test that sentence refuses.

## Considered

- **The direct baseline — one method, DDD as a reference inside it.** It is
  cheaper and keeps level 2 at one loop. It loses on the input rather than on
  cost: the driver loop cannot rank a part nobody has agreed a name for.
- **Route by engagement depth** — the candidate skill's own table, where
  Strategic and Full go to DDD and everything else goes to the driver loop.
  This is the most natural reading of the skill as written. It loses because
  depth is the size of the change, and `design-levels` already refuses size as
  the test at level 2.
- **One new skill that replaces both.** It would end the overlap by
  construction, at the cost of rewriting a method that is already routed,
  mirrored and cross-reference-tested. Nothing here has shown the two cannot be
  ordered, and that is the only finding that would earn it — see Consequences.
- **A lifecycle sub-step under `brainstorm`.** `a-repo-concern-earns-a-step-hook-or-method`
  refuses it: it stays a method, since it says how level 2 is performed and no
  pipeline step needs its output. A step that finds a domain page can use its
  terms and context names, but a repository with no page runs the same steps, and
  none of them waits for one. If `specify` starts to need the model the way it
  needs the UI design contract, the concern moves to the lifecycle-step arm.
- **A stage after `/speckit.implement`**, which was #464's first plan.
  `speckit.plan` Phase 1 names the fields in `data-model.md` and `contracts/`,
  and the Ubiquitous Language is what names them. A model built after the code
  exists describes whatever got built. `design-levels` lists a record put off
  until the design settles as a red flag for the same reason. Implementation evidence is still welcome. The skill's step 8 feeds it
  back, and it lands in *The descent is not one-directional*. The difference is
  between reopening level 2 and following it.

## Consequences

This record is falsified if the two methods cannot be ordered in practice —
if a real question keeps needing the driver loop *before* the language is
settled, or both loops keep producing the same record. Then the answer is one
method with two entry points, and this record is superseded rather than
patched.

`model-the-domain` spans two levels, and they land in different places. An
invariant whose owner crosses a context boundary is a level-2 decision and gets
a record. The internal shape of an Aggregate inside one context is level 3. It
goes to `software-design-decisions` when credible alternatives were weighed, and
to nothing when they were not.

The modeling document is a description, not a decision. It lands under
`<arch-root>/domain/`, one file per capability, and that subtree is in
`non_record_subtrees`, the list of folders wfctl never reads as records. If it
weren't on that list, a modeling round that wrote a document and decided nothing
would satisfy the design gate. The document can't go in `FEATURE_DIR`, since
`specs/` is gitignored and `spec_root` can resolve outside the tree, so a
reviewer reading the PR never opens it.

The skill ships as wfctl's own, not as a derived one, and
`vendor-upstream-skills` says so in the same change. The draft it came from was
agent-generated, with no upstream project, licence or copyright holder. Its
references cite Evans' *Domain-Driven Design* and Vernon's *Domain-Driven Design
Distilled* (both Pearson) as the books the synthesis is of. That is a citation,
not a derivation, and no sample program from either book is reproduced.

What the candidate skill carried that wfctl already owns is given up rather
than kept beside it. Its eight pass/fail promotion gates go: `design-levels`
owns every gate, and #100 is where a gate's shape is decided. Its
`not applicable - <reason>` prose, where it stood for a boundary, goes to
`wfctl arch none`; an entry of the model document that does not apply still says
`none — <reason>`, because that is a description and not a gate. Its
per-engagement visual mandate goes to `the-drawing-is-required-at-acceptance`
and `design-levels`' rendering rules. Its paired human and agent views, and its
stable IDs such as `SCN-` and `INV-`, are #86's
dual-representation principle, and are not minted a second time here. The
template numbers its entries within one page instead.

The vision statement the Decision names is the product's own page,
`domain/vision.md`, when one exists. A capability's document links to it rather
than repeating it.

#1096 finishes the comparison #464 started. The skill's
`references/source-map.md` lists, chapter by chapter, what the skill carries from
each book and what it leaves out. This record lists what the draft carried that
wfctl already owned. Three parts of Evans' distillation are still open:
Highlighted Core, Cohesive Mechanisms, and Segregated Core. They're a later work
package in #1096.

The routing has no check behind it, and `a-rule-is-expressed-as-a-check`
explains why that is not a gap. A violation is a question sent to the wrong
method — a judgment about what is contested — and nothing in an artifact the
work produces tells the two apart. What can be checked is that the route
exists: a section-scoped test pins both skill names in `design-levels`' level-2
gate, so an edit that drops either pointer fails.

## Log

- 2026-09-23  proposed    — #464: a second level-2 method needs a stated
  routing condition, or an agent holding both descriptions runs two design loops
  over one question
- 2026-09-24  amended     — #464 review: ownership of an agreed fact routes to
  `architecture-design`, which already claimed it; a question with no contested
  meaning and no quality had no route
- 2026-09-24  amended     — routes by whether the capability earns domain
  modeling (Evans ch. 4 and 15, Vernon ch. 2–3), not by whether a meaning is
  contested, which stays one signal among several
- 2026-12-15  amended     — #1096: the routing is unchanged. Added `governs`,
  replaced the mermaid drawing with an SVG, removed the claim that `views/`
  counts as a level-2 answer, which is no longer true, corrected what reads the
  model, listed the stable IDs among what was given up, and named where the
  finished #464 comparison is kept
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/level-2-routes-by-what-is-contested-component.svg sha256:1b9204309f60
- 2026-12-15  amended     — #1096 review: the lifecycle sub-step option says no
  pipeline step needs the model, instead of listing what reads it. The decision
  is unchanged
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/level-2-routes-by-what-is-contested-component.svg sha256:1b9204309f60
