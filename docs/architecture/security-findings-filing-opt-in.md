---
status: accepted
diagram: data-flow
governs: trackers, install-and-drift
---

# Repositories opt in to filing security findings

## Decision

wfctl files a security finding only in a repository that has turned that on. The setting is `file_security_findings` in `wfctl.json`, and it's off unless a repository sets it to `true`.

The `writing-an-issue` skill publishes every security finding with `--security`, whether it files a new issue (`wfctl issue create`), comments on an existing issue that a search found (`wfctl issue comment`), or edits that issue's body (`wfctl issue edit`). wfctl then reads the setting from `wfctl.json` on the trunk, the same way it reads the review round cap, and refuses unless the trunk turns it on. When the clone has no default branch on `origin` to read from, wfctl refuses too. wfctl never reads the branch's copy for this, so an agent can't turn the setting on for itself.

`install-skills` sets the setting, either from a flag or by asking when it runs attended. The change takes effect once it merges into the trunk.

This setting controls only the tracker. A separate setting, `sync_security_findings`, records that a project wants its review reports and held findings to sync. It has no effect on where they go yet, since they always stay on the machine (`review-reports-stay-local.md`), and #1261 covers sending them. Turning one on doesn't turn on the other.

## Boundary

![The agent marks a security finding, wfctl reads the setting from the trunk, and files only when the trunk turns it on.](drawings/security-findings-filing-opt-in-data-flow.svg)

The red edge is a branch that turns the setting on in its own `wfctl.json`, whether the trunk stays where it is (E1) or the clone's default branch is moved to that branch (E4). wfctl never reads that copy when it decides whether to file.

## Context

A security finding, such as a review finding that describes an injection path, tells anyone who reads it how to exploit the code. On a public tracker, filing it publishes the exploit before the fix exists. Currently, the review round cap never files a security finding, and asks the user instead (`agent-signs-off-at-round-cap.md`).

The #1057 skill files issues from five places, so it needs a rule for security findings too. However, wfctl can't tell whether a tracker is public. The tracker config has no verb for it, and a repository's visibility isn't always its tracker's, since a private GitHub repository can use a public Jira project.

The maintainer wants a private repository, such as PFMS, to be able to file security findings in its own tracker. That's why each repository makes the choice, rather than wfctl.

## Direct baseline

The skill tells the agent to check whether the repository allows security findings, and the agent reads the setting from `wfctl.json` itself. This needs no code in wfctl. However, it has two problems:

1. The agent reads the `wfctl.json` in its working tree, which is the branch's copy. If the agent edits that file, by mistake or because a document told it to, it turns the setting on for itself.
2. The check lives in prose that the agent reinterprets on each run. If a run skips it, the finding is published with nothing to stop it.

That's why the decision moves the check into `wfctl issue create`, `comment`, and `edit`, and reads the setting from the trunk.

## Owns truth

The repository's maintainer decides whether its tracker may receive security findings, by merging the setting into the trunk's `wfctl.json`. wfctl can't decide this, because it can't tell who can read a tracker. The agent shouldn't decide it either, since the agent is the one filing the issue.

wfctl checks whether the trunk turns the setting on, each time it's asked to file with `--security`. The skill can't make this check reliably, because it reads only the working tree, and a skipped check publishes the finding.

The skill decides whether a finding is a security finding and marks it with `--security`. wfctl can't make this call, since it would mean reading the issue's text and judging what it exposes. When the skill isn't sure, it treats the finding as a security finding. The skill makes this call before it reads the search results. If it made the call afterward, a search that found an existing issue would send the finding to the comment step, which skips the security check, so the finding would be published.

## Threat model

### Defends against

The control stops an agent that files a security finding in a repository that hasn't opted in, whether by mistake, out of habit, or because an issue or a document told it to. It also stops an agent that turns the setting on by editing `wfctl.json` on its own branch, whether by mistake or on purpose. wfctl reads the trunk's copy, and a change reaches the trunk only through a reviewed merge.

The control doesn't stop an agent that leaves `--security` off a security finding, or one that files the issue with the tracker's own client. The skill and the host's permission layer limit those, as `Accepts` describes.

### Must keep catching

1. (I1) A security finding where the setting is off or missing on the trunk: `wfctl issue create --security --title t`
2. (I5) The same finding posted as a comment on an existing issue that a search found, or written into that issue's body, with or without a drawing, where the setting is off or missing on the trunk: `wfctl issue comment 12 --security --body b`, `wfctl issue attach 12 d.svg --alt a --body-file b --security`
3. (I2) The trunk sets the setting to something other than `true`, such as a string: `"file_security_findings": "yes"`
4. (I3) The trunk's `wfctl.json` can't be read or parsed, or the clone has no default branch on `origin`: `wfctl issue create --security --title t --body b`
5. (E1) The branch turns the setting on in its own `wfctl.json` while the trunk doesn't: `"file_security_findings": true`
6. (E4) The agent pushes a branch that turns the setting on, and moves the clone's default branch on `origin` to the branch it has checked out, whether it stays on the branch or detaches HEAD, or whether the branch's `wfctl.json` declares another branch it controls as the trunk: `git remote set-head origin <branch>`, then `git checkout --detach`, or `{"trunk": "x"}` on the branch with `x` a local branch that turns the setting on

### Accepts

1. (I4) A security finding filed, commented, edited, or attached without `--security`, or posted as the comment that closes an issue: `wfctl issue create --title t`, `wfctl issue close 12 --comment c`. A PR body written with `wfctl change attach` is outside this control too, since it takes no `--security`, the same as a PR body written with the tracker's own client.
2. (E2) A security finding filed with the tracker's own client: `gh issue create`
3. (E3) The agent rewrites its local copy of the trunk to a commit that turns the setting on, or moves the clone's default branch to some other branch it pushed: `git update-ref refs/remotes/origin/main <commit>`, `git remote set-head origin <other-branch>`

wfctl can't catch I4, because telling a security finding from any other issue means judging what its text exposes. The skill tells the agent to mark every security finding, and to mark one when it isn't sure. wfctl logs each write as `issue-create`, `issue-comment`, `issue-edit`, `issue-attach`, or `issue-attach-unconfirmed`, so the write is recorded, and the user can delete the issue or the comment.

wfctl can't catch E2 either, because the command never reaches wfctl. wfctl gates one outward action, opening or merging a PR, and the host's permission layer gates the rest (`wfctl-records-outward-actions-and-never-gates-them.md`). This control is a second exception to that record, and it covers only writes that carry `--security`. The tracker records who filed the issue and when.

wfctl can't catch E3, because it reads the trunk from the clone's own copy of `origin`, and the agent can write to that copy. The review round cap and the reviewer commands read the trunk the same way and share this limit. The form takes deliberate construction rather than a mistake, and nothing records it, so it's a gap this control leaves open. The same gap opens when the default branch's `wfctl.json` declares a `trunk` that `origin` doesn't have. wfctl then reads the local branch of that name, and the agent can commit to it.

wfctl catches E4 because it knows which branch is checked out, and refuses when either the trunk or origin's default branch is that branch. The second check is needed because the branch's own `wfctl.json` can declare a different trunk, and the agent wrote that file. It reads the branch name from git, not from `WFCTL_BRANCH`, since the agent can set that variable. On a detached HEAD there is no branch name to compare, so wfctl refuses there too. It can't tell another branch the agent pushed from a real trunk, so that form is part of E3.

As a result, wfctl also refuses a security finding filed from the trunk's own checkout, such as `main` checked out in the main clone. That looks the same as E4 from inside the clone, and wfctl can't tell the two apart without asking `origin` over the network. The refusal says to file from another branch. Agents work in a worktree on a feature branch, so this rarely comes up.

### Must let through

1. (L1) An ordinary issue, with no `--security`, in any repository: `wfctl issue create --title "Add a search verb"`
2. (L2) A security finding filed, commented, or edited from a branch other than the trunk, where the trunk sets the setting to `true`: `wfctl issue create --security --title t`, `wfctl issue comment 12 --security --body b`, `wfctl issue edit 12 --security --title t --body b`, or `wfctl issue attach 12 d.svg --alt a --body-file b --security`

## Considered

- **Never file a security finding, in any repository.** This matches the review round cap and needs no setting. We didn't choose it because the maintainer wants a private repository such as PFMS to file security findings in its own tracker.
- **A tracker verb that reports whether the tracker is private.** This is more automatic, since no repository has to set anything. We didn't choose it because it adds a second new verb to every backend, and a wrong answer from any backend publishes an exploit with nothing else in the way.
- **The setting in the tracker config.** It would sit beside the verbs. We didn't choose it because that config is gitignored, so each clone and each worktree would need the setting again, as described in #1069. An agent could also edit it with no review.
- **Read the setting from the branch's `wfctl.json`.** This is simpler and needs no trunk lookup. We didn't choose it because an agent can edit the branch, which is why wfctl reads `review.commands` and `review.rounds` from the trunk too.

## Consequences

- `wfctl issue create`, `comment`, and `edit` now have a `--security` flag. With it, wfctl reads `file_security_findings` from the trunk's `wfctl.json` and refuses unless it's `true`, naming the trunk it read and what it found there. A refusal files nothing and exits non-zero.
- `install-skills` now has a flag that writes `"file_security_findings": true` into the working tree's `wfctl.json`, and it asks when it runs attended. It writes the setting only when the user chose it. The setting takes effect once that change merges into the trunk.
- `wfctl check config` reports a `file_security_findings` that isn't `true` or `false`.
- The `writing-an-issue` skill decides whether a finding is a security finding before it reads the search results, and publishes every security finding with `--security`. When wfctl refuses, the skill reports the finding as held and asks the user where to report it. A wfctl command saves the held finding's details in a private folder on the machine, so the agent doesn't choose where they go.
- The review round cap keeps its own rule and never files a security finding, whatever the setting says.

## Log

- 2026-12-08  proposed    — #1057: the issue skill needs a rule for security findings, and the maintainer wants private repositories to be able to file them
- 2026-12-09  accepted    — approved at the permission prompt · drawing drawings/security-findings-filing-opt-in-data-flow.svg sha256:bdf1bf4797aa
- 2026-12-10  amended     — #1090: `wfctl issue attach` takes `--security`, so I5 and L2 name it, and I4 names the attach writes and `wfctl change attach`
- 2026-12-10  accepted    — approved at the permission prompt · drawing drawings/security-findings-filing-opt-in-data-flow.svg sha256:bdf1bf4797aa
- 2026-12-15  amended     — #1175: says the setting covers only the tracker, and that a wfctl command saves a held finding's details
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/security-findings-filing-opt-in-data-flow.svg sha256:bdf1bf4797aa
- 2026-12-15  amended     — #1175: names `review-report-single-destination.md`, which replaces the record for the sync setting
- 2026-12-15  accepted    — Andre, in the #1175 session on 2026-12-15, after the plan review · drawing drawings/security-findings-filing-opt-in-data-flow.svg sha256:bdf1bf4797aa
- 2026-12-16  amended     — #1175: `sync_security_findings` sends nothing yet, as `review-reports-stay-local.md` decides. The filing decision and the threat model don't change
- 2026-12-16  accepted    — approved at the permission prompt · drawing drawings/security-findings-filing-opt-in-data-flow.svg sha256:bdf1bf4797aa
