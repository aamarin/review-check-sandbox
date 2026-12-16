---
status: superseded
governs: evidence-and-derivation
---

# Review notes number each authorization

## Context

The `review` check on GitHub can't read the state folder, so it recounts rounds
from the review notes before it counts the agent's sign-off.
`review-round-window.md` has it require the cap plus any added rounds, so the
notes now have to say which delivery a round belongs to and which authorizations
still apply.

A note can lose its order. When two machines change the same note, git's
`cat_sort_uniq` merge sorts the lines and drops repeats. If the check relied on
order, a sorted note could hide an authorization, and the check would then
accept the agent's sign-off too early.

## Verified

- `record` in `wfctl/_review_notes.py` skips a line the note already holds.
- `_join` merges with `cat_sort_uniq`.
- `_coverage` reads `reviewed by <group>` and the two sign-off lines, and ignores
  any line it doesn't recognize.
- `_recount` reads line order on one commit only, to place a round after a
  sign-off there. If that order is lost, it refuses.

## Assumed

- None.

## Direct baseline

Add one line for each authorization, such as `2 rounds added by a person`, and
work out which ones still apply from their place after the sign-off line.

## Decision

wfctl adds three kinds of line and leaves today's lines as they are:

```
delivery 2 reviewed by security
authorization 3 by a person: delivery 2, 2 more rounds
sign-off follows authorization 3
```

1. Each completed round adds the first line beside `reviewed by security`.
2. Each authorization adds the second. One that opens a delivery ends in
   `opened` instead of a number of rounds.
3. A person's sign-off adds the third when the issue has an authorization, beside
   `signed off by a person`.

The check uses the highest delivery number it finds on the branch. An
authorization still applies when its number is above every `sign-off follows`
line. Neither rule depends on the order of the lines.

wfctl writes the authorizations that still apply again with each completed round,
and before the agent's sign-off. A rebase or a second branch leaves the earlier
commits behind, and the check would otherwise miss them.

## Diagram

```
              baseline                              decision

stable    ┌──────────────────────┐        ┌──────────────────────┐
          │ git's sorting merge  │        │ git's sorting merge  │
          └──────────┬───────────┘        └──────────┬───────────┘
                     │ reorders                      │ reorders
          ┌──────────▼───────────┐        ┌──────────▼───────────┐
          │ added rounds, placed │        │ added rounds, each   │
          │ by line order        │        │ with a number (new)  │
          └──────────▲───────────┘        └──────────▲───────────┘
                     │ reads order                   │ reads numbers
volatile  ┌──────────┴───────────┐        ┌──────────┴───────────┐
          │ review check         │        │ review check         │
          └──────────────────────┘        └──────────────────────┘
```

Both graphs have the same parts and the same two arrows. They differ in what the
check reads. In the baseline, a second machine writing the same note changes the
answer. In the decision, it changes nothing the check reads.

## Considered

- Use line order, as in the direct baseline. We didn't choose this because a
  sorted note can hide an authorization, and two identical ones on one commit
  become a single line.
- Put the delivery on today's line, as in `reviewed by security in delivery 2`.
  We didn't choose this because an older wfctl wouldn't recognize the line and
  would report a reviewed commit as unreviewed.
- Write the limit itself, such as `limit 6`. We didn't choose this because the
  check would then trust a total from the machine it's checking, instead of
  working one out.

## Consequences

- A round with no delivery line belongs to delivery 1, so notes written before
  this change still count.
- No new line matches a coverage line, so an authorization can't mark a commit as
  reviewed.
- The notes don't carry the maintainer's reason. It stays in the event log, and
  `wfctl measure` stores it.
- The check sees only the rounds noted on its own branch. When two branches share
  a delivery, the agent's sign-off can be refused on GitHub, and the maintainer
  signs off instead.

## Verification

- A test sorts every note and gets the same answer about added rounds and the
  current delivery.
- A test adds 2 rounds twice on one commit, and the check requires the cap plus 4.
- A test notes an authorization on an unreviewed commit, and the commit is still
  unreviewed.
- A test adds 2 rounds, rebases, runs the remaining rounds, and the check still
  requires them.
- A test reads notes with no delivery line and gets today's answer.

## Log

- 2026-12-15  proposed  — #1207 level 3, how GitHub learns about deliveries and added rounds
- 2026-12-15  approved  — the maintainer approved it in the #1207 design session
- 2026-12-15  superseded  — by `1207-note-lines-name-issue.md`, since the lines named no issue and a stacked branch mixed two issues up
