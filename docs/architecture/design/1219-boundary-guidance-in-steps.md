---
status: proposed
governs: design-method
---

# Boundary guidance goes in the existing design steps

## Context

An agent running `architecture-design` compares approaches against a direct
design, but the skill doesn't say when a requirement calls for a boundary.
Agents either skip the question or pick a pattern by name. #1219 adds that
guidance, covering functional separation, Ports and Adapters, and extension
contracts.

The #1096 research proposed a new reference file, `policy-boundaries.md`,
loaded only when a driver needs it. Much of that draft repeats what neighboring
skills already say. This record decides where the guidance goes.

## Verified

- Step 3 of `architecture-design/SKILL.md` already requires two or three
  approaches, with a direct baseline among them, and asks for each one's
  benefits and costs. Step 5 already asks which check guards a decision.
- `clean-code/references/boundaries.md` covers narrow contracts, translation at
  the edge, contract tests, and when a wrapper is worth adding.
  `clean-code/references/classes-and-modules.md` covers dependency direction and
  separating construction from use.
- `pattern-selection/SKILL.md` lists "Interfaces are added only to enable mocks"
  as a red flag.
- `test-planning/references/plan-contract.md` gives each obligation its test
  level, so choosing a level already has an owner.
- No skill under `wfctl/agents/` mentions Ports and Adapters, hexagonal
  architecture, Clean Architecture, or a microkernel as an approach to compare.

## Assumed

- Short text in the steps changes what an agent recommends. The walkthroughs
  would show this is wrong if an agent adds a port where functional separation
  is enough, or misses an invariant that isn't the top-ranked driver.
- Every run can afford the added text. If the guidance grows past a few short
  paragraphs, a reference loaded on demand becomes the better choice.

## Direct baseline

Edit two places in `architecture-design/SKILL.md`. Step 3 gains the three
requirements that add an approach to the comparison. Step 5 gains the checks
each chosen boundary calls for. No file is added.

## Decision

We chose the direct baseline. Step 3 tells the agent to go through every
material driver and business invariant, not only the top-ranked driver. A
boundary is compared only when one of them states a requirement for it. Step 5
asks only for the checks that fit the chosen boundary, so a design with no
adapter never owes an adapter test.

Both steps point to the skill that owns the next question instead of repeating
its answer: `clean-code` for arranging the code, and `test-planning` for
choosing cases, levels, and techniques.

![Each requirement adds one approach to compare, and each approach has its own checks](../drawings/1219-boundary-guidance-in-steps.svg)

## Diagram

```
        decision (the baseline won)                 strongest alternative

  architecture-design                         architecture-design
    step 3 (new text) ── points to ─► clean-code       step 3 ── loads ─► policy-boundaries.md (new)
    step 5 (new text) ── points to ─► test-planning    step 5 ── loads ─►   │
                                                                            ├─ repeats ─► clean-code
                                                                            ├─ repeats ─► test-planning
                                                                            └─ repeats ─► step 3's cost comparison
```

The alternative has one more file and three places where the same rule is
written twice. A change to how adapters are tested touches `test-planning` in
the decision, and both `test-planning` and `policy-boundaries.md` in the
alternative.

## Considered

- `policy-boundaries.md`, loaded on demand. It would keep the skill shorter for
  a change that needs no boundary. We didn't choose it because the part no other
  skill covers fits in two short passages, and an agent has to recognize the
  requirement before it would know to load the file.
- Extending `clean-code/references/boundaries.md`. We didn't choose it because
  `clean-code` starts once a boundary is settled, and this guidance decides
  whether there should be one.
- A new skill. We didn't choose it because #1219 rules it out, and it would be a
  second method for comparing designs.

## Consequences

Every run of `architecture-design` reads the added text, including runs that
need no boundary. In return, an agent sees the question at the moment it
compares approaches.

The main risk is that naming three patterns in the step makes agents use them
more. The text counters this by keeping the direct design as the default and
requiring a stated requirement for anything else.

## Verification

- Fresh agents run the installed skill on cases where the direct design wins, a
  lower-ranked invariant justifies a boundary, and functional separation is
  enough without a port.
- A review of the diff confirms that it adds no skill file, pipeline step, gate,
  or required output.

## Log

- 2026-12-15  proposed  — #1219 decides where the boundary guidance lives
