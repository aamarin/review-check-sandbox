---
status: proposed
governs: evidence-and-derivation, consumer-repo
---

# The rules-freshness check runs in `wfctl check reviews`, not in a shell step

## Context

`review-judged-by-current-rules` adds a fail-safe to the `review` job. The job
fails when the commit whose rules judged the PR is older than the newest `main`
commit the PR's head contains. The comparison is two git calls, so it could live
in `review.yml` as a shell step or in `wfctl check reviews`, which the job
already runs. The pressure is that the check must be testable against real
histories, including the case where the rules commit is an ancestor of the head,
and it must fail closed on every git error. Nothing runs `review.yml` in a PR, so
a shell step is tested only by reading its text (`tests/test_review_workflow.py`).

## Verified

- `review.yml` checks out the PR's base branch into `trusted/`, which is `main`
  for most PRs and the parent branch for a stacked PR, since
  `pull_request_target` runs on the base. It checks out the PR's head into `pr/` with
  `fetch-depth: 0`, and runs `trusted/.venv/bin/wfctl check reviews --base
  "$BASE_REF"` from `pr/`.
- The `pr/` checkout fetches every branch of `origin`. Run 50534481920's log shows
  `* [new branch] 1232-maintainer-signs-unreviewed -> origin/1232-maintainer-signs-unreviewed`
  in that step, so `origin/main` is present there.
- The trusted checkout logs `main`'s commit with `git log -1 --format=%H` (769d2afd
  in run 50534481920), and nothing in the check's own output names it.
- `--base` is the PR's base branch, which is the parent branch for a stacked PR,
  so a merge base taken with `origin/$BASE_REF` isn't a `main` commit there.
  `trunk_refs` uses only `origin/<trunk>` when `--base` is given
  (`wfctl/_review.py:566`).
- `tests/test_review_workflow.py` and `tests/test_ruleset.py` check the workflow
  and the ruleset file by reading them.

## Assumed

- Every `main` commit the head contains is reachable from `origin/<default
  branch>` in the `pr/` checkout. This would be false if the checkout stopped
  fetching every branch. The check then fails closed, since it can't find the
  rules commit or a merge base.
- GitHub's merge method keeps `main` a chain of merge commits, so the merge base of
  the head and `origin/main` is the newest `main` commit the head contains. A
  squash or rebase merge would still create new commits, so the comparison still
  holds.

## Direct baseline

A shell step in `review.yml`, after the notes fetch:

```sh
newest=$(git -C pr merge-base HEAD "origin/$DEFAULT")
git -C pr merge-base --is-ancestor "$newest" "$(git -C trusted rev-parse HEAD)"
```

It adds no option to wfctl. Its error handling depends on `set -e` and on which
exit codes `merge-base` returns, and the suite can check only that the text is
there.

## Decision

`wfctl check reviews` takes two new options from the workflow: the commit whose
rules are running, and the default branch. It finds the newest default-branch
commits in the head with `git merge-base --all`, since a head carrying a branch
`main` has since merged can have two. It fails, naming the rules commit and a
commit it lacks, unless each is the rules commit or one of its ancestors. It also fails when
either commit is missing. When the check passes it prints the rules commit, so
the run's result names the `main` commit that judged it. `review.yml` passes the
trusted checkout's `HEAD` and `github.event.repository.default_branch` through
`env`. Without the options, the check behaves as it does today, so a consumer's
own CI is unchanged.

A stacked PR gets no freshness verdict while its base is its parent branch.
Its rules commit is then the parent's tip, which isn't a default branch commit,
so a child that merged a newer `main` than its parent has would fail with advice
that can't clear it. The check still reads both values and fails on a bad one.
Once the parent merges, GitHub retargets the PR to `main`, which starts a new
run with `main`'s rules, and the PR can't merge into `main` before that run.

## Diagram

```
          baseline                               decision

stable    ┌──────────────┐                       ┌──────────────┐
          │ review.yml   │                       │ review.yml   │
          └──┬────────┬──┘                       └──────┬───────┘
             │ runs   │ runs                            │ runs, passes rules commit
════ main's wfctl runs the check, the PR is data ═══════╪══════════════════
             ▼        ▼                                 ▼
volatile  ┌──────┐ ┌───────────────┐            ┌──────────────────────────┐
          │ sh   │ │ check reviews │            │ check reviews            │
          │ step │ └───────────────┘            │ + rules freshness (new)  │
          └──────┘                              └──────────────────────────┘
```

The decision has one arrow from the workflow where the baseline has two, and the
freshness rule moves from untested shell into the command the suite already
runs against real histories. A future change to the rule, such as also comparing
the workflow file, touches one function in the decision and an untested shell
step in the baseline.

## Considered

- The shell step above — The baseline is shorter, but the suite can only read its
  text, so the case where the rules commit is an ancestor of the head would have
  no test that fails when the step lets it through.
- wfctl finds its own rules commit from where it's installed — This couples the
  check to the trusted checkout's layout, and an install from a wheel has no git
  repository to read, so the workflow passes the commit instead.
- Compare against `--base` — A stacked PR's base is its parent branch, whose tip
  isn't a `main` commit, so every stacked PR would fail.

## Consequences

The `review` job's output gains a line naming the rules commit, which answers
the acceptance criterion that a run shows the base commit it used. `review.yml`
changes, so the import check's approval step waits for the user's `wfctl arch
approve-imports`. A consumer whose CI doesn't pass the options gets no freshness
check.

## Verification

1. Tests that build a history where the rules commit is an ancestor of the head
   and older than the newest `main` commit in it, and expect a failure.
2. Tests for a missing rules commit, the same commit, a newer rules commit, and a
   stacked PR whose base is its parent.
3. A `tests/test_review_workflow.py` test that the job passes both values through
   `env`.

## Log

- 2026-12-19  proposed  — #1318: where the fail-safe from `review-judged-by-current-rules` lives
