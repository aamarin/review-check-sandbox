---
status: approved
governs: evidence-and-derivation, session-continuity, worktree-guard, install-and-drift
---

# The folder override is read in one lookup

## Context

`state-folder-per-branch.md` gives each branch its own folder when
`WFCTL_STATE_DIR` is set. Currently, each lookup checks the variable on its own,
and several callers treat a set variable as "one folder for every branch". A
lookup that gets the new rule while another doesn't would reset a renamed
branch's review rounds.

## Verified

- `resolve_agent_dir`, `resolve_round_dir`, and `state_root` in
  `wfctl/core/_paths.py` each read `WFCTL_STATE_DIR`. `project_state_dir`
  doesn't.
- With only `resolve_agent_dir` changed in a scratch copy, 4 rounds on `11-aaa`
  read as 0 after a rename to `11-bbb`. On the current code they read as 4.
- `names_no_issue` in `wfctl/session/_issue_check.py` returns False whenever the
  variable is set, so a rename to `scratch` isn't refused.
- `_tally_round` in `wfctl/_review.py` raises the issue's tally to the count it's
  given before it adds a round.
- `agent_may_sign` returns True for a branch with 4 rounds on the issue and no
  runs of its own.
- `run_records` in `wfctl/evidence/_measure/_sources.py` identifies a run by its
  group and number, such as `code/1`, with no branch.
- A rough version of the change broke 621 of the 5,525 tests that pass today in
  89 files. Changing two shared fixtures in `tests/conftest.py` left 388, in 23
  files.

## Assumed

- Most of the 388 fail because a fixture uses the folder it sets as the branch's
  own. A test that still fails once its fixture uses the branch's folder is a
  regression, and it's fixed in the code. Sorting them is part of the work, and
  the PR lists both counts.

## Direct baseline

Keep the check in each lookup, and change what each one returns. The callers
that treat a set variable as one shared folder are changed one by one.

## Decision

`project_state_dir` reads the variable, and nothing below it does. It returns
`<folder>/<project>` when the variable is set and the default project folder when
it isn't. `resolve_agent_dir` adds the branch, `resolve_round_dir` adds
`.issues/<key>`, and `state_root` returns the project folder in both cases.

A new lookup, `unattributed_state_dir`, returns the top of the shared folder when
the variable is set. Four readers use it: the round count, the agent's sign-off,
the report of old state, and `wfctl measure`.

`_rounds_used` returns the largest of the issue's tally, the branch's runs, and
the old rounds. Every caller already gets its count from that function, so
`review start` and `wfctl status` can't disagree.

## Diagram

```
              baseline                                 decision

stable    ┌──────────────────┐            ┌──────────────────┐
          │ WFCTL_STATE_DIR  │            │ WFCTL_STATE_DIR  │
          └─▲──────▲───────▲─┘            └────────▲─────────┘
            │ reads│ reads │ reads                 │ reads
            │      │       │              ┌────────┴──────────┐
            │      │       │              │ project_state_dir │
            │      │       │              └─▲──────▲───────▲──┘
            │      │       │          calls │      │ calls │ calls
volatile  ┌─┴───┐┌─┴───┐┌──┴───┐          ┌─┴───┐┌─┴───┐┌──┴───┐
          │agent││round││state │          │agent││round││state │
          │ dir ││ dir ││ root │          │ dir ││ dir ││ root │
          └─────┘└─────┘└──────┘          └─────┘└─────┘└──────┘
```

In the baseline, a change to what the variable means touches three lookups. In
the decision, it touches one. No ownership boundary is new here, since
`state-folder-per-branch.md` draws it.

## Considered

- Keep the check in each lookup, as in the direct baseline. We didn't choose
  this because the rename problem above is what happens when one lookup is
  missed.
- Add a second variable for an exact folder, so the tests keep passing a path.
  We didn't choose this because the exact folder is the behavior #1212 removes,
  and a user could set it.
- Copy the old rounds into each issue's tally the first time it's read. We
  didn't choose this because a lookup would then write files, and `wfctl status`
  has to stay read-only. `_tally_round` already does it when a round starts.

## Consequences

- The callers that treat a set variable as one shared folder lose that case:
  `names_no_issue`, `wfctl state-dir --branch`, the PR guard, and
  `_archive_destination`. `wfctl timings` reads the branch folders as it does by
  default, and the old log at the top as well.
- `wfctl store state` doesn't change. The repository it commits to is still the
  folder the variable names.
- `_contract_status_payload` passes the folder and the branch instead of an exact
  path.
- Outside the review and measure code, few readers need to know that old state
  exists. A new reader that skips `unattributed_state_dir` sees no old state,
  which grants nothing.

## Verification

- A test for each `Must keep catching` item in `state-folder-per-branch.md`, each
  failing before the change.
- A test that renames a branch at the cap with the variable set, and one with it
  unset.
- Two real worktrees share one isolated folder. The check covers auto-approve,
  sign-off, review history, verify, the session restart, and `wfctl measure`, and
  its output goes in the PR.
- The tests for the default layout pass unchanged.

## Log

- 2026-12-15  proposed  — #1212 level 3, where wfctl reads the folder override
- 2026-12-15  approved  — the maintainer approved it on 2026-12-15, relayed by the orchestrator session to the #1212 session
