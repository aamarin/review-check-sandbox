---
name: design-levels
description: 'Runs design as four separate passes — behavior, architecture, design, implementation — each with its own gate, so decisions that are expensive to reverse get made deliberately rather than buried in code. Use when designing a feature, screen, or schema change, before writing a spec or any code. Use when a question asks what changes for the user, what moves, or who owns a piece of truth. Use when a design conversation has jumped from a wireframe straight to an implementation.'
---

# Design levels

## Overview

Design conversations collapse four levels into two: a wireframe, then code. The
two skipped in between are where the expensive-to-reverse decisions live. This
skill runs each level as its own pass with its own gate.

## When to Use

- Designing a feature, screen, schema change, or CLI surface — anything that
  introduces new state or new user-visible behavior.
- A question was asked about behavior or ownership and the answer forming in
  your head is code.
- The reader says "I need just a high-level description of this."

Not for: a change that answers no to all three spec questions in step 1 of
`.agents/skills/design-passes`, whatever its kind. That step lays each question
out with its source and examples, and the answer it records names all three:

1. Behavior: does the change alter what a user sees, or add state that
   persists?
2. Design decision: does it make a decision in one of Nygard's five categories
   (structure, nonfunctional characteristics, dependencies, published
   interfaces, construction techniques) that is expensive to reverse?
3. Ownership: does it move who computes a value, holds a piece of truth, or
   owns an abstraction?

Most bug fixes and copy edits answer no to all three. They skip the four levels
here, not the design passes, and go to `.agents/skills/design-passes`. Nor for
work whose behavior and boundaries are
already settled in an existing spec. A change that `.agents/skills/design-passes`
sent here was already answered "needs a spec", so it runs the four levels here
even when it's a bug fix, and isn't sent back.

## The four levels

Design descends through four levels. Each is a separate pass with its own
approval. Don't skip, don't collapse.

| Level | Question | Form | Reversal cost |
|---|---|---|---|
| **1. Behavior** | What changes for the user? | Before/after wireframes, real output | Cheap |
| **2. Architecture** | What moves, and who owns truth? | Boundary sketch, data flow | Expensive after spec |
| **3. Design** | How is it structured? | Which module the logic lives in, which pattern fits, named alternatives + why. A file layout or schema alone doesn't answer it. | Moderate |
| **4. Implementation** | What's the code? | Real code to scan, not narrate | Cheap, mechanical |

Levels 2 - 4 are the three levels of software development in Klaus Iglberger's
*C++ Software Design* (Guideline 1): Software Architecture, Software Design, and
Implementation Details. Level 1 is added in front of them because the behavior
a user sees is what generates the level-3 requirements. The reversal-cost
column is Iglberger's criterion for architecture, quoting Ralph Johnson: the
decisions *"that you wish you could get right early in a project."*

Levels 2 and 3 are where the decisions with lasting consequence live, and they
are the ones most often skipped — level 1 feels like enough and level 4 feels
like progress.

A question asked at level 2 is answered at level 2, not with code.

## The gate at each level

An unnamed gate is an intention, and intentions are what momentum skips. Each
level has one question that has to be answered out loud before descending.

**Who hears the answer is set per feature; that a gate is answered is not.**
Read the mode before the first gate, and read it here rather than assuming the
caller passed it on — this skill is description-triggered and fires outside
`/speckit.brainstorm` as often as inside it:

```bash
wfctl status --json      # read `auto_approve`
```

| | The gate | Descending |
|---|---|---|
| `false` — the default, and what any inconclusive read means | answered out loud, to the reader | after they approve |
| `true` | answered into the record, in the same words | immediately |

The key absent, the command failing, no wfctl on PATH: all of them are `false`.
The mode is the thing that removes a human from the loop, so a read that cannot
establish it has to leave one in.

**Where the answer lands does not change with the mode; only whether anyone is
waiting.** Attended, a level-1 walkthrough survives in a transcript someone read.
Unattended there is no such transcript, so an answer left unwritten is simply
gone — and level 1 is the level that generates the level-3 requirements. Each
gate's answer goes where *Where the levels land* below already sends it:

| Level | The answer is written to |
|---|---|
| 1 behavior | the behavior sections of `design.md` |
| 2 architecture | one record per ownership decision under `wfctl arch-root` — or the declared absence of one |
| 3 design | `design.md`, plus a record under `<arch-root>/design/` when credible alternatives were weighed, or a `brainstorm.software-design` claim when the branch writes none |
| 4 implementation | nothing written by the gate. In every language the mechanism is chosen with `.agents/skills/pattern-selection`, and in Python a package's layout with `.agents/skills/python-package-layout`. Only a departure from one of their rules is written down |

The rendered forms below are not optional under `auto_approve` — they are how
the answer is written down, and a gate answered in loose prose because nobody was
reading is a gate that was skipped. The one thing the mode removes is the wait.
A pass nobody watched is the pass whose record gets read hardest.

### 1. Behavior — the walkthrough

Enumerate the reachable states. Read each string **in that state**, and ask
whether it is true.

The question is not *does each state exist* but *does each state tell the
truth*. States that render fine and lie are the ones that get shipped:

- A failed first load that says it is showing cached results.
- Empty-state copy telling the user to relax a filter they never applied.

**Test for whether level 1 is finished:** if a level-1 decision has no level-3
consequence you can state, you probably haven't finished level 1. Level 1 is not
the easy pass on the way down — it is what generates the level-3 requirements.

Worked example: deciding that summary cards describe the *date window* rather
than the filtered rows sounds like pure behavior. It isn't — filtering to
`PENDING` means the completed rows never come back, so the client cannot compute
those cards, and the response has to carry a window aggregate computed before
the filters apply. That is a level-3 requirement generated at level 1.

### 2. Architecture — who owns this truth, and can they actually compute it?

A decision belongs at this level when it is **architecturally significant**,
which means it affects the structure, nonfunctional characteristics,
dependencies, interfaces, or construction techniques of the system (Michael
Nygard, as quoted in Richards and Ford, *Fundamentals of Software
Architecture*, ch. 19, p. 284). A decision that touches none of the five stays
inside one component, and it is level 3. The five agree with the reversal cost
in the table above, since they are the usual reasons a decision is expensive to
reverse.

The tell is usually a **state**, not a data flow. You find the ownership
question by walking an empty screen, not by staring at the data model.

Worked example: an empty *filter window* and an empty *workspace* render
identically and need opposite advice — one says relax a filter, the other says
there is nothing to filter yet. The client cannot tell them apart, because the
list opens on a 30-day default, so a brand-new workspace lands in the narrowed
branch and gets told to widen a range with nothing on either side of it. The fix
is an explicit `hasAny` flag on the response: authority for "is this workspace
empty?" moves to the server.

Answer for every piece of state or derived value the feature introduces: which
side computes it, and why the other side cannot. "The client can just work it
out" is the wrong answer roughly every time it is also the fast one.

Before choosing a method, read the decisions in force with `wfctl arch context`,
and the domain model under `domain/` in the folder `wfctl arch-root` prints. A
change to what a modeled term means goes to `.agents/skills/model-the-domain`
first. Without this step, a change can redraw a boundary the model already
settled, and nobody notices.

**The question is answered by running a method, not by reaching for an
answer — and the capability it touches picks the method**, never how large the
change is (`level-2-routes-by-what-is-contested`):

```
does the capability earn domain modeling,  ───► .agents/skills/model-the-domain
or is one term doing two jobs?
 └ no — a quality under stated conditions, ───► .agents/skills/architecture-design
   or ownership where the rules are simple
```

Whether a capability earns it is `model-the-domain`'s own first section: find
the core product, then read the signals — complexity in the business rules,
rules that interact and grow, vocabulary the code lacks. It is asked once per
capability and written down, not once per question. When a modeled capability
also contests a quality, `model-the-domain` runs first.

The worked example above is the first kind. "Empty" is doing two jobs, and the
`hasAny` flag is what the split looks like once someone owns it. The driver loop
cannot rank a part nobody has agreed a name for, so `model-the-domain` names
the parts first. It then hands a crossing that carries a quality driver to
`architecture-design`, and any other boundary straight to
`architecture-decisions`. One question goes through one loop.

`architecture-design` runs one iteration. It makes the drivers explicit — what
must remain true, under which conditions — ranks them, and compares credible
approaches against a no-new-structure baseline.

Both methods end in one of three ways: a proposed boundary handed to
`.agents/skills/architecture-decisions`, a declared absence, or a named gap in
the evidence and a stop. `model-the-domain` has a fourth: a crossing handed on
to `architecture-design`, which then ends in one of the three. The paragraph
below governs what the record has to be — it is not a second invocation, and
the stop is not a state to route around.

Skip the method when an accepted record or an existing spec already settles the
boundary, naming the one that does, or when the change moves no boundary at all.
The test is whether a boundary moves, not how large the change is. A skipped
method sends the change on to level 3 here, which is what its **Not for** line
says too. If the settled change alters a modeled term or a context name, update
the domain page as `.agents/skills/model-the-domain/references/evidence.md` says
in *Keeping an accepted page current*.

**Decide which contexts the branch changes before writing any record.** When
the domain page under `wfctl arch-root` has a `Contexts` or `Outside parties`
line, read it and pick the contexts this change touches, plus any outside party
whose boundary it moves. Use the short names exactly as the page spells them.
The list goes into `design.md` (see `speckit-brainstorm`), and each record you
write names the same contexts in its `governs` field. A repo with neither line
has no list to choose from, so skip this paragraph there.

**The answer is written as a record, not as a section.** Use
`.agents/skills/architecture-decisions` and write one file per ownership
decision, under the root `wfctl arch-root` names. Now, while the answer is being
given — not once the design settles, by which time the record describes whatever
got built.

**A change to a security control writes its threat model here, before any
code.** When the change adds, removes, loosens, or tightens a check that keeps
an action with a person or keeps an untrusted input out, its record carries a
`## Threat model` section. The section says who the control defends against,
which forms it must keep catching, and what it accepts, following
`.agents/skills/architecture-decisions/references/threat-model.md`. The method
is `architecture-design`, with safety against the stated adversary as the
driver. The user accepts the threat model with the record, and the security
reviewers judge the change against it. Without one, a review brief sets the bar
instead, and on #792 that bar was stricter than anything the guard had
promised. The skip rule above doesn't apply here: a change to a security
control writes or updates its threat model even when no boundary moves.

The record's section covers one control, and it builds on a whole-system threat
model, `THREAT_MODEL.md` at the repository root. If that file isn't committed,
run `/threat-baseline` first, since the section can't say what the rest of the
system exposes without it. The `threat-baseline` pass in `wfctl status` holds
brainstorm until the file is committed. Don't load `threat-model` while you
write one control's section. That skill builds the whole-system map and runs
for several minutes, and `/threat-baseline` is the one that calls it.

If the level introduced no boundary, declare that and descend. A declared absence
is an answer; silence is not — and the declaration is a command, not a sentence
in the transcript:

```bash
wfctl arch none --reason "<what changed, or why nothing did>"
```

It writes `exceptions/boundary.md` in the branch's spec folder, and the design
gate reads that file the same way it reads a record touched on the branch. A
model document alone doesn't count, since `domain/`, where `model-the-domain`
writes its model, is one of the subtrees that decide nothing. Declared only out
loud, the gate stays unsatisfied, `wfctl status` holds the design step at
`in_progress`, and the reason it prints doesn't look connected to the answer you
just gave.

The spec folder isn't part of the PR, so the reviewer reads the reason in the PR
body instead, where `opening-a-change` copies it. A placeholder reason is
refused, which is the point, since a reviewer can't disagree with `<why>`.

When the domain page lists contexts, `wfctl arch none` without `--context` is
refused, since a branch-wide "no" doesn't answer any listed context. Run it once
for each context in `design.md`'s `Contexts` line that needs no record:

```bash
wfctl arch none --context <name> --reason "<why this context needs no new boundary>"
```

Each run writes `exceptions/<name>/boundary.md`. A record whose `governs` field
names the context answers it instead, so a branch needs one or the other for
every context it lists.

### 3. Design — which of these claims did I verify, and which am I still betting on?

Split the design's factual claims into checked and assumed, then go check the
assumed ones against the code. This is where the gate pays most: claims that
read as settled fact are routinely wrong.

- "The index covers this query" — it did not.
- "Pagination already exists somewhere" — it did not.

Both would otherwise have surfaced during implementation, after the contracts
were written against them.

**What informs the structural choice this gate then checks is
`.agents/skills/clean-code`** — what a module owns, where a decision belongs,
what sits at the edge of what you control, whether failure is part of the API,
what a test proves. It writes nothing and runs no design loop, which is what
lets it sit here beside `architecture-design` rather than competing with it.

**When the structure was chosen against a credible alternative, the choice is
written as a record too, not only as a section.** Use
`.agents/skills/software-design-decisions`, which carries the template the record
is shaped by and the rule for when the choice was really a level-2 one. The
checked/assumed split stays in `design.md`; the record carries only the claims
its own decision rests on, because `design.md` is gitignored and a reviewer
reading the PR never opens it. A structural choice with no credible alternative
earns no record, and saying so is the answer. State that with a claim, not a
sentence in the transcript:

```bash
wfctl step none brainstorm.software-design --reason "<why no structural choice>"
```

Brainstorm holds on its `software-design` pass until the branch either changes
`<arch-root>/design/` or carries this claim. A placeholder reason is refused.

When the domain page lists contexts, `wfctl step none brainstorm.software-design`
without `--context` is refused, and a record at level 2 doesn't answer this
pass. Run the claim once for each context in `design.md`'s `Contexts` line that
needs no level-3 record:

```bash
wfctl step none brainstorm.software-design --context <name> --reason "<why this context makes no structural choice>"
```

A record under `design/` whose `governs` field names the context answers it
instead, so a branch needs one or the other for every context it lists.

### 4. Implementation — the mechanism, how it reads, then the verification skills

**In every language**, use `.agents/skills/pattern-selection` while writing the
code. It names the cheaper shape for each choice, such as a callable before a
Strategy hierarchy or a session transaction before a Unit of Work, so the
mechanism is picked against a stated pressure rather than by habit. Its first
table sends the file you're editing to the reference for its language, which
says what that language changes about the constraints. A language with no
reference reads the constraints as written.

It is not a gate and mints no verdict. This gate asks nothing and writes nothing;
what gets written is a *departure* from one of those constraints, and the skill
routes that to the commit message or to `<arch-root>/implementation/` depending
on whether a later reader would go looking for it.

**When the Python code creates a package or changes what one exports**, use
`.agents/skills/python-package-layout` beside it. It covers how the package
presents itself to callers: underscore modules, `__all__`, lazy re-exports in
`__init__.py`, and when to split a module. Level 2 has already decided that the
package exists and who may import it, so that skill takes the boundary as given,
like `pattern-selection` does.

**In every language, Python included**, use `.agents/skills/clean-code` for the
part of this level that the mechanism skill doesn't cover — naming, a function's
responsibility and effects, what a comment has to earn. It writes nothing and
mints no verdict either.

Then `wfctl verify` and `code-review`, unchanged, in every language. Both run
after the code exists, which is why the mechanism choice needed something of its
own in front of them.

## Rendering the gate's answer

The *Form* column above names an artifact per level. That is what the gate's
answer is written as — not a paragraph, and not a table by default. A table is
one form among several, and reaching for it first is the most common way a
rendered answer still arrives unreadable.

Pick by the shape of the thing:

```
what shape is the thing?
 ├ two versions of one output ───► side-by-side code block
 ├ one input, several outcomes ──► ASCII fan-out
 ├ a line with sides ────────────► boundary sketch
 ├ what changes when X changes ──► dependency graph, before and after
 ├ an answer that flips on size ─► two cost lines, crossing marked
 ├ who waits on whom, in order ──► sequence, one column per actor
 ├ N conditions × M outcomes ────► table
 └ one thing ────────────────────► render the string
```

A decision that names a future change it has to absorb draws the dependency
graph twice, once before and once after, and counts the arrows that the change
would have to touch in each. A decision whose answer depends on how large one
thing grows draws the cost of each option over that thing and marks where they
cross. A decision that puts a wait between a cause and its effect draws the
sequence, with a row for the step that fails. In the sequence, a solid arrow is
a call the sender waits on and a dotted arrow is a value read later, the same
edge rule the `architecture-decisions` record template uses. All three drawings
are Percival and Gregory's, from *Architecture Patterns with Python* (Figures
3-1 and 3-2, 2-6, and 9-4):

```
agent             wfctl               renderer
  │  run step ──────►│                     │
  │                  │ writes artifact     │
  │                  │◄ ─ ─ status --json ─│  every N seconds
  │                  │─ ─ payload ─ ─ ─ ─ ►│
  ✗ step fails       │ artifact half-written; the next poll reads it
```

ASCII while the gate is being answered, since a terminal can't show an image.
The format follows the surface, not the diagram. When a level-2 sketch lands in
a record, which is read on GitHub, it's redrawn as an SVG in the arch root's
`drawings/` folder. A mermaid block in the record still passes every check.
When you draw an SVG, read [`references/drawing-style.md`](references/drawing-style.md)
first. `architecture-decisions` carries the record's `Boundary` section.

**Level 1 — the literal string each state renders**, stacked one per state, each
judged true or false in that state. A table only when the states are a real
cross product of independent conditions.

```
implement    ▶  12/12 done  ← current
                unverified — run `wfctl verify`

implement    ▶  12/12 done  ← current
                stale — verified at a1b2c3d, tree dirty
```

**Level 2 — a boundary sketch**: one column per side, phases down the page,
arrows only where something actually crosses. Read a phase label, read left,
follow the arrow, drop down.

```
agent                          │  wfctl
───────────────────────────────┼──────────────────────────
config time                    │
  writes .agents/verify.json ──┼─►  reads argv
                               │
implement                      │
  edits code, ticks boxes      │
  runs `wfctl verify`       ───┼─►  runs argv
                               │    records exit + sha + dirty
                               │
status                         │
  (nothing)                    │    reads record + live git
                               │    decides ● or ▶
                               │
  "it passed"  ────────────────┼──✗ never accepted from the left
```

The line down the middle is the decision, and the bottom row is the one the
feature exists for. A table would file both under a column header.

Two parallel lists sharing vertical space is not a sketch. Rows that read as
pairs but are not aligned on purpose are worse than prose, because the reader
infers a relationship the diagram never claimed.

A sketch of one part opens by showing where that part sits in the whole, one
line or one box, before it draws the part's inside. A glyph whose meaning the
reader could doubt gets a key under the drawing, one line per glyph. Richards
and Ford call the first rule representational consistency, and give the second
because a misread diagram is worse than none (*Fundamentals of Software
Architecture*, pp. 315 and 321).

**Level 3 — two columns, `checked` and `assumed`.** The asymmetry is the
finding; a reader sees it before reading a word.

## The decisions ledger

Design spans turns and the reader loses what is already settled. Carry a ledger
and restate it when it changes — number, level, decision, one line each.

| # | Level | Decision |
|---|---|---|
| 1 | behavior | not run green → implement ▶, gated |
| 2 | behavior | record binds sha + dirty; any drift → stale |
| 3 | architecture | wfctl runs the check — tamper-evident, not unforgeable |

Three columns of short values is what a table is for.

## The descent is not one-directional

A finding at a lower level can invalidate a boundary drawn higher up. When that
happens, go back up and revise — do not work around it in the spec.

Worked example: pagination was scoped **out** at level 1 as a separate
cross-cutting concern. At level 3 it turned out the window aggregate already
computes pagination's expensive half — the total count without fetching
everything — so pagination came back **in**, and search had to move server-side
with it or silently degrade to "find on this page."

## Where the levels land

Levels 1 and 3 land in `specs/<branch>/design.md` before speckit runs. Level 2
does not: it lands in a record. Level 3 lands in both when it decided something —
the claims in `design.md`, the decision in a record.

- Level 1 → the behavior sections of `design.md`, gated by `speckit.clarify`.
- Level 2 → one record per ownership decision under `wfctl arch-root`, written
  with `.agents/skills/architecture-decisions`. A design document is read while
  its feature is being built and closed when it ships; the ownership decision is
  still binding two features later, and has to be somewhere that is still read.
- Level 3 → `design.md`, then expanded by `speckit.plan` Phase 1 into
  `data-model.md` and `contracts/`. A structural choice that weighed credible
  alternatives also leaves one record under `<arch-root>/design/`, written with
  `.agents/skills/software-design-decisions`, for level 2's reason and not a new
  one: `specs/` is gitignored and `spec_root` resolves
  outside the tree, so a reviewer reading the PR never sees `design.md`. The
  two-column split stays there; the record carries only the claims its own
  decision rests on, and `design.md` points at it rather than holding a second
  copy that drifts. A choice with no credible alternative earns no record, and
neither does one that drew a boundary — that was level 2's record, and filing a
second copy under `design/` puts a binding decision where `wfctl arch context`
cannot see it. In both cases the branch writes nothing under `design/`, so it
claims the pass instead, with `wfctl step none brainstorm.software-design
--reason "<why>"`, and the reason says which case it is. In a repo whose domain
page lists contexts, the claim takes `--context <name>` and runs once for each
listed context.
- Level 4 → belongs to the plan and to `speckit.tasks`, not to the design. In
  every language the mechanism itself is chosen with
  `.agents/skills/pattern-selection`, and in Python a package's layout with
  `.agents/skills/python-package-layout`. Both land nothing by default; a
  deliberate departure from one of their rules leaves a note under
  `<arch-root>/implementation/`, for level 3's reason and not a new one —
  `tasks.md` lives in the same gitignored `specs/` that a reviewer reading the PR
  never opens. `.agents/skills/clean-code` runs at this level in every language
  too, and lands nothing at all.

`plan-template.md`'s Constitution Check re-checks that ownership is stated. It
**verifies** the answer; it does not derive it. Arriving at `speckit.plan`
without one means going back to level 2, not filling the gate in from memory.

## Common Rationalizations

| Rationalization | Reality |
|---|---|
| "Showing the code *is* the answer — it's concrete." | It buries the decision under detail and makes editing feel expensive. A level-2 question answered in code has its decision made silently, inside the code. |
| "Level 1 is obvious, we already know what the user sees." | Then state its level-3 consequence. If you can't, level 1 isn't finished — that's the test. |
| "Ownership will be clear once I see the schema." | Backwards. The schema encodes the ownership decision; writing it first makes the decision by accident. |
| "The client can just compute that." | The answer that is fast is the wrong one roughly every time here. Name what the client would need and check it actually has it. |
| "That's an edge case, not a state." | Empty, first-load, and permission-denied are reachable states. Every one of them renders a string that is either true or a lie. |
| "Going back up now would waste the design we already have." | Revising a boundary costs a paragraph. Working around it costs a contract, and it is permanent. |
| "The user is in a hurry." | Urgency is a reason to not build the wrong thing twice. |

## Red Flags

Each of these means a level got collapsed. Stop and go back to the level the
question was asked at.

- A file path, line number, or function name appears before the decision it
  implements has been stated.
- The reader asks "what does that look like?" or "I need just a high level
  description" — the level they wanted led, and it didn't.
- A design section describes *how* something is stored before saying *who*
  computes it.
- A claim about existing code ("the index covers this", "pagination is already
  there") appears in the design and was never opened and checked.
- A level-2 answer was given and no record was written — or writing one was
  deferred until the design settles.
- A record's `Owns truth` names the owning side and stops, without why the other
  side cannot compute it.
- A gate's answer is a paragraph, or a table whose rows are not a cross product
  — the decision is in there somewhere, and the reader has to extract it.

```
✗  Q: "Where should the manifest record which commit skills came from?"
   A: a _bundled_hash() implementation, with line numbers and test blast radius
      — the question was about where authority lives; the answer was code
```

This skill governs **which level you answer at**, not how the answer is worded.

## Verification

Before `design.md` is written:

- [ ] Every reachable state was named, and its copy read *in that state* and
      judged true or false.
- [ ] Each level-1 decision has a stated level-3 consequence.
- [ ] Every piece of state or derived value the feature introduces names the
      side that computes it **and** why the other side cannot.
- [ ] Every claim about existing code is marked verified or assumed, and the
      verified ones were checked against the code, not from memory.
- [ ] Any boundary a lower level invalidated was revised upward, not worked
      around.
- [ ] Every level-2 boundary was reached by running the method its contested
      thing routes to — `.agents/skills/model-the-domain` for a capability
      that earns it, `.agents/skills/architecture-design` otherwise — or the
      accepted record or spec that already settles it was named.
- [ ] Every ownership decision was written as a record under `wfctl arch-root`,
      or the absence of one was declared out loud.
- [ ] A change to a security control has a `## Threat model` section in its
      record, written before any code.
- [ ] Every level-3 choice that weighed credible alternatives left a record under
      `<arch-root>/design/`, and `design.md` points at it instead of restating it,
      or the change carries a `brainstorm.software-design` claim with a reason.
- [ ] `design.md` holds behavior and structure, and no level-4 code.
- [ ] Under `auto_approve`, every gate was answered in its rendered form and no
      record carries an empty `Considered` — the mode moved the approval, and
      an unwritten alternative is a decision nobody can reverse.
- [ ] Each gate's answer was rendered in its form — literal strings for level 1,
      a boundary sketch for level 2, a two-column split for level 3 — not a
      paragraph, and not a table chosen by default.
