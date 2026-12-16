---
status: approved
supersedes: 1207-notes-number-authorizations
governs: evidence-and-derivation
---

# Each new review note line names its issue

## Context

The `review` check on GitHub can't read the state folder, so it recounts rounds
from the review notes before it counts the agent's sign-off.
`review-round-window.md` has it require the cap plus any added rounds, so the
notes have to say which delivery a round belongs to and which authorizations
still apply.

`1207-notes-number-authorizations.md` gave each authorization a number, but no
line said which issue it was for. Each issue numbers its own authorizations from
1. When a branch is stacked on another issue's branch, GitHub reads both issues'
notes together. For example, the lower branch's sign-off follows authorization 3,
and the maintainer then adds 2 rounds to the upper issue as authorization 1. The
check ignores that addition, since 1 is below 3, and accepts the agent's sign-off
at 4 of 6.

A note can also lose its order. When two machines change the same note, git's
`cat_sort_uniq` merge sorts the lines and drops repeats.

## Verified

- `check_reviews_cmd` in `wfctl/cli.py` reads the branch with `git branch
  --show-current`, and `review.yml` checks out a commit. On GitHub, the check has
  no branch name, so it can't work out the issue.
- `record` in `wfctl/_review_notes.py` skips a line the note already holds.
- `_join` merges with `cat_sort_uniq`.
- `_recount` compares whole lines, such as `reviewed by security`. A line that
  starts with `issue` matches none of them.
- `_recount` reads line order on one commit only, to place a round after a
  sign-off there. If that order is lost, it refuses.

## Assumed

- None.

## Direct baseline

Keep the lines from `1207-notes-number-authorizations.md`, which carry a number
and no issue.

## Decision

wfctl adds four kinds of line and leaves today's lines as they are. Each one
starts with its issue:

```
issue 1079 delivery 2 reviewed by security
issue 1079 authorization 3 by a person: delivery 2, 2 more rounds
issue 1079 sign-off follows authorization 3
issue 1079 signed off by auto-approve
```

1. Each completed round adds the first line beside `reviewed by security`.
2. Each authorization adds the second. One that opens a delivery ends in
   `opened` instead of a number of rounds.
3. A person's sign-off adds the third when the issue has an authorization, beside
   `signed off by a person`.
4. The agent's sign-off adds the fourth beside `signed off by auto-approve`. It
   tells the check which issue to recount.

The check recounts the agent's sign-off with the lines of the issue it names and
ignores every other issue's lines. The delivery is the highest number on those
lines. An authorization still applies when its number is above every `sign-off
follows` line for that issue. Neither rule depends on the order of the lines.

If the agent's sign-off names no issue, the check uses today's recount. However,
if any other line on the branch names an issue, the check doesn't count that
sign-off, since it can't tell which rounds it needs.

wfctl writes the authorizations that still apply again with each completed round,
and before the agent's sign-off. A rebase or a second branch leaves the earlier
commits behind, and the check would otherwise miss them.

## Diagram

```
              baseline                              decision

stable    ┌──────────────────────┐        ┌──────────────────────┐
          │ lower issue's notes  │        │ lower issue's notes  │
          └──────────▲───────────┘        └──────────────────────┘
                     │ reads
          ┌──────────┴───────────┐        ┌──────────────────────┐
          │ review check         │        │ review check         │
          └──────────┬───────────┘        └──────────┬───────────┘
                     │ reads                         │ reads
volatile  ┌──────────▼───────────┐        ┌──────────▼───────────┐
          │ this issue's notes   │        │ this issue's notes,  │
          │                      │        │ each naming it (new) │
          └──────────────────────┘        └──────────────────────┘
```

The decision has one arrow fewer. In the baseline, a sign-off or an authorization
on the lower issue changes the limit for the upper one. In the decision, it
changes nothing the check reads for the new lines.

## Considered

- Keep the lines without an issue, as in the direct baseline. We didn't choose
  this because a lower branch's sign-off can hide rounds the maintainer added.
- Give the check the branch name from GitHub, and work out the issue from it. We
  didn't choose this because a repository's issue key pattern is in `.agents/`,
  which isn't committed, so GitHub could read a different key than the local
  machine did.
- Have the agent's sign-off write the limit, such as `limit 6`. We didn't choose
  this because the check would then trust a total from the machine it's checking,
  instead of working one out.
- Use line order instead of numbers. We didn't choose this because a sorted note
  can hide an authorization, and two identical ones on one commit become a single
  line.
- Put the delivery on today's line, as in `reviewed by security in delivery 2`. We
  didn't choose this because an older wfctl wouldn't recognize the line and would
  report a reviewed commit as unreviewed.

## Consequences

- A round with no delivery line belongs to delivery 1, so notes written before
  this change still count. On a stacked branch, the lower issue's older rounds can
  still count for the upper one, as they do today.
- A round that names another issue doesn't count. This makes GitHub agree with the
  local count, which already keeps each issue separate.
- No new line matches a coverage line, so an authorization can't mark a commit as
  reviewed.
- The notes don't carry the maintainer's reason. It stays in the event log, and
  `wfctl measure` stores it.
- The check sees only the rounds noted on its own branch. When two branches share
  a delivery, the agent's sign-off can be refused on GitHub, and the maintainer
  signs off instead.

## Verification

- A test stacks a branch on one whose sign-off follows authorization 3, adds 2
  rounds to the upper issue as authorization 1, and the check refuses the agent's
  sign-off at 4 of 6.
- A test has the agent's sign-off name no issue on a branch whose notes name one,
  and the check doesn't count it.
- A test sorts every note and gets the same answer about added rounds and the
  current delivery.
- A test adds 2 rounds twice on one commit, and the check requires the cap plus 4.
- A test notes an authorization on an unreviewed commit, and the commit is still
  unreviewed.
- A test adds 2 rounds, rebases, runs the remaining rounds, and the check still
  requires them.
- A test reads notes with no delivery line and gets today's answer.

## Log

- 2026-12-15  proposed  — #1207 plan review PR-003: a lower branch's sign-off could hide added rounds. The maintainer agreed to name the issue in each new line. The agent's own line is new here, since GitHub's check has no branch name.
- 2026-12-15  approved  — the maintainer approved it in the #1207 planning session
