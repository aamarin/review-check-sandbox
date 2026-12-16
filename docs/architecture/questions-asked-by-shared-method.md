---
status: accepted
diagram: component
governs: session-continuity, design-method
---

# One wfctl text sets how agents ask the user

## Decision

wfctl ships one set of asking rules, and every wfctl skill that asks the user a
question links to it instead of repeating it. The asking rules cover three
things:

1. Who decides. The agent settles a routine engineering choice and reports it.
   It asks the user about a business rule, a material risk, a change to an
   accepted decision, or an approval the workflow reserves for them.
2. How to ask. The question starts with what happens and who it affects, then
   gives the recommendation and one decision to make.
3. How to wait. The agent shows a pending question once, and silence is never an
   answer.

If the question comes from a review finding or a change in scope, the findings
method (`resolving-engineering-findings`) decides whether the user has to
answer it. The asking rules still cover the wording.

## Boundary

![One wfctl text sets how agents ask, and no personal skill sets it for other projects.](drawings/questions-asked-by-shared-method-component.svg)

## Context

The maintainer has been copying agents' questions into another chat to
understand them, then pasting the answer back (#1181). The questions open with
implementation details, so it's hard to tell what is being decided. Some didn't
need the maintainer. On #1039, the agent held three questions, and accepted
records already settled two of them.

Currently, each skill that asks has its own instructions or none. The only
general guidance is `conversation-response-shape`, a skill in the maintainer's
personal configuration. It covers the tone and length of a reply, but not who
should decide. wfctl stopped shipping it in #485 because tone is a personal
preference.

## Direct baseline

Add the asking rules to the maintainer's personal skill only. This changes
nothing in wfctl and fixes the problem on the maintainer's machine. However,
other projects that use wfctl would still get questions that open with
implementation details, and nothing would tell their agents which questions to
settle themselves.

## Owns truth

wfctl sets who decides and what a question contains, because both depend on
things wfctl ships, such as accepted records, approvals, and the pipeline's
stops. A personal skill shouldn't set them, since only one user has it.

The personal skill still sets tone, length, and format. wfctl shouldn't set
those, for the reason #485 gave.

The skills that ask shouldn't each carry the rules. There are several of them,
and the copies would drift apart as each one is edited.

## Considered

- **The maintainer's personal skill only.** This is the baseline above.
- **Ship `conversation-response-shape` again.** It already reaches the
  maintainer's agents on every prompt. We didn't choose this because it would
  impose one person's tone on every project, which #485 ended.
- **Add the rules to `resolving-engineering-findings`.** That skill already
  says which findings the maintainer decides. We didn't choose it because many
  questions have no finding behind them, such as a clarify question or a stale
  handoff.
- **A new skill.** This would also work. We didn't choose it because the
  maintainer asked for no new skill unless an existing one can't hold the rules,
  and one can.

## Consequences

- The maintainer's personal skill gets a short section on decision requests as a
  proposed diff. The maintainer decides whether to apply it.
- Nothing checks a question after it's sent. The user has already read it by
  then, which is why #476 retired the earlier reply checker. The rules stay
  prose, and an agent can still ignore them.
- The rules grant no approval. Merging, accepting a record, signing off, and
  waiving a review still need the user.

## Log

- 2026-12-15  proposed    — #1181: agents' questions needed a second explanation, and no shipped text said how to ask them
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/questions-asked-by-shared-method-component.svg sha256:75e45ddc84e8
