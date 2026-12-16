---
status: proposed
governs: evidence-and-derivation, worktree-guard
---

# The agent's sign-off has its own state file

## Context

`agent-signs-off-at-round-cap.md` lets wfctl sign off on a branch's tip under
auto-approve once every owing group has used the trunk's round cap. That
sign-off has to do two things a person's sign-off does, and skip a third:

1. It covers the commits under it, so the worktree guard, `wfctl status`, and
   the review step stop counting them as unreviewed.
2. It writes a note line to `refs/notes/wfctl-review`, so the `review` job on
   GitHub can count it.
3. It opens no new round window. A person's sign-off gives every group the
   cap's number of rounds again, and the agent's sign-off must not.

Currently, one file holds the sign-off, `reviews/sign-off.json` in the branch's
state directory. It stores the signed-off commit and each group's round count
when the person signed. Two readers use it. `coverage_from_state` returns the
commit as the one signed-off tip, and the guard, status, and review step pass
that tip to `unreviewed`. `latest_sign_off` returns the round counts, and
`review start` counts each group's window from them.

## Verified

- `_review.py:1451` `sign_off` overwrites `reviews/sign-off.json` with
  `{"sha", "at", "rounds"}`, so the file holds only the latest sign-off.
- `_review.py:1398` `latest_sign_off` reads the same file for both the commit
  and the round counts, and `start` (`_review.py:1205`) counts the window from
  the counts.
- `_review.py:1547` `coverage_from_state` returns the signed-off commit as a
  tuple of zero or one commit, and `unreviewed` (`_review.py:1566`) already
  takes a sequence of signed-off tips.
- `_review_notes.py:46` `coverage_from_notes` returns every commit carrying
  `signed off by a person` in the same position, and `check reviews`
  (`cli.py:9121`) passes it to `unreviewed`.
- `pending_at_head` (`_review.py:1725`) serves both the guard and the review
  step, so a tip `coverage_from_state` returns reaches both.

## Assumed

- No reader of `reviews/sign-off.json` other than `latest_sign_off` and
  `coverage_from_state` needs to see the agent's sign-off. If one does, such as
  a status line that names the latest sign-off, it reads the new file too. A
  grep for `sign_off_path` and `signed_off(` finds them.

## Direct baseline

The agent's sign-off writes `reviews/sign-off.json` like a person's, with a new
`"by": "auto-approve"` field and the round counts copied from the person's
sign-off it replaces. `latest_sign_off` returns the counts whatever the field
says, so the window doesn't reopen, and `coverage_from_state` returns the
commit as today. The notes reader matches the new line beside the person's.

## Decision

The agent's sign-off writes its own file, `reviews/agent-sign-off.json`,
holding the signed-off commit, the time, and the commit of the person's
sign-off it followed, or null when there was none. `reviews/sign-off.json`
stays the person's alone.

1. The guard, status, and `review start` count the agent's commit only while the
   review notes still count it, using the same recount as GitHub
   (`counted_agent_sign_offs`). The file alone isn't enough, since the user can
   authorize more review of that commit afterward. The file stays in place, so
   item 3 still holds. The one
   exception is `review sign-off`, which asks for coverage without the agent's
   tip. Otherwise a person signing off on the agent's commit would find nothing
   pending, and couldn't write `signed off by a person` there when CI refuses
   the agent's line.
2. `latest_sign_off` reads only the person's file. So `review start` counts the
   window exactly as today, and the agent's sign-off opens no window.
3. `wfctl review agent-sign-off` refuses when the agent file's recorded person
   sign-off is the current one, so a second agent sign-off can't follow until a
   person signs off.
4. `coverage_from_notes` adds a commit carrying `signed off by auto-approve` to
   the signed-off tips only when the recount passes: every group that would owe
   commits without it has a `reviewed by <group>` note on at least the cap's
   number of branch commits since the latest sign-off note of either kind, and
   a first group has reviewed on the branch. The recount lives in
   `_review_notes`, beside the reader, so `check reviews` and every other
   caller get the same answer. `wfctl review agent-sign-off` runs the same
   recount over the local notes before it writes anything, so a sign-off CI
   wouldn't count is refused locally first.

## Diagram

![The decision adds one file and one recount, and the round window's reader stays as it is](../drawings/905-agent-sign-off-own-file.svg)

Both graphs absorb the same change, adding the agent's sign-off. In the
baseline, the sign-off command writes the person's file, so both readers of it
change: `latest_sign_off` has to keep the person's round counts across an
overwrite, and `signed_off` returns the agent's commit as the person's. In the
decision, one new file gains one reader, `coverage_from_state`, and
`latest_sign_off` keeps its one arrow unchanged. The baseline adds one arrow
and changes the meaning of two, while the decision adds two arrows and changes
none. Neither adds a divider.

## Considered

- The direct baseline, one file with a `by` field. We didn't choose this
  because the person's file would then name a commit the person never signed
  off on. `review sign-off` repairs a missing note when `signed_off` returns
  the head (`cli.py:8431`), so it would write `signed off by a person` on the
  agent's commit. It also puts the window's correctness in a copied field the
  next change to `sign_off` can drop.
- A fourth value in the coverage tuple for agent sign-offs. We didn't choose
  this because every caller of `coverage_from_state` and `coverage_from_notes`
  passes the tuple straight to `unreviewed`, and eight call sites would change
  to pass one more value that `unreviewed` treats exactly like the third.
- The recount in `check reviews` rather than in `coverage_from_notes`. We
  didn't choose this because `review sign-off` and `unlisted` also read the
  notes' signed-off tips, and a sign-off CI refuses would then cover commits
  for them.

## Consequences

- A person's sign-off and the agent's can both stand on one branch, and the
  guard counts both.
- If the user authorizes more review of a commit the agent signed off on, the
  guard and status ask for that review. `wfctl check reviews` fails for it too,
  on GitHub as well, once the authorization's note is on `origin`.
- GitHub keeps a `review` check that already passed on the commit, since wfctl
  reruns that check only when it failed. The guard still stops the agent from
  merging, but a person can merge on GitHub until the check runs again.
- If wfctl saves the agent's sign-off but can't write its note, the commit stays
  unreviewed locally too. Running the command again writes the note.
- CI's recount is still the check that matters, as the level-2 record says,
  since the agent can write the local files.
- An older wfctl ignores the new file and the new note line, so a branch
  carrying only an agent sign-off reads as unreviewed there, which fails safe.

## Verification

- A test that signs off as the agent and then runs `review start` on a group at
  its cap, which still refuses.
- A test that signs off as a person, then as the agent, and checks that the
  guard counts the commits under both.
- A test that runs `check reviews` on notes where one owing group has fewer
  reviewed commits than the cap, which fails.

## Log

- 2026-12-04  proposed  — #905 level 3, where the agent's sign-off is stored so
  it covers commits without opening a round window.
- 2026-12-16  amended   — #1207 PR review: the guard, status, and `review start` count the agent's sign-off only while the review notes do
- 2026-12-16  amended   — #1207 security review: GitHub asks for the review only once the note is on `origin` and the check runs again
