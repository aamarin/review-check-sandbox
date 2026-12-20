---
status: accepted
diagram: sequence
governs: evidence-and-derivation, consumer-repo
---

# A PR merges only on a review judged by `main`'s current rules

## Decision

The `main` ruleset requires a PR's branch to be up to date with `main` before it
merges, and the `review` job fails when the rules that judged a PR are older than
the newest `main` commit the PR contains. The review job checks out `main` by name
for the code it runs, and it fails a stacked PR until the PR targets `main`.
Together they mean a passing `review` check on a mergeable PR was judged by
`main` as it is at the moment of the merge. GitHub enforces the up-to-date rule,
the review job enforces the rest, and no workflow or credential is added to
re-check open PRs.

## Boundary

```mermaid
sequenceDiagram
    participant M as maintainer
    participant G as GitHub ruleset
    participant B as PR branch
    participant R as review job (main's wfctl)
    Note over B,R: the review check passed at head H, judged by the rules at main M1
    M->>G: merge another PR, so main moves from M1 to M2
    M->>G: merge this PR at H
    G--xM: refused, since H doesn't contain M2 (branch out of date)
    M->>B: Update branch, a merge of main M2 into the PR
    B->>R: synchronize event for the new head H2
    R->>R: check out main by name, then compare its commit with the newest main commit in H2
    alt the PR's base isn't main (a stacked PR)
        R--xG: review fails until the PR targets main, and a re-run keeps that base
    else rules commit older than the newest main commit in H2
        R--xG: review fails, since the rules are obsolete
    else rules commit is main M2 or newer
        R->>G: review result under main's current rules
    end
    M->>G: merge this PR at H2, allowed only while H2 contains main's newest commit and review passed at H2
```

The refused merge is the step that fails. GitHub refuses it at the moment of the
merge, so no pass recorded before `main` moved can satisfy the required check.
The first branch of the `alt` block fails every run on a stacked PR, so a pass
can't be recorded while the PR targets its parent. The second branch is the
fail-safe in the review job. It fails a run whose rules commit lags the `main`
the PR contains, even when that rules commit is itself an ancestor of the PR's
head.

## Context

The `review` job runs on `pull_request_target`, so GitHub runs it from `main`'s
copy of the workflow with `main`'s wfctl. A PR can't weaken its own check that
way. However, a check result stays on the PR's head commit after `main` changes.
When a change to how the review is judged merges, such as #1309 making an agent's
sign-off no longer enough, every open PR keeps the pass it got under the old
rules. GitHub runs the job again only when something happens on the PR, and
re-running an old run reuses that run's commit of `main`. This means a person
could merge a PR the new rules would refuse.

The decision rests on these documented GitHub guarantees:

1. "The topic branch must be up to date with the base branch before merging,"
   when the ruleset's `strict_required_status_checks_policy` is on (*About
   protected branches*, docs.github.com).
2. Required checks must pass on the latest commit SHA, and checks from earlier
   commits don't satisfy the requirement (*Troubleshooting required status
   checks*).
3. A `pull_request_target` run uses "Last commit on default branch" as
   `GITHUB_SHA` and "runs in the context of the default branch of the base
   repository" (*Events that trigger workflows*).
4. A re-run uses "the same `GITHUB_SHA` (commit SHA) and `GITHUB_REF` (git ref) of
   the original event" (*Re-running workflows and jobs*).
5. GitHub's merge method adds the head branch's commits to the base branch in a
   new merge commit (*About merge methods on GitHub*).

The ruleset adds the last link. It requires a PR for every change to `main`,
allows merge commits as the only merge method, refuses force pushes, and has no
bypass, which the live ruleset read back on 2026-12-19 as `current_user_can_bypass:
never`. So a commit made locally, such as a merge of `main` into a branch, can
reach `main` only as part of a PR that GitHub merges, and `main`'s newest commit
is always a merge commit that didn't exist before the merge.

As a result, any event on a mergeable head H happened after H was pushed, and H
contains `main`'s newest commit, so every `review` run on H, re-runs included,
was judged by `main` at that commit or later. A later commit is impossible while
H is still mergeable. The one link GitHub doesn't document is when it reads
`GITHUB_SHA` for the event. The fail-safe closes that gap with a check the review
job runs itself instead of a timing assumption.

A stacked PR breaks that chain. On github.com, a `pull_request_target` run
records `main`'s last commit as `GITHUB_SHA` whatever the PR's base, while GitHub
Enterprise Server before 3.20 records the base branch's (*Events that trigger
workflows*). Either way, a re-run keeps both `GITHUB_SHA` and the event's base.
Previously, the check
gave a stacked PR no freshness verdict and passed it once its reviews were in.
If a person then changed the base to `main` by hand while `main` hadn't moved,
the head was still up to date, and a re-run of the old run passed again under
the parent's base. This means the PR could merge on a review judged against its
parent. That's why the review job now names `main` for its checkout, and a run
whose base isn't `main` fails. A re-run of that run keeps the parent as its base,
so it fails the same way, even when the head is unchanged. Changing the base to
`main` fires the `edited` event, which starts a new run under `main`'s current
rules.

## Threat model

### Defends against

The control stops a PR from merging on a `review` pass judged by rules older than
`main`'s current ones. The PR reaches the merge through a maintainer who merges by
habit, through an agent that pushes or re-runs a check, or through GitHub
retargeting a stacked PR. The paths are a pass recorded before a rule change
merged, a re-run of an old run, a run whose rules lag the `main` the PR contains,
a stacked PR retargeted to `main`, a stacked PR's pass re-run after its base
changed by hand, and a second PR merging between a pass and its merge.

The control doesn't stop a repository admin who turns the up-to-date rule off or
edits the ruleset on GitHub, which threat T14 in `THREAT_MODEL.md` covers by the
read-back commands. It also doesn't cover a change to the evidence under the same
rules, such as a sign-off added after a failing run, which #1250 covers.

### Must keep catching

1. (E1) A PR whose pass was recorded before a rule change merged to `main`: `review passed at H under main M1, main moves to M2, merge H`
2. (E2) A re-run of a run from before the rule change: `gh run rerun on a review run judged at main M1 after main moves to M2`
3. (E3) A run whose rules commit is an ancestor of the newest `main` commit in the head: `rules at main M1, head H contains main M2, M1 an ancestor of M2`
4. (E4) A stacked PR that GitHub retargets to `main` after its parent merges: `base changed from the parent branch to main, head without the parent's merge commit`
5. (E5) A second PR merged while the first PR's pass stands: `P1 and P2 pass at main M1, merge P1, then merge P2`
6. (E6) A merge commit made locally and pushed to `main`: `git push origin HEAD:main`
7. (E7) A rules commit the PR's checkout doesn't have: `wfctl check reviews --rules-commit naming an unknown commit`
8. (E8) A run cancelled by a newer run, or still running: `review cancelled by concurrency`
9. (E12) A stacked PR judged while its base is its parent branch, with every commit reviewed: `base 1232-parent, every commit reviewed`
10. (E13) A re-run of a stacked PR's run after its base changed to `main` by hand, with the head unchanged and `main` unmoved: `gh run rerun on a run whose event base is 1232-parent`

### Accepts

11. (E9) A ruleset on GitHub with the up-to-date rule turned off or drifted from `main.json`: `PUT the ruleset with strict_required_status_checks_policy false`
12. (E10) Two runs on one head under the same rules with different evidence, which GitHub resolves by a rule it doesn't document: `review fails before a sign-off note and passes after it`
13. (D1) A run GitHub delays or never starts: `a synchronize event with no review run yet`
14. (E11) A re-run on a mergeable head that uses a workflow file from before the fail-safe merged: `gh run rerun after the fail-safe lands, on a run whose GITHUB_SHA predates it`
15. (E14) A re-run of a stacked PR's run from before this rule merged, after its base changed to `main` by hand: `gh run rerun on a pre-rollout run whose event base is a parent branch`
16. (E15) A stacked PR on a host that runs the base branch's copy of the workflow, where the parent's `review.yml` is older than this rule or edited: `GitHub Enterprise Server 3.19, base 1232-parent`

E9 needs a repository admin, and the read-back commands in AGENTS.md show the
live ruleset. E10 is the case #1250 covers, and both runs use `main`'s current
rules. D1 leaves the required check pending, so the PR can't merge until a run
completes. E11 needs GitHub to read `GITHUB_SHA` before the event that started
the run, and the up-to-date rule still keeps the PR from merging on a pass
recorded before `main` moved. E14 runs the workflow and wfctl from before this
rule, so nothing in this change can fail it. The up-to-date rule stops it, as it
stops E11. The merge that ships this rule adds a `main` commit that no head from
before it contains, so a PR with a run from before the rollout can't merge until
its branch is updated. The update gives the PR a new head, and the old run's
pass stays on the old head. This holds only while the ruleset keeps the
up-to-date rule, which is E9. E15 runs the parent's workflow and wfctl, so
nothing on `main` can fail it, the same as a PR that adds its own job named
`review`. This repository is on github.com, where the run uses `main`'s copy. On 2026-12-20, no open PR targeted a branch other
than `main`, and the repository's only stacked PR, #417, merged on 2026-09-18.

### Must let through

17. (L1) A PR updated by a clean merge of `main` after its reviews: `Update branch, then merge, with no new review round`
18. (L2) A run whose rules commit is the newest `main` commit in the head: `rules at main M2, head contains M2`
19. (L3) A run whose rules commit is newer than the `main` the head contains: `rules at main M2, head contains M1`
20. (L4) A stacked branch checked without the CI options, against its parent: `wfctl check reviews --base 1232-parent`
21. (L5) A stacked PR's other checks, the import check in the `review` job included: `test, lint, and wheel on a PR whose base is 1232-parent`
22. (L6) A stacked PR checked again once its base is `main`: `base changed from 1232-parent to main, a new run on the same head`

## Direct baseline

Keep the ruleset as it is, with `strict_required_status_checks_policy` off, and
keep the temporary procedure #1309 adds to `docs/reference.md`. After each change
to the review rules, the maintainer closes and reopens every open PR, checks the
base commit in each new run's log, and doesn't re-run an old run. That needs no
code, but it depends on the maintainer remembering every open PR after every rule
change, and a missed PR merges on the old pass with nothing to show it.

## Owns truth

GitHub decides whether the PR contains `main`'s newest commit when the merge
happens. The review job can't, because it runs before the merge, and the next
merge to `main` can outdate any result it posts.

The review job, running `main`'s wfctl, decides whether the rules that judged the
PR's head are at least as new as the `main` that head contains. GitHub can't,
because a check result doesn't record which commit's rules produced it.

## Considered

- A workflow on `main` that re-checks every open PR when `main` changes and posts
  a new `review` result on each — We didn't choose this because it runs after the
  merge that changed the rules, so a stale pass stands until the re-check
  finishes, and another PR can merge in that time. GitHub doesn't document which
  of several same-name check runs on a commit decides a required check, and it
  warns that a check run a workflow creates through the API can attach to an
  older check suite and not count. GitHub also documents no start time for a
  workflow, and in 2026 two incidents delayed runs by more than 5 minutes. A
  required merge gate shouldn't rest on behavior GitHub can change without
  notice.
- Record which wfctl judged a PR and fail when it isn't `main`'s current one —
  This works only when a run happens, so a pass nobody re-runs stays green. Under
  the up-to-date rule it becomes the fail-safe in this decision.
- GitHub's merge queue — It is offered only for repositories that an organization
  owns, and this repository belongs to a personal account.
- The up-to-date rule plus a workflow that updates every open PR's branch after
  each merge — Events the workflow's built-in token causes start no workflow runs,
  so the updates would need a personal access token or a GitHub App token with
  write access. The gate's correctness doesn't depend on it. Updating every PR
  after every merge also multiplies CI runs and collides with agents pushing to
  those branches.
- The up-to-date rule turned on only while a rule change rolls out — This is the
  same manual step as closing and reopening each PR, and a forgotten toggle
  leaves the gap open.
- The up-to-date rule without the fail-safe — This relies on when GitHub reads
  `GITHUB_SHA` for an event, which the docs don't state. The fail-safe costs one
  git comparison and fails closed.

## Consequences

1. Every PR has to contain `main`'s newest commit before it merges. After any
   merge to `main`, the next PR is updated by merging `main` into its branch,
   which runs CI again, about 17 minutes per test job. Merges happen one at a
   time. The maintainer accepted this cost on 2026-12-19.
2. A clean merge of `main` into a PR needs no new review round, since the review
   range drops a merge git would make on its own, and existing reviews and
   sign-offs still cover the commits below it. A merge with a conflict resolution
   is reviewed by every group.
3. Rebasing an open PR moves its commits to new SHAs, and the review notes stay
   on the old ones, so every group reviews the whole branch again. Open PRs are
   updated by merge, not rebase.
4. After a GitHub-side update, an agent's local branch is behind its remote, so
   the agent pulls before its next push instead of force-pushing over the update.
5. The ruleset change is applied by the maintainer, as every ruleset change is.
6. This does nothing for #1250, where `main`'s rules stay the same and the user
   authorizes more review.
7. A stacked PR's `review` check fails until its base is `main`. Its other checks
   run as usual, and the failure lists the commits no review covers, so a stack
   can still be developed and reviewed. The ruleset covers only `main`, so a
   child still merges into its parent. After the parent merges, the author
   changes the child's base to `main`, since GitHub does that only when the
   parent's branch is deleted and this repository keeps merged branches. A run from before this rule can still
   pass a stacked PR on a re-run, and the up-to-date rule is what keeps that
   pass from reaching `main` (E14).

## Log

- 2026-12-19  proposed    — #1318: a passing review check outlived a change to its rules on `main`
- 2026-12-19  accepted    — approved at the permission prompt
- 2026-12-20  amended     — #1318: a stacked PR fails until it targets `main`, and the review job checks out `main` by name
