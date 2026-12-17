---
status: approved
governs: evidence-and-derivation
---

# Each run saves its round's number

## Context

The agent can sign off only if its own branch ran every round it counts
(`delivery-rounds-limit-agent-sign-off.md`). By default, wfctl checks this with the
delivery number and branch saved in each round. In a shared `WFCTL_STATE_DIR`, a
branch has no delivery, so that check doesn't run.

`state-folder-per-branch.md` gives each branch its own reviews there. Previously,
every branch read the same reports. Now, a branch could use up the rounds and find
a blocker, and a second branch on the issue could sign off without seeing it.
`1207-agent-needs-complete-count.md` left this gap to #1212.

## Verified

- `issue_of` in `wfctl/evidence/_deliveries.py` returns None while the variable is
  set, so `RoundLedger.place` returns None and nothing checks who ran each round.
- `tests/test_review_agent_sign_off.py` reproduces the gap. Before the fix, the
  second branch's `wfctl review agent-sign-off` exited 0 and sent its note.

## Assumed

- An agent doesn't edit `run.json` to change the number. Threat T8 in
  `THREAT_MODEL.md` covers an agent that edits the state folder on purpose.

## Direct baseline

Compare the issue's count with the number of runs in the branch's folder. If they
match, the agent can sign off.

## Decision

`wfctl review start` saves the round's number on the issue as `round` in the run's
`run.json`, in both setups. In a shared folder, `RoundLedger.ran_elsewhere` counts
the branch's own runs whose number falls in the current window. If there are fewer
than the rounds used, the agent's sign-off refuses, and a person has to sign off.

A run with no `round` isn't counted, so a round from an older wfctl also makes the
agent stop. This applies when old rounds are only part of the count, not only when
they reach the limit by themselves.

`wfctl status` and `wfctl review start` use the same check, so neither sends the
agent to a sign-off that refuses.

Each round also names its branch before it takes a number. A start that fails
before saving its run still leaves the round named, so renaming the branch to
another issue doesn't give the round back. For this, `round.json` is now written
in a shared folder too, with `branch` and no `delivery`, so it doesn't count as a
sign that a delivery record was lost. Its `run_names_round` field says the run
will save the round's number, so a round and its run count once. A start builds
the round in a `.new-*` folder and renames it into place, and nothing counts that
folder before the rename.

## Diagram

```
              baseline                             decision

stable    ┌─────────────┐              ┌─────────────┐   ┌──────────────┐
          │ issue tally │              │ issue tally │   │ run.json     │
          │             │              │             │   │ round (new)  │
          └──────▲──────┘              └──────▲──────┘   └──────▲───────┘
                 │ reads                      │ reads           │ reads
volatile  ┌──────┴──────┐              ┌──────┴─────────────────┴───────┐
          │ count runs  │              │ ran_elsewhere (new)            │
          │ in folder   │              │ match each run to the window   │
          └──────▲──────┘              └───────────────▲────────────────┘
                 │ calls                               │ calls
          ┌──────┴──────┐              ┌───────────────┴────────────────┐
          │ agent's     │              │ agent's sign-off, status,      │
          │ sign-off    │              │ review start                   │
          └─────────────┘              └────────────────────────────────┘
```

The decision adds one saved value and one check. The issue's tally stays the only
count of rounds used, and the new value says only which of those rounds a run was.

## Considered

- Compare the two counts, as in the direct baseline. We didn't choose this because
  a run from before a sign-off would stand in for a round another branch ran after
  it.
- Save the branch's name in each round of the issue's tally, as a delivery does. We
  didn't choose this because it adds a second record of who ran a round to the
  shared folder, and `state-folder-per-branch.md` keeps no delivery record there.
- Keep delivery records in a shared folder. We didn't choose this because
  `state-folder-per-branch.md` rules it out.

## Consequences

- In a shared folder, two branches that split an issue's rounds both need a person
  to sign off at the limit.
- After an upgrade partway through an issue, the agent stops once at the limit. A
  person's sign-off clears it.
- An older wfctl ignores the new field.
- In the default setup, nothing reads the field yet.

## Verification

- Tests cover a blocker on another branch, a clean run on this branch beside it, a
  run from before a sign-off, and old rounds that are part of the count.
- A test shows that the agent can sign off after 4 clean rounds of its own.

## Log

- 2026-12-16  proposed  — #1212 security review run 001 found that no record names the saved round number
- 2026-12-16  approved  — the maintainer approved it in the #1212 session
- 2026-12-17  amended   — #1212 security review run 005: describes what each round
  stores since the fix for #1272 case 2
