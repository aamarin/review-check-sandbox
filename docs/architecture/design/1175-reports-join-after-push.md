---
status: retired
supersedes: 1175-one-release-check
governs: session-continuity
---

# Reports join the branch only after the push works

## Context

`review-report-single-destination.md` lets reports leave the machine only if the trunk allows it, there's one push address, and GitHub confirms that address is private. `1175-one-release-check.md` put both checks in one function, which the store calls before it copies the reports and again before it pushes.

That record commits the reports to the state repository's branch before the push. If the push fails, the branch keeps a commit that holds reports, and every later store has to work out who made it and whether it can still leave. The third plan review found two problems with this:

1. If two projects each leave such a commit behind, each project's store stops on the other's, and neither can push again.
2. If sync is turned off or the remote becomes public after a failed push, a bug in the second check could still send the commit.

## Verified

- `_commit` in `wfctl/session/_state_store.py` stages the whole state repository with `git add -A`, so one store commits every project's files.
- `_send` pushes a checked commit by its ID rather than the branch, so it can push a commit the branch doesn't hold yet.
- In a throwaway repository with git 2.43.0, a commit built with a temporary index left the branch, the index, and an edited file unchanged when the remote rejected it. After a push that worked, `git merge --ff-only` moved the branch to it and kept the edit.
- In the same repository, an untracked file at a report's path made git refuse to move the branch, and refuse a later rebase.
- With two push addresses, `git push <remote>` sent a commit to the second one after the first refused it.
- An empty second push address received an old report that the fetch address already held. `git ls-remote` showed what each address held, and one repository under two addresses showed the same commit.
- `git log -c` didn't list the upstream's reports under a merge commit, and it did list a report the merge added itself. `git log -m` listed both.

## Assumed

- An address that refuses a push keeps nothing from it. If the push of the report commit fails or times out, the store reads the address again before it says where the reports are. If it can't, it says it couldn't tell, and the next store finds any report that arrived in the upstream's history.

## Direct baseline

Keep the order in `1175-one-release-check.md`: copy the reports, commit them with the rest of the state, and push. Add a trailer to each commit that names the checkout that made it, and check the trailer, the project, the setting, and GitHub's answer for every unpushed commit.

## Decision

The store commits and rebases the rest of the state first. If the release check passes, it builds a second commit that holds the reports, with the branch's commit as its parent. The branch doesn't move yet. The store runs the release check again, pushes the new commit by its ID, and moves the branch to it only after the push works.

The branch never holds a report this version of wfctl hasn't sent. As a result, the store stops on every unpushed commit that adds or changes a report, whatever the setting or GitHub's answer. Such a commit comes from an older wfctl or from the user, and the user decides what to do with it.

The check reads what each push address already holds, rather than only the fetch address, since a push sends an empty address the whole history. The store runs the check before it rebases, and again on the rebased commit, since a rebase can bring in a report another machine sent. If the history holds a report and an address can't be read, the store pushes nothing.

The store pushes each commit to the exact address it checked, under a random name that only that command maps to the address. Git reads a remote's addresses again when it pushes, so pushing by the remote's name could reach one nobody checked.

The list of files a push would send comes from one helper that #1121 shares for its review commit bundles. Both kinds of file go in one list of protected paths, and one check refuses a push that would send any of them.

One function in `wfctl/session/_release.py` still answers whether reports can leave, and the function that asks GitHub is still a parameter. `_review.py` still reads the trunk for both settings.

## Diagram

```
          baseline                                decision

stable    ┌──────────────┐                        ┌──────────────┐
          │ trunk read   │                        │ trunk read   │
          └──────────────┘                        └──────────────┘
                 ▲ calls                                 ▲ calls
════ evidence → session continuity (R6) ═════════════════╪═══════════
                 │                                       │
            ┌────┴─────┐                            ┌────┴─────┐
            │ _release │──► gh                      │ _release │──► gh
            └──────────┘                            └──────────┘
              ▲      ▲ calls                             ▲ calls
volatile  ┌───┴──┐ ┌─┴────────────┐               ┌──────┴───────┐
          │ copy │ │ unpushed     │               │ report       │
          └──┬───┘ │ commit check │               │ commit (new) │
             │     └─┬────────────┘               └──────┬───────┘
             │       │ reads                             │ moves, after the push
             ▼ writes▼                                   ▼
          ┌──────────────┐                        ┌──────────────┐
          │ state branch │                        │ state branch │
          └──────────────┘                        └──────┬───────┘
                                                         │ reads
                                                  ┌──────┴───────┐
                                                  │ unpushed     │
                                                  │ commit check │
                                                  └──────────────┘
```

The decision has one caller of `_release` instead of two. The change it absorbs is a new rule for when reports can leave. In the baseline, that rule also has to hold for commits left by earlier runs. In the decision, the check on unpushed commits doesn't depend on the rule.

## Considered

- **Keep the commit on the branch and add a trailer.** This is the direct baseline. We didn't choose this because it doesn't stop two projects from blocking each other, and every later store has to judge a commit an earlier one made.
- **Check the earlier commits before copying new reports.** This would stop the two projects from blocking each other. We didn't choose this because a failed push still leaves a commit with reports on the branch.
- **Undo the report commit when the push fails.** We didn't choose this because wfctl never rewrites the branch, and a store that's killed before the undo leaves the commit there.
- **Support several push addresses by pushing to one at a time.** We didn't choose this because one address can take the reports while another refuses them. `review-report-single-destination.md` limits sync to one address.
- **Build the report commit in a temporary worktree.** `git commit` would then run the state repository's hooks. We didn't choose this because a store that's killed would leave a worktree holding the reports.

## Consequences

1. A failed push leaves the reports in the private folder, and the next store sends them. One project can't block another.
2. If an older wfctl left an unpushed commit that holds reports, wfctl never pushes it, even with sync on. The user pushes it or removes it.
3. The report commit skips the state repository's `pre-commit` hook. A `pre-push` hook still runs.
4. If the remote rejects the report commit, the store pushes the rest of the state without it, says why, and exits 1.
5. If the history holds a report that a push address doesn't have, nothing is pushed until the user pushes to that address or removes it.
6. A store that sends reports still runs the GitHub check twice, and one with no reports to send never asks.

## Verification

- A test for each form under `Must keep catching` in `review-report-single-destination.md`, run against a throwaway repository with an upstream.
- A test rejects the report commit, then checks that the branch holds no report, the rest of the state was pushed, and the next store sends the reports.
- A test changes GitHub's answer between the two checks, and checks that nothing is pushed and the branch holds no report.
- A test adds an empty push address while the history holds an old report, and checks that nothing is pushed. It does the same where the new address is the only one. Its control is one repository under two addresses.
- A test has two projects with reports and a failed push, and checks that each one's next store works.

## Log

- 2026-12-15  proposed  — #1175: the third plan review found that a failed push leaves reports on the branch, and the maintainer asked for this design. The maintainer then limited report sync to one push address
- 2026-12-15  accepted  — the maintainer approved it in the #1175 session
- 2026-12-16  retired  — the maintainer turned report sync off for #1175, so the store no longer builds or pushes a report commit
