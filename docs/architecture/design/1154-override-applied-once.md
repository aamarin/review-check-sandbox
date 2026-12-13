---
status: proposed
governs: evidence-and-derivation
---

# One function applies local overrides to the resolved review panel

## Context

`wfctl config review` shows the panel, and `wfctl review start` runs it. If the two read the override separately, they can show different reviewers. `local-review-overrides` requires that only one piece of code compute the panel.

## Verified

1. `_review_groups_or_exit` in `cli.py` builds the groups for `review start`, `review groups`, and `relay`, from the required groups and the working tree's `wfctl.json`.
2. `required_at` in `_review_config.py` reads `wfctl.json` from two commits for the worktree guard and CI, and `required` joins the two lists by group name.
3. `review start` applies `with_commands` to the chosen group after the groups are built, so a model added by an override still gets its command from the trunk.
4. `review check` reads the roster from the run record and loads no group list, so a later override doesn't change an earlier run.

## Assumed

None.

## Direct baseline

`review start` reads the override file and changes the group it's about to run, and `config review` reads the file again to print the panel.

## Decision

One function in the `evidence` package takes the resolved groups and the override file, and returns the groups with each value's origin. It renumbers the reviewer ids and applies the same count limit as `wfctl.json`. `review start`, `review groups`, `relay`, and `config review` all call it. The guard and CI don't, since they only require group names and an override can't remove a group.

## Diagram

![one function reads the override file instead of each command reading it](../drawings/1154-override-applied-once.svg)

In the baseline, two commands read the override file, so a new field in that file changes two readers. In the decision, one function reads it, so a new field changes one.

## Considered

- Merge the override into the `wfctl.json` data before wfctl validates it. This reuses the validation as it is. We didn't choose it because wfctl reads two copies of `wfctl.json`, so the merge would happen twice, and the origin of each value would be lost.

## Consequences

The count limit has two callers, the `wfctl.json` parser and the override function.

## Verification

A test sets a model override and checks that `wfctl config review` and `wfctl review start` name the same reviewers.

## Log

- 2026-12-12  proposed  — #1154 level 3; the maintainer agreed to the approach in the session
