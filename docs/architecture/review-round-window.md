---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, worktree-guard
supersedes: review-round-count
---

# The maintainer controls review rounds and sign-offs separately

## Context

A review round is one run of every review group, in order. Each fix a group
commits is a new commit, so it starts another round. In an autonomous run,
nobody is there to stop that loop, so wfctl counts each group's runs on the
branch and refuses to start one past the cap (`review-round-count.md`). The
user gets past the cap by signing off with `wfctl review sign-off`.

Currently, a sign-off doesn't reset the count. It covers the commits it lists,
and any commit added after it is unreviewed. Once a group is at the cap,
`wfctl review start` refuses every later commit until the user signs off again.
As a result, every commit after the third round needs its own sign-off,
including a one-line fix for a PR review comment, and no reviewer looks at any
of them.

For example, a branch reaches its third round, and a PR reviewer then leaves
four comments. The agent fixes each one in its own commit, B to E. Today the
user signs off four times, and the panel reviews none of the four fixes. A run
that keeps hitting the cap gets reviewed less, which defeats the purpose of the
panel.

## Direct baseline

Keep `review-round-count.md` as it is. The user signs off on each commit past
the cap, and a repository that wants more rounds raises `review.rounds` on the
trunk.

This needs no new code. However, each sign-off still lets a commit through
unreviewed. The cap also doesn't stop the loop, since it asks the user to
approve each pass instead.

## Decision

The maintainer makes three separate decisions about a review, and only a person
can make them:

1. Open a new delivery, which gives every review group the cap's number of
   rounds (using `wfctl review authorize delivery <number>`).
2. Add a number of rounds to the current delivery (using `wfctl review
   authorize rounds <count> --delivery <number>`). The maintainer chooses the
   count each time, and there's no default.
3. Sign off on the commits that still need a review (using `wfctl review
   sign-off`). As before, this also gives every group the cap's number of
   rounds again.

The first two allow reviews and nothing else. They don't mark a commit as
reviewed, move a group's last reviewed commit, or change a past run. This means
the worktree guard and the `review` check on GitHub still refuse a PR while a
commit has no review and no sign-off.

Added rounds raise the limit and keep the count. For example, a group at 4 of 4
rounds is at 4 of 6 after the maintainer adds 2. Every group gets the added
rounds. They last until the next sign-off or the next delivery, which starts the
count again at the cap.

Both authorize commands need a reason, and they name the delivery they apply to.
wfctl refuses to add rounds to a delivery that isn't open, or to open one that
isn't next in order. The user approves each command at Claude Code's prompt, as
they do for a sign-off. Auto-approve can't add rounds or open a delivery, and
the agent has no command of its own for either.

wfctl records each authorization in the branch's event log, with the delivery,
the number of rounds, the reason, and each group's count at the time. `wfctl
measure` reports them, so the maintainer can see later how often a delivery
needed more rounds and why.

The `review` check on GitHub follows the same rules. wfctl writes each
authorization as a review note, and the check never counts that note as a review.
The check counts no rounds, since the agent's sign-off it counted them for was
removed (`maintainer-signs-unreviewed-commits.md`). wfctl writes the note
locally first, and origin has it only once the push succeeds.

The rest of this section describes how a sign-off works, which hasn't changed.

Each group runs once per round, and wfctl counts the rounds each group has
started, as `review-round-count.md` decided. A sign-off now also opens a new
window: each group can start up to the cap's number of rounds again, counted
from the latest sign-off. When a group has used its window, `wfctl review
start` refuses as it does today and asks the user to sign off again.

The sign-off still covers the commits it lists, so the user can sign off and
merge right away. This keeps the release flow working, since a release PR gets
no panel and merges on a sign-off alone.

A sign-off doesn't move a group's last reviewed commit. As a result, the first
round in a new window reviews every commit since the group's last review,
including the ones the sign-off covered. In practice, the user signs off at the
commit `review start` just refused, and the next round reviews that commit.

The window size is the cap `review start` reads when it runs. The sign-off
records each group's round count at the time it was given, not the cap. So when
#723 lets the user approve a branch's own cap, the window follows that cap, and
there's no second setting to keep in sync.

In the example above, the user signs off at B. Rounds 4, 5, and 6 review B, C,
and D. At E, `review start` refuses until the user signs off again. The user
signs off twice, and every fix gets a review.

## Owns truth

wfctl counts how many rounds each group has started since the latest sign-off,
and decides whether the group may start another. The user decides when a new
window opens, by signing off or by opening a delivery, and how many rounds to
add to the current delivery. wfctl can't make those decisions, since it can't
tell whether more review is worth its cost.

The agent shouldn't keep the count, since the cap exists to stop the agent's
loop. The agent also can't keep the count reliably, because clearing or
restarting the conversation loses it right when it matters.

The agent shouldn't open a window either, because then the cap would stop
nothing. The user approves each sign-off and each authorization at Claude Code's
prompt, or runs it in their own terminal.

## Boundary

```mermaid
flowchart TB
  subgraph agent["agent (coordinator)"]
    start["wfctl review start"]
  end
  subgraph wfctl
    runs[("run records and round tally for the group")]
    signoff[("sign-off: the commit and each group's round count")]
    count["count the rounds the group started since the latest sign-off or new delivery"]
    authorized[("authorizations: a new delivery, or added rounds")]
    cap["round cap"]
    write["write the next run record"]
    refuse["refuse: ask the user to sign off"]
  end
  user(["user"])

  start --> count
  runs -.-> count
  signoff -.-> count
  cap -.-> count
  authorized -.-> count
  count -- "under the cap" --> write
  write -.-> runs
  count -- "at the cap" --> refuse
  refuse --> user
  user -- "approves wfctl review sign-off" --> signoff
  user -- "approves wfctl review authorize" --> authorized
  authorized -- "these commits are reviewed" --x signoff
  agent -- "open a new window" --x wfctl
  agent -- "this is only round two" --x wfctl
```

A solid arrow is a direct call, a dotted arrow is a file wfctl reads later, and
an arrow ending in x is a claim wfctl doesn't accept from the agent. With no
sign-off on the branch, the window starts at the branch's first round, which
matches today's count.

## Considered

- Keep the cap as it is, as described in the direct baseline. We didn't choose
  this because each commit past the cap gets a sign-off and no review, so the
  run that hits the cap most often is the one reviewed least.
- Count one window for the whole branch rather than per group. We didn't choose
  this because today's count is per group, and per group is the smaller change.
  Since each group runs once per round, the two counts agree in practice.
- Have the sign-off only open the window and stop covering its commits, so the
  panel has to review them before merge. We didn't choose this because a user
  who signs off to merge right away would have to run another round first. That
  breaks the release flow, where a release PR merges on a sign-off alone.
- Keep the sign-off as the only way to get more rounds. This record first chose
  that, because a sign-off already says the user approves going on. #1079 showed
  the problem. A maintainer who only wanted another review also had to let the
  unreviewed commits merge. That's why `wfctl review authorize` is now separate.
- Give a fixed number of rounds each time, such as the cap. We didn't choose
  this because one small fix often needs one more round, not four.
- Have the sign-off stop giving rounds, now that a separate command does. We
  didn't choose this because release PRs and current branches rely on how the
  sign-off works.
- Fail the `review` check when a PR has more rounds than were authorized. We
  didn't choose this because the cap limits the cost of a review loop. Blocking
  a PR for too much review would remove no risk from the merge.
- Store the cap in the sign-off, so a window keeps the size it had when it
  opened. We didn't choose this because a branch would then carry a cap the
  trunk no longer sets, and #723's approved branch cap would have a second value
  to disagree with.

## Consequences

- The `review-round-count.md` consequence that "a sign-off doesn't reset the
  count" no longer holds. Its other decisions and consequences carry over
  unchanged: one run per group per round, a run that's started and abandoned
  still counts, rounds count across the whole branch before and after the PR
  opens, and the count is tamper-evident rather than unforgeable.
- Adding rounds doesn't let the agent sign off a second time under auto-approve.
  It never signs off, as
  `maintainer-signs-unreviewed-commits.md` says. If rounds were added, every group that
  still owes a review uses them first.
- If the cap is 0, both authorize commands refuse. The repository has turned
  review off, and changing `review.rounds` on the trunk is how to turn it on.
- A measurement is stored with the specs, so a public spec store publishes each
  authorization's reason.
- Signing off twice in a row doesn't stack windows. The window is counted from
  the latest sign-off, so a second sign-off with no rounds in between leaves the
  same window.
- Renaming a branch after a sign-off closes its window, and the user signs off
  again. The sign-off stays in the branch's own state folder
  (`review-rounds-per-delivery.md`), while the round tally is kept by issue, so the
  new folder has no sign-off. This errs toward fewer rounds.
- The rounds a sign-off gives count only for the branch it was given to
  (`approvals-carry-branch-id.md`). A new branch that reuses a deleted branch's
  name gets none of them. If git can't save the branch's ID, the sign-off still
  covers its commits, but it opens no rounds. The rounds the branch already used
  still count, including any it ran under an earlier name.
- `wfctl review sign-off` still says "nothing unreviewed" when every commit has
  been reviewed, so the user can't open a window before one is needed. The user
  signs off at the next refusal.
- `wfctl status` counts the window the same way `review start` does, so the
  status screen and the refusal always agree. #665's status row shows
  each group's rounds against the cap, and with this decision that count is the
  rounds since the latest sign-off.
- The round counts in the sign-off are tamper-evident, not unforgeable. An
  agent can edit the sign-off file in the state folder, the same limit the run
  records have.

## Log

- 2026-11-05  proposed    — #725 level 2, after Andre agreed a sign-off opens a
  per-group window, still covers its commits, and leaves the window size to the
  cap `review start` reads
- 2026-11-06  accepted    — #725 level-2 design session, 2026-11-05: Andre agreed a sign-off opens a per-group window, still covers its commits, and leaves the window size to the cap
- 2026-12-15  amended     — #1207: the maintainer asked this record to cover three separate decisions: a new delivery, a chosen number of added rounds, and the sign-off. Authorizations cover no commits, are recorded for measurement, and can't come from auto-approve. The sign-off works as before.
- 2026-12-15  accepted    — approved at the permission prompt
- 2026-12-16  amended     — #1212: a sign-off's rounds count only for the branch it was given to, since a new branch with a deleted one's name got them too.
- 2026-12-16  accepted    — #1212: reviewed the amendment, 2026-12-16
- 2026-12-19  amended     — #1232: the `review` check no longer counts rounds for an agent sign-off, which no longer exists.
