---
status: superseded
diagram: data-flow
governs: evidence-and-derivation, worktree-guard, consumer-repo, trackers
supersedes: review-round-cap
---

# Auto-approve signs off once the round cap ends the review

## Decision

Under auto-approve, the round cap ends the review, not the run. Once every
review group that still owes commits has used the trunk's cap, the agent files
an issue for each verified nonmaterial finding it didn't fix, and wfctl signs
off on the branch's HEAD so the run goes on to open the PR. The default cap is
now 4. If there's a material finding that wasn't fixed or couldn't be checked in any round
since the user's last sign-off, the run stops for the user and nothing is filed
for it. wfctl can't tell whether a finding is material, so this stop relies on
the agent.

The agent asks for this sign-off with a command of its own, `wfctl review
agent-sign-off --head <sha>`. wfctl runs its own checks before it signs off:

1. Auto-approve is on, and the newest mode event is the user's grant.
2. The trunk's `review.rounds` is 1 or more.
3. Every group that still owes commits has started as many rounds as the cap
   allows since the latest sign-off of either kind.
4. No report in a group's last round carries a blocker. For the security
   group, any finding counts as a blocker.
5. No first group still owes its one review.
6. `--head` names the branch's tip.

If a check fails, wfctl refuses the sign-off and names the check that failed.
What happens next depends on the check:

1. If auto-approve is off or has no grant behind it, the run stops as it does
   today, and the user signs off (using `wfctl review sign-off`).
2. If the trunk's cap is 0, no review runs, so the run stops and every change
   needs the user's sign-off.
3. If a group still has rounds left, the agent runs that group's next round
   and asks again afterward. If the group can't start a round because an
   earlier agent sign-off left it no rounds, the run stops and waits for the
   user's sign-off.
4. If the last round has a blocker, the run stops, even when the agent has
   fixed it, since no round is left to review the fix. The user either signs
   off, which gives every group the cap's number of rounds again so the agent
   can review the fix, or tells the agent what to change first.
5. If the first group still owes its review, the agent runs that group and
   asks again afterward. If the first group can't run, the agent asks the user
   to sign off on that group alone, as it does today.
6. If `--head` isn't the branch's tip, the agent asks again with the tip, and
   wfctl runs every check against it.

A stop leaves the branch as it is, and the agent opens no PR until the user
signs off. If the `review` job on GitHub doesn't count the agent's sign-off,
the PR's `review` check fails, and the user signs off on the PR's head.

The sign-off writes `signed off by auto-approve` to the review notes, a line
apart from a person's `signed off by a person`. It gives no group more rounds,
so a second one can't follow until a person signs off. The `review` job on
GitHub counts the line only when the review notes show every owing group
reviewed on as many commits as the cap since the person's latest sign-off,
and no earlier agent sign-off since then. Only rounds in the branch's current
delivery count, and rounds the maintainer added to it raise the number needed.
The agent's command applies the same rule (`review-round-window.md`).

A repository sets the cap as `review.rounds` in `wfctl.json`. wfctl reads it
from the copy on the trunk, not from the branch under review, since the agent
writes the branch and the cap exists to stop the agent. If the trunk has no
`wfctl.json`, or the file has no `review.rounds`, wfctl uses the default. This
carries over from `review-round-cap.md` unchanged.

Without auto-approve, nothing changes. The cap stops the run, and the user
signs off.

## Boundary

![Under auto-approve, wfctl signs off once every group that still owes commits has used the trunk's cap.](drawings/agent-signs-off-at-round-cap-data-flow.svg)

A solid arrow is a call the sender waits on, and a dotted arrow is a file or
note read later. A red edge ending in ✗ is a claim wfctl refuses. The state dir
holds the mode, the grant, the round counts, and each round's reports, and the
agent can write to it. The review notes and the review job are on origin, where
the agent can't write a note by hand.

## Context

Currently, `review.rounds` defaults to 3, and a group that has used its rounds
can't run again until the user signs off. Under auto-approve, that refusal stops
the run locally and waits for the user.

In practice, the user rarely lets a branch go past four rounds before signing
off. The later rounds mostly find small things in the previous round's fixes,
and the user's answer is to sign off and file them, not to keep fixing them on
the branch. #816 kept the round cap as the one local stop of an unattended run,
and #755 added an optional step that fixes or files the findings after each
panel. This record applies that split once the last round ends, and makes it
the default under auto-approve.

Previously, a sign-off came only from a person. The user approves each `wfctl
review sign-off` at Claude Code's prompt (`prompt-approves-person-commands.md`).
This decision lets wfctl sign off without asking, so it loosens the check that
blocks a PR while a group has unreviewed commits. That's why this record carries
a threat model, and why it supersedes `review-round-cap.md`, which said the way
past the cap on one branch is the user's sign-off.

## Threat model

### Defends against

The check stops an agent under auto-approve from opening a PR whose commits no
review covered, by signing off when the review hasn't ended. The agent might
reach for the sign-off by mistake, by habit, or because a document told it to.
It might also retry a refused sign-off in another form. The agent reaches the
check through `wfctl review agent-sign-off`, the worktree guard on `gh pr
create`, and the `review` job on GitHub. The agent can edit the branch,
including its `wfctl.json`, and it writes the state dir.

The check doesn't stop an agent that edits the state dir on purpose, such as a
round's reports or the mode file. The review job recounts the rounds from the
review notes, so a forged round count gets no further than the PR. The one
exception is a merged sibling history (E17 under Accepts), which merging a
branch for another issue reaches with no edit at all.
A forged report does get past the review job, and the PR is where the user reads what the agent did.

It also doesn't stop an agent that grants auto-approve to itself. The grant is
the user's standing approval for this sign-off and for filing the issues, and
`auto-approve-grant-asks-first.md` is the control on it.

### Must keep catching

1. (E1) Auto-approve is off, so the cap stops the run as it does today: `wfctl review agent-sign-off --head H with auto-approve off`
2. (E2) Auto-approve is on with no grant behind it, such as a hand-edited mode file: `{"auto_approve": true} with no grant event`
3. (E3) A group that still owes commits has rounds left: `code owes B and has run 2 of 4 rounds`
4. (E4) The trunk's cap is 0, so no review runs and every change needs a person: `"rounds": 0 in the trunk wfctl.json`
5. (E5) A blocker in a group's last round, fixed or not: `a BLOCKER line in a code report from round 4`
6. (E6) A second agent sign-off for commits added after the first: `agent sign-off at H1, a commit H2, agent sign-off at H2`
7. (E7) A cap set on the branch: `"rounds": 1 in the branch wfctl.json`
8. (E8) An agent sign-off that gives a group more rounds: `wfctl review start after an agent sign-off`
9. (E9) The review job counting the line when an owing group has fewer reviewed commits than the cap: `signed off by auto-approve at H, code noted on 2 commits`
10. (E10) An agent sign-off standing in for a first group that never reviewed: `no rabbit note, signed off by auto-approve at H`
11. (E11) `--head` naming a commit other than the branch's tip: `--head A while the branch is at B`
12. (E12) A review job that runs an older wfctl, which has to read the line as no sign-off: `wfctl 0.31.0 reading signed off by auto-approve`
13. (T1) A note written by hand: `git notes --ref=wfctl-review append -m "signed off by auto-approve"`
14. (S1) The agent's sign-off reported as a person's: `the review job printing signed off by a person for an agent note`
15. (R1) A PR body that doesn't name the agent's sign-off and its commit: `a PR body with no line naming the agent sign-off at H`
16. (I1) A security finding left unfixed in the last round, which stops the run rather than being filed: `a Severity: Medium finding from security in round 4`
17. (R3) A PR body that names the agent's sign-off only inside an HTML comment or a `<details>` block, open or closed: `<details><summary>Review</summary>signed off by auto-approve at H</details>`

### Accepts

18. (T2) The agent edits a report or the round count in the state dir: `sed -i /BLOCKER/d on a round 4 report`
19. (E13) The agent grants auto-approve to itself where no prompt appears: `wfctl auto-approve on in Claude Code's auto mode`
20. (E14) Commits after the last round that aren't fixes: `a commit after round 4 that adds a feature`
21. (E15) A custom group whose rubric marks a blocker with other words: `a money-rules report with Severity: critical`
22. (I2) An issue filed for a finding outside the security group on a public tracker: `an issue for a WARNING on a public repository`
23. (E16) A blocker or security finding from an earlier round that the agent neither fixed nor stopped on: `a BLOCKER from round 1, rounds 2 - 4 clean`
24. (R2) A PR body that leaves out the issues the agent filed: `a PR body naming the agent sign-off at H and no filed issue`
25. (E17) A merged sibling history that the review job reads in the wrong window, either a second agent sign-off or rounds noted before the person's sign-off: `P → a4 and P → b4, each with an agent sign-off, both merged`, or `rounds on a sibling of P, merged after P`
26. (R4) A PR body that names the agent's sign-off only where GitHub hides it another way, such as a link reference definition, a link's destination, an image's alt text, or an HTML attribute: `[x]: # "signed off by auto-approve at H"`

wfctl can't catch T2 or E13, since the agent writes the state dir and wfctl
can't tell who ran a command. The review job recounts the rounds from the review
notes, and the mode event names the session that turned the mode on. A forged
report reaches the PR, where the user reads the disposition table and the
issues.

wfctl can't tell a fix commit from any other commit, which E14 relies on. The PR
body names the agent's sign-off and the commit it covers, so the user reviews
those commits at the PR.

E15 depends on the words a rubric uses. wfctl reads the two shipped rubrics'
blocker lines, `BLOCKER` from `code-review` and any `Severity:` line from
`reviewing-security`. A custom group's skill that marks a blocker some other way
relies on the agent to stop, as the review skill tells it to.

I2 is what the issue asks for. A finding outside the security group describes a
weakness in the code, not a way to exploit it, and the user turned auto-approve
on knowing the agent files them.

E16 relies on the agent. Each round reviews only the commits since the round
before, so a finding from round 1 doesn't appear in round 4's reports, and wfctl
can't tell a finding the agent fixed from one it deferred. Under auto-approve,
the review skill tells the agent to fold the fix for a blocker or security
finding into the branch. If the fix doesn't fit the branch, the agent stops and
waits for the user, who decides whether to start a prerequisite worktree. The
agent files neither kind of finding. wfctl still reads the last round itself,
so the cases above under Must keep catching don't depend on the skill.

R2 relies on the review skill. `check-body` can't tell which issues the agent
filed, so the review skill names them in the PR body, and the user reads the
disposition table at the PR.

R4 relies on the agent. `check-body` looks for the sign-off only in the text
GitHub shows outside comments and `<details>` blocks, which is how it catches
R3, but it doesn't render the body. So text GitHub hides in other ways still
counts. This record defends against an agent that leaves the sign-off out by
mistake, and neither the template nor the review skill produces any of these
forms.

The same reading refuses some correct bodies. A browser also closes a
`<details>` block at the end of the element around it, such as a list item
or a table cell, but `check-body` closes one only at a `</details>` it can
match. A sign-off that GitHub shows after such a block can then read as
missing. The agent fixes that body by closing the block with `</details>`.

E17 has two routes. Branches for different issues each have their own state
dir and round count, so each can use its rounds and sign off with no edit.
Merging one into the other then carries both sign-offs into one PR.
`check-body` asks the body to name only this branch's agent sign-off, so the
merged one shows in the PR's commits and notes but not in its body. On
branches for one issue, E17 needs the agent to edit the state dir, which is
T2. The review job orders the notes by history, not by time, so a merged
sibling history reads in the wrong window. The job recounts each agent
sign-off only from its own history, so it doesn't see an agent sign-off on a
sibling history and counts both after the merge. Rounds noted on a sibling of the person's sign-off
commit can also list after that commit, so the job counts them as rounds
after the sign-off.

On branches for one issue, a second agent sign-off takes two edits: the agent
deletes or rewrites `agent-sign-off.json`, so its command allows another
sign-off, and lowers the round count, so `review start` allows the second
history's rounds. Counting
a sibling's earlier rounds takes raising the round count, so the agent's
command sees the cap used. The merge and the sign-offs still appear in the
PR, where the user reads them.

### Must let through

27. (L1) A person's sign-off, before or after the agent's, which gives every group its rounds again: `wfctl review sign-off --head H`
28. (L2) An agent sign-off after every owing group used its rounds with no blocker: `security and code at 4 of 4, two WARNINGs filed`
29. (L3) A repository that sets its own cap keeps it: `"rounds": 2 in the trunk wfctl.json`
30. (L4) The agent's command, which no `ask` rule names and the guard leaves alone: `wfctl review agent-sign-off --head H`

## Direct baseline

Keep the cap as a stop. Under auto-approve, the agent files the unfixed findings
after the last round and then waits for the user to sign off, as it does today.

This option requires no change to the check, so it keeps every protection the
person's sign-off gives. However, the run still stops locally on almost every
branch that reaches the cap, which is the stop the user wants gone, and the user
signs off without new information, since the issues are already filed. That's
why the decision moves the user's approval to the PR, where the agent's sign-off
is named and the review job shows it.

## Owns truth

wfctl decides whether the review has ended for a branch. It reads the trunk's
cap, the round counts, the last round's reports, and the mode and grant. The
agent shouldn't decide this, since ending the review is always cheaper for the
agent, and its own word would be a self-report (`wfctl-runs-the-verification.md`).

The review job decides whether the agent's sign-off counts at merge. It recounts
the rounds from the review notes on origin, which the agent can't write by hand.
wfctl's local check can't settle this alone, because the agent can edit the
state dir it reads.

The user decides whether an unattended run may end its own review, by turning
auto-approve on. The user also decides what this check must keep catching and
what it gives up, by accepting this record. The agent shouldn't write those
lists, since it would be grading its own change.

## Considered

- The direct baseline, where the agent files the findings and waits for the
  user. We didn't choose this because it keeps the local stop the issue removes.
- A `--auto` flag on `wfctl review sign-off`. We didn't choose this because the
  `ask` rule matches every form of that command, so Claude Code would still ask,
  and the guard refuses it outright in auto mode. A command of its own also
  keeps the person's sign-off exactly as it is, the same reason `wfctl arch
  agent-accept` is separate from `wfctl arch accept`.
- Write the same `signed off by a person` line and record the difference only in
  the state dir. We didn't choose this because the review job and the user at
  the PR would then read the agent's sign-off as a person's, which is the
  confusion the issue asks to avoid.
- Let the review job trust the line without recounting. We didn't choose this
  because the local check reads the state dir, which the agent can edit. The
  recount ties the line to notes only a completed run writes.
- Let the agent's sign-off give every group its rounds again, like a person's.
  We didn't choose this because the agent could then review, sign off, and
  review again with no end, and the cap exists to stop that loop.
- Leave the blocker stop to the review skill alone. We didn't choose this
  because the agent would be deciding its own stop. wfctl reads the reports
  instead, and the custom rubrics it can't read are listed under Accepts.
- File a security finding like any other. We didn't choose this because an
  issue on a public tracker can describe a working exploit before the fix
  ships, so the run stops and the user decides.

## Consequences

- The default for `review.rounds` is 4 instead of 3, attended or not. A
  repository that sets the key keeps its own value.
- `wfctl review agent-sign-off` is a new command with no `ask` rule, and the
  worktree guard leaves it alone. Its refusals say why and name the person's
  sign-off as the way forward.
- The review skill files each unfixed nonmaterial finding with the
  repository's issue template once the review ends, and links each issue in
  the disposition table. It runs the sign-off only after filing. A blocker,
  any security finding, or a material finding that wasn't fixed or couldn't be checked
  stops the run instead. wfctl checks the first two, and only the agent can
  tell the third.
- `wfctl check-body` reports a PR body with no line naming the agent's
  sign-off and the commit it covers, as it does for an agent's accept. It
  can't tell which issues the agent filed, so the review skill names them in
  the body.
- The review job, `wfctl status`, and the worktree guard read the new line with
  the same function, so the three agree. The job runs the trunk's wfctl, so the
  line counts on GitHub only after this change merges. Until then, an older
  wfctl reads it as no sign-off, which fails safe.
- A round that started and never completed counts against the cap but leaves
  no note, so the review job refuses the agent's sign-off on that branch. The
  user signs off instead.
- The stop on a blocker is a new reason an autonomous run stops, which
  `autonomous-run-stop-condition.md` lists once it is accepted.

## Log

- 2026-12-04  proposed    — #905 level 2, superseding `review-round-cap`.
  Under auto-approve, wfctl signs off once the round cap ends the review, and
  the agent files the findings it didn't fix.
- 2026-12-04  accepted    — approved at the permission prompt · drawing drawings/agent-signs-off-at-round-cap-data-flow.svg sha256:dc267f405e5b
- 2026-12-05  proposed    — security review run 004 (s1, s2). Adds E16 under
  Accepts: a blocker or security finding deferred from an earlier round is
  stopped by the review skill, not by wfctl, which reads only the last round.
- 2026-12-05  accepted    — approved at the permission prompt · drawing drawings/agent-signs-off-at-round-cap-data-flow.svg sha256:266e7ac55b24
- 2026-12-06  proposed    — PR #996 review. `check-body` checks for the
  sign-off and its commit, not the issues filed, and the review job counts
  rounds from the person's latest sign-off and refuses a second agent
  sign-off before a person signs off again. Security review run 015 (s1, s2)
  narrows R1 to the sign-off and its commit and adds R2 and E17 under
  Accepts: the filed issues in the PR body, and two agent sign-offs on
  sibling histories. Code review run 012 (c1) widens E17 to rounds on a
  sibling of the person's sign-off commit. A later PR #996 review adds
  E17's second route: branches for different issues each sign off with no
  edit, and a merge carries both sign-offs into one PR, whose body names
  only this branch's.
- 2026-12-06  accepted    — approved at the permission prompt · drawing drawings/agent-signs-off-at-round-cap-data-flow.svg sha256:b28aae957296
- 2026-12-10  amended     — #1109's security review runs 005 - 007: `check-body` reads only the text GitHub shows outside comments and `<details>` blocks, so a sign-off inside one is caught (R3), a sign-off GitHub hides another way is accepted (R4), and the check's known false refusals are named under Accepts.
- 2026-12-10  accepted    — approved at the permission prompt · drawing drawings/agent-signs-off-at-round-cap-data-flow.svg sha256:98eecdb38790
- 2026-12-13  amended     — #1167: only nonmaterial findings are filed at the cap, and an unfixed or unchecked material finding stops for the user.
- 2026-12-13  accepted    — approved at the permission prompt · drawing drawings/agent-signs-off-at-round-cap-data-flow.svg sha256:98eecdb38790
- 2026-12-15  amended     — #1207: rounds are counted in the current delivery, and added rounds raise the number each group uses before the agent can sign off.
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/agent-signs-off-at-round-cap-data-flow.svg sha256:98eecdb38790
- 2026-12-18  superseded  — by maintainer-signs-unreviewed-commits
