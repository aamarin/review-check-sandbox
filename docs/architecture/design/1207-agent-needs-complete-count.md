---
status: approved
governs: evidence-and-derivation
---

# The agent signs off only on a complete round count

## Context

`agent-signs-off-at-round-cap.md` lets the agent sign off once every group has
used its rounds. `delivery-rounds-limit-agent-sign-off.md` adds that its own
branch must have run every round it counts, since another branch's reports stay
in that branch's folder.

wfctl's round counts were built as a budget, where a count that's too high is
safe. The agent's check read the same counts as proof of who ran each round, and
there a missing round looks like a clean one. Four reviews of #1207 each found
another way a round could go missing or be credited to the wrong branch. Two of
them came from older versions: wfctl 0.24.1 and older kept no tally for the
issue, and 0.33.0 and older didn't record which branch ran a round.

## Verified

- `_rounds_used` in `wfctl/_review.py` takes the larger of the branch's run count
  and the issue's tally, so two branches with 4 runs each count as 4.
- `bring_tally_up` adds folders that name no branch, and `_round_branch` in
  `wfctl/evidence/_deliveries.py` reads them as None.
- `wfctl review start` writes `delivery.json` in every run folder on an issue's
  branch. An older run folder has none.
- `wfctl review sign-off` writes `authorization` on an issue's branch, unless it
  can't read the delivery record. An older sign-off has no such field.
- The tests in `tests/test_review_rename.py` reproduce each gap.

## Assumed

- Nobody reviews the issue with an older wfctl after a newer one signs off or
  opens a delivery. `1207-delivery-records-start-counts.md` already assumes this.
- Another branch's state folder still exists. If someone deleted it, nothing
  shows that its older reviews ran.

## Direct baseline

Compare the rounds that name this branch with the rounds in the window. If the
two match, the agent can sign off.

## Decision

The budget keeps its counts. The agent's sign-off also needs the count to be
complete, and three things make it incomplete:

1. A round in the window records no branch.
2. The window starts at a sign-off that has no `authorization`. Its count may
   include runs the tally didn't hold, so another branch's later rounds can take
   numbers it already covers.
3. Another branch for the issue has a run with no `delivery.json`. No count may
   hold it.

A person's sign-off from this version clears all three, and so does a new
delivery. Both come after every older run, and both bring the tally up to their
counts first. `1207-delivery-records-start-counts.md` had only a new delivery do
that.

A sign-off brings the tally up before it asks the user to confirm. A round that
starts while they read then gets a number the sign-off doesn't cover. If they
cancel, the older runs stay in the tally, since the issue did use them.

So a missing `authorization` now means two things: the sign-off came before every
authorization, and its count may be incomplete.

## Diagram

```
              baseline                                  decision

stable    ┌─────────────┐                ┌─────────────┐ ┌───────────┐ ┌──────────────┐
          │ issue tally │                │ issue tally │ │ sign-off  │ │ other branch │
          │             │                │             │ │           │ │ run folders  │
          └──────▲──────┘                └──▲───────▲──┘ └─────▲─────┘ └──────▲───────┘
                 │ reads                    │ reads │ reads    │ reads        │ reads
══ state folder ═╪══════════════════════════╪═══════╪══════════╪══════════════╪════════
                 │                          │       │          │              │
volatile  ┌──────┴──────┐            ┌──────┴────┐ ┌┴──────────┴──────────────┴───────┐
          │ round count │            │ round     │ │ is the count complete? (new)     │
          └──▲───────▲──┘            │ count     │ └────────────────▲─────────────────┘
             │ calls │ calls         └──▲─────▲──┘                  │ calls
        ┌────┴───┐ ┌─┴──────────┐  ┌────┴───┐ │ calls    ┌──────────┴──────────┐
        │ start  │ │ agent's    │  │ start  │ └──────────┤ agent's sign-off    │
        └────────┘ │ sign-off   │  └────────┘            └─────────────────────┘
                   └────────────┘
```

The decision adds one component and three reads, all on the agent's side. In the
baseline, a new way for a round to go missing changes the count that both callers
share. In the decision, it changes only the new check, and `review start` still
counts rounds as it did.

## Considered

- Only bring the tally up at a sign-off. We didn't choose this alone because a
  sign-off an older wfctl already wrote keeps the gap, and so do another branch's
  older reviews.
- Store a list of every round with its branch, and drop the counts. We didn't
  choose this because older rounds still have no branch to list, so the same
  check is needed, and #1182 and #1212 read the files it would change.
- Add every branch's older runs to the tally after an upgrade. We didn't choose
  this because `review-round-issue-key.md` let that count restart once, and a
  branch could reach the cap with no round of its own.

## Consequences

- After an upgrade, the agent can stop once on a branch whose reviews were all
  clean. One sign-off or a new delivery clears it.
- The user reads why at the cap, since the message names what may be missing.
- At the cap, wfctl looks through the project's state folders for other branches
  of the issue.
- With `WFCTL_STATE_DIR` set, a branch has no delivery and this check doesn't run.
  Every branch there reads the same reports today. #1212 changes that, and has to
  close the gap before it merges.

## Verification

- Tests cover each of the three cases, and the agent signs off after a person's
  sign-off or a new delivery.
- A test shows that another issue's older reviews don't stop the agent.
- A test loses the tally and signs off, and the loss still shows.

## Log

- 2026-12-15  proposed  — #1207 code review run 003 found no record for what a sign-off does to the tally and when the agent trusts the count
- 2026-12-15  approved  — the maintainer approved it in the #1207 review session
