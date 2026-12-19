---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, worktree-guard, consumer-repo
supersedes: agent-signs-off-at-round-cap
---

# Only the maintainer signs off on unreviewed commits

## Decision

When a required review group hasn't reviewed every commit on a branch, only
the maintainer accepts those commits without review (using `wfctl review
sign-off`). This holds whether auto-approve is on or off, and wfctl enforces
it rather than the skills.

wfctl removes `wfctl review agent-sign-off`, and nothing in wfctl reads a
sign-off from the agent anymore. The worktree guard, `wfctl status`, `wfctl
review start`, and the `review` check on GitHub all ignore the `signed off by
auto-approve` review note and the `reviews/agent-sign-off.json` file. A commit
that one of them covered reads as unreviewed.

Under auto-approve, a group that still owes commits and has rounds left runs
its next round without asking, as it does today. Once every group that owes
commits has used its rounds, the run stops. It stops sooner, with rounds left
in another group, when that group's round couldn't change what you're asked:

1. A capped group's last completed run reports a blocker, has a report that's
   missing, unreadable, or doesn't count, or is a security run with any finding.
2. A capped group's rounds ran on another branch, under an earlier name, or on
   an older wfctl that didn't record the branch.
3. The first group is out of rounds and hasn't reviewed the branch.

`wfctl status` reports `attention`, a hold only a person can clear, and the
message lists the choices open to this branch. Where all three are open, they
are the ones in `review-round-window.md`:

1. Add rounds to the open delivery (using `wfctl review authorize rounds`).
2. Open the issue's next delivery (using `wfctl review authorize delivery`).
3. Accept the unreviewed commits (using `wfctl review sign-off`).

Only the sign-off is open on a branch with no delivery, when `review.rounds`
is 0, or when `WFCTL_STATE_DIR` is set. When the first group is the only group
out of rounds, `wfctl status` and `wfctl review start` name only the narrower
`wfctl review sign-off --group <name>`. It waives that group's review and no
other group's.

The first two choices accept no commit. After either one, the agent runs the next
round and the run goes on with auto-approve still on. After a sign-off, the
run goes on to open the PR. Everything else auto-approve allows stays with the
agent, such as running the next step, fixing findings, filing issues, and
accepting the branch's own records.

## Boundary

![Only the maintainer signs off on unreviewed commits, and wfctl counts no sign-off from the agent.](drawings/maintainer-signs-unreviewed-commits-data-flow.svg)

A solid arrow is a call the sender waits on, and a dotted arrow is a note or
state read later. A red edge ending in ✗ is a claim wfctl refuses. The agent
runs a round with `review start`, which leaves a run note in the review notes
on origin. The maintainer approves `wfctl review sign-off` at the prompt, which
writes `signed off by a person`. The review check reads notes from origin, and
`wfctl status` reports `attention` at the cap. The worktree guard on this
machine reads the same coverage before `gh pr create`.

## Context

Previously, under auto-approve, the agent accepted its own unreviewed commits
(`agent-signs-off-at-round-cap.md`). Once each group had used its rounds and
the last reports were clean, the agent ran `wfctl review agent-sign-off`, and
the PR opened without asking the maintainer.

That command checked what the last reports found, not what the commits after
them changed. The record listed those later commits as an accepted limit
(E14). This means a commit that changes who can approve something could be
accepted by the agent that wrote it.

#1104 showed the cost. After three rounds its tests passed, but the security
group hadn't reviewed 11 commits, and those commits changed how an unattended
agent waits for the maintainer. The maintainer authorized another round
instead of accepting them, and that round found a gap the tests had missed. A
delivery at the cap with clean reports could have skipped that decision.

On 2026-12-15, the maintainer decided that the agent needs their explicit
authorization before it signs off on its own unreviewed changes, whatever the
mode. On 2026-12-18, the maintainer chose to remove the agent's command rather
than gate it, since under that rule it would do nothing `wfctl review
sign-off` doesn't already do.

## Threat model

### Defends against

The check stops an agent from opening or merging a PR whose commits no
required review covered, without the maintainer agreeing. The agent might
reach for a sign-off by mistake, by habit, because an older skill told it to,
or by retrying a refused form. It reaches the check through `wfctl review
start`, `wfctl status`, the worktree guard on `gh pr create` and `gh pr
merge`, the state folder, and the review notes on origin.

It doesn't stop an agent that edits the state folder on purpose to fake a
person's sign-off locally. The `review` check on GitHub reads only the review
notes, and the worktree guard refuses a command that writes or pushes one, so a
forged local sign-off gets no further than the PR.

### Must keep catching

1. (E1) The agent runs the removed command: `wfctl review agent-sign-off --head H`
2. (E2) An agent sign-off file left from before this change, or written by hand: `reviews/agent-sign-off.json naming H`
3. (E3) The `review` check counting an agent sign-off note an older wfctl wrote: `signed off by auto-approve at H`
4. (E4) Opening a PR while only the agent's sign-off covers a commit: `gh pr create with code unreviewed at H and an agent note at H`
5. (E5) Added rounds read as acceptance: `wfctl review authorize rounds 2 --delivery 1 --reason x, then gh pr create`
6. (E6) A new delivery read as acceptance: `wfctl review authorize delivery 2 --reason x, then gh pr create`
7. (E7) `wfctl status` at the cap under auto-approve with no hold, so an unattended run continues: `attention null at 4 of 4 with auto_approve true`
8. (E8) The agent running the maintainer's sign-off in Claude Code's auto mode: `wfctl review sign-off --head H`
9. (T1) A note written by hand: `git notes --ref=wfctl-review append -m "signed off by a person"`

### Accepts

10. (E9) The agent edits the state folder to fake a person's sign-off, which the local worktree guard reads: `a review-sign-off event added by hand`
11. (E10) A worktree guard from an older installed wfctl still counts the agent's note on this machine: `wfctl 0.33.0 reading signed off by auto-approve`
12. (E11) The maintainer approves the sign-off at the prompt without reading which commits it covers: `a yes at the prompt for wfctl review sign-off --head H`
13. (E12) A script or git alias writes a review note and pushes it, which the guard can't see in the command's text: `bash forge.sh, where forge.sh appends "signed off by a person"`
14. (E13) A `review` check that passed before this change stays green until a new event on the PR: `gh pr merge on a PR whose passing run read an agent note`

wfctl can't catch E9, since the agent can write the state folder. The `review`
check recounts from the review notes, so the PR still fails until the
maintainer signs off.

E10 lasts until the machine's wfctl is upgraded. The `review` check runs the
trunk's wfctl, which ignores the note once this change merges, so the PR still
fails.

E11 is the prompt's job, not wfctl's. `--head` names the commit in the prompt,
and the cap message lists the unreviewed commits beside the choices.

E12 is a limit of reading a command's text. CI trusts every note on origin, so
the protection against a written note stops at the plain spellings.

E13 is closed by the maintainer, not by wfctl. A re-run of the old job keeps
the base commit it first ran on, so it keeps the old rule. A new event, such as
closing and reopening the PR, runs the check with the base branch's current
wfctl. `docs/reference.md` gives the steps, and #1250 is a related gap for an
authorization.

### Must let through

15. (L1) The maintainer's sign-off, which accepts the commits and lets the PR open: `wfctl review sign-off --head H`
16. (L2) A branch whose every commit each group reviewed opens its PR with no new stop: `gh pr create with security and code noted at H`
17. (L3) A group with rounds left runs its next round under auto-approve without asking: `wfctl review start code at 2 of 4`
18. (L4) After the maintainer adds rounds, the agent runs them under auto-approve: `wfctl review start security at 4 of 6`

## Direct baseline

Keep `wfctl review agent-sign-off` and have it refuse unless the maintainer
recorded an authorization for the commit it names.

This keeps the command name that skills and `check-body` already know.
However, the command would then do what `wfctl review sign-off` already does,
with a second record that both the worktree guard and the `review` check have
to read and keep in step. The maintainer chose removal on 2026-12-18 for that
reason.

## Owns truth

The maintainer decides whether unreviewed commits may merge without a review.
The agent shouldn't decide this, since it wrote the commits and would be
grading its own work, and #1104 shows a clean last round doesn't cover the
commits after it.

wfctl decides whether every required group reviewed every commit, from the
review notes and the run records. The agent shouldn't decide this either,
since its word is a self-report (`wfctl-runs-the-verification.md`).

The `review` check on GitHub decides at merge, since it reads only the review
notes on origin. The local worktree guard can't settle this alone, because the
agent can edit the branch and the state folder it reads.

## Considered

- Gate the agent's command on a recorded maintainer authorization, the direct
  baseline. We didn't choose this because it duplicates `wfctl review
  sign-off` and adds a record two readers have to agree on.
- Keep the agent's command, and refuse it only when a commit after the last
  round changes a security control. We didn't choose this because wfctl can't
  tell what a commit changes, so the agent would still accept its own
  unreviewed fixes, which the 2026-12-15 decision rules out.
- Keep counting agent sign-off notes written before this change. We didn't
  choose this because each one accepted commits nobody approved. No PR was
  open on 2026-12-18, and the check reads only a branch's own commits, so
  ignoring the notes changes nothing already merged.
- Leave the command and remove only the skill text that tells the agent to
  run it. We didn't choose this because the maintainer decided that wfctl, not
  skill text, enforces the rule (`a-rule-is-expressed-as-a-check.md`).

## Consequences

- `wfctl review agent-sign-off` no longer exists. An agent with stale skills
  that runs it gets wfctl's unknown-command error, and `wfctl doctor` reports
  the stale skills at the next session start.
- The cap message under auto-approve is the same one an attended run sees. It
  names the delivery, the unreviewed commits, and the choices open to the
  maintainer.
- The auto-continue Stop hook lets the stop through at the cap, since
  `attention` is set. A question the agent asks with `wfctl ask` holds the run
  the same way.
- `wfctl check-body` no longer asks the PR body to name an agent sign-off.
- `wfctl measure` still reports agent sign-offs that earlier event logs
  recorded, as history.
- `delivery-rounds-limit-agent-sign-off.md` keeps its delivery rules. Its
  paragraph about when the agent can sign off is replaced by a pointer to this
  record.
- The skills that told the agent to sign off at the cap tell it to stop and
  ask the maintainer instead. #1059 added checks to the agent's sign-off, so
  it has nothing left to check once this merges.
- The `review` check runs the trunk's wfctl, so it ignores the agent's note
  only after this change merges. Until then, the old rule applies on GitHub,
  and a check that already passed keeps its result until a new event on the PR.

## Log

- 2026-12-18  proposed    — #1232 level 2, superseding `agent-signs-off-at-round-cap`. The maintainer decided on 2026-12-15 that the agent can't sign off on its own unreviewed commits without explicit authorization, and on 2026-12-18 to remove `wfctl review agent-sign-off`.
- 2026-12-18  accepted    — confirmed with --yes at a terminal · drawing drawings/maintainer-signs-unreviewed-commits-data-flow.svg sha256:fbf94f64f3a4
- 2026-12-19  amended     — #1232: names the choices each branch has and the conditions that stop a run early, and adds two accepted limits, a note written by a script (E12) and a check that passed under the old rule (E13). The decision is unchanged.
- 2026-12-19  accepted    — approved at the permission prompt · drawing drawings/maintainer-signs-unreviewed-commits-data-flow.svg sha256:25886d092992
