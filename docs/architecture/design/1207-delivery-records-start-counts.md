---
status: approved
governs: evidence-and-derivation
---

# Each delivery records its starting round counts

## Context

`review-rounds-per-delivery.md` gives each delivery its own rounds, and
`review-round-window.md` lets the maintainer add rounds to one. wfctl needs to
store when a delivery opened and how many rounds were added. If it loses that
record, it has to refuse the review instead of counting from 0.

Two commands compare a group's count with the cap. `wfctl review start` refuses
a run, and `wfctl status` reports what comes next. Both have to use the same
rule.

## Verified

- `_rounds_used` in `wfctl/_review.py` takes the larger of the branch's run
  count and the issue's tally.
- `_tally_round` writes one empty numbered folder per round, and
  `rounds_tallied` counts the folders whose names are digits. A file inside a
  folder doesn't change that count.
- `_in_window` subtracts the count the sign-off recorded. When that count is
  above the rounds used, it returns all the rounds used.
- `_start_lock` locks one group's folder in the branch's state folder. Two
  branches on one issue take different locks.
- `latest_sign_off` reads `sha` and `rounds` from the sign-off file and ignores
  any other field.

## Assumed

- Nobody runs an older wfctl on the issue after its second delivery opens. An
  older version ignores the delivery record, so it counts every round on the
  issue and refuses too early.

## Direct baseline

Give each delivery its own tally folder, such as `deliveries/2/rounds/security`.
The count is the number of folders inside, and opening a delivery creates a new
folder.

## Decision

The issue's tally keeps counting up across deliveries. A new file beside it,
`deliveries.json`, lists the deliveries. Each entry holds its number, when it
opened, each group's count at that moment, and its authorizations. An
authorization holds its own number, which counts up across the issue, and the
rounds it added.

One function works out where a group stands:

1. The window starts at the larger of two counts: the one the delivery started
   at, and the one the branch's latest sign-off recorded.
2. The rounds used are the group's count minus that start.
3. The limit is the cap plus every round added to the delivery since the latest
   sign-off. The sign-off file records the number of the last authorization
   before it, so wfctl compares numbers instead of times.

Each new tally folder holds a small file naming its delivery and branch. A
folder with no such file belongs to delivery 1. If any folder names a delivery
and `deliveries.json` is missing, wfctl refuses. It also refuses when the file
can't be read, when a delivery starts below the one before it, or when the tally
is below the count the open delivery started at. A tally that falls but stays at
or above that count isn't noticed. For example, if a delivery starts at 4 and
its tally falls from 8 to 6, another branch can run 2 more rounds.

wfctl saves each authorization in three places while it holds the issue's lock:
the branch's event log, then the review note on the branch's head commit, then
`deliveries.json`. The rounds go last, so wfctl never adds rounds that GitHub
can't count. The event names the issue. If
`deliveries.json` is missing and any event log in the project's state folder
holds an authorization for the issue, wfctl refuses. If any of the three writes
fails, the command says that nothing was authorized, and running it again uses the same
authorization number. `wfctl measure` lists each number once.

The agent's sign-off reads the deliveries again under that lock, and refuses if
they changed since its checks. Otherwise, another branch could run an added
round between the checks and the write.

Before opening a delivery, wfctl brings the tally up to the count it's about to
record. A branch reviewed before the tally existed can have more runs than the
tally shows, and the next review would otherwise be refused as a lost count.

`review start` and `review authorize` both take one lock in the issue's folder.
A round that starts while a delivery opens then belongs to one or the other.

## Diagram

```
              baseline                                 decision

stable    ┌────────────────────┐          ┌────────────────┐ ┌──────────────────────┐
          │ tally, one folder  │          │ tally, one for │ │ deliveries.json (new)│
          │ for each delivery  │          │ the issue      │ │ start counts, added  │
          └─────────▲──────────┘          └───────▲────────┘ └──────────▲───────────┘
                    │ reads                       │ reads               │ reads
══ state folder ════╪═════════════════════════════╪═════════════════════╪═══════════
                    │                             │                     │
volatile  ┌─────────┴──────────┐          ┌───────┴─────────────────────┴───────────┐
          │ window count       │          │ window count                            │
          └─▲────────────────▲─┘          └─▲─────────────────────────────────────▲─┘
            │ calls          │ calls        │ calls                               │ calls
       ┌────┴────┐      ┌────┴───┐     ┌────┴────┐                           ┌────┴───┐
       │  start  │      │ status │     │  start  │                           │ status │
       └─────────┘      └────────┘     └─────────┘                           └────────┘
```

The decision reads one more file than the baseline. That second file is how
wfctl notices a loss. In the baseline, a deleted folder looks the same as a
delivery with no rounds used. In the decision, the tally and the start count
have to agree, so losing the record, or enough of the tally to fall below the
start count, is refused. A new rule about who gets
more rounds changes the window count and neither caller.

## Considered

- A tally folder for each delivery, as in the direct baseline. We didn't choose
  this because a lost folder reads as 0 rounds used.
- Store the rounds used as a number in `deliveries.json`. We didn't choose this
  because two starts at once could both write the same number. Creating a
  numbered folder already settles which start came first.
- Compare the times of the sign-off and the authorizations. We didn't choose
  this because two events in the same second have no order, and
  `725-sign-off-records-round-counts.md` rejected times for the same reason.
- Add the new rounds by lowering the start count. We didn't choose this because
  the maintainer asked to keep the history, and 4 of 4 would then read as 2 of 4
  instead of 4 of 6.

## Consequences

- An issue reviewed before this change needs no command. Its folders name no
  delivery, so they all count as delivery 1, and the next start writes the
  record.
- If someone deletes the record, the tally folders, and every event log that
  holds an authorization, wfctl can't tell the issue from a new one. `review-rounds-per-delivery.md` accepts that case.
- A sign-off from an older wfctl records no authorization number, so it reads as
  coming before every authorization. No authorization existed when it was made.
- A branch that names no issue, or a set `WFCTL_STATE_DIR`, has no delivery
  record and counts as it does today.

## Verification

- A test uses 8 rounds on one delivery, opens the next, and starts round 1 of 4.
- A test adds 2 rounds at 4 of 4 and gets 4 of 6, with every earlier run intact.
- A test adds rounds and then signs off, and the limit is the cap again.
- A test deletes the record, corrupts it, and lowers the tally. `review start`
  refuses each time and names the file.
- A test shows `review start` and `wfctl status` agree at every count.
- A test opens a delivery on a branch with more runs than the tally, then starts
  a round.
- A test makes the event log, the review note, or the record unwritable, then
  runs the authorization again and gets it once.
- A test adds a round, and runs it on another branch, while the agent signs off.
  The sign-off refuses.

## Log

- 2026-12-15  proposed  — #1207 level 3, how wfctl stores and counts a delivery's rounds
- 2026-12-15  approved  — the maintainer approved it in the #1207 design session
- 2026-12-16  amended   — #1207 PR review: the event log is written first, a missing record is checked against it, and a tally at or above the start count isn't noticed
- 2026-12-16  amended   — #1207 security review: the review note is written before the rounds are saved, so a failed note authorizes nothing
