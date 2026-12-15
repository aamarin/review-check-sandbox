---
status: proposed
governs: evidence-and-derivation
---

# The agreed text and its changes are separate files

## Context

The test plan identifies each input by the hash of its file. If an editorial edit changes the file holding the agreed scope, the reviewed plan becomes stale, and another review runs for a typo fix. The file also has to record that the edit was already judged, so the next check doesn't ask again.

`agreed-scope-kept-with-specs.md` decides who owns each answer. This record covers only how the answers are stored.

## Verified

- `wfctl/tracker/backends/github/`: the `content` verb prints an issue's title and body, so one command gives the text to save and to compare.
- `test-planning/references/plan-contract.md`, `Inputs`: a file in the spec folder is a valid input row, found in the spec folder first.
- `testing-review/SKILL.md`, "Inputs and their identities": the reviewer hashes every row the plan lists, so a new file row needs no change to that skill.

## Assumed

- The saved text is small enough to keep whole. An issue body near GitHub's size limit would still fit.
- Nobody edits `agreed-scope.md` by hand. If someone does, its hash no longer matches the newest agreed or amended row, and the check has to report that.

## Direct baseline

One file holds the agreed text, with a list of judged edits below it.

## Decision

The spec folder holds three files:

1. `agreed-scope.md` is the issue text as the tracker printed it. It changes only when the maintainer amends the scope.
2. `scope-changes.md` has one row for each outcome: the date, the issue's hash, the outcome, who decided, where they said it, what it keeps out of the branch, and the reason.
3. `judged-scope.md` is the issue text the newest row covers, so the check can show only the lines that are new since then.

The check treats the issue as settled when its hash matches `agreed-scope.md` or any row since the scope was last agreed or amended.

## Diagram

![Splitting the file means an editorial edit adds a row and leaves the text the test plan read unchanged.](../drawings/1183-agreed-text-apart-from-changes.svg)

The decision adds two files, and only the check reads them. In the baseline, the test plan reads the same file the check writes, so every judged edit changes the plan's input. In the decision, an editorial edit changes only `scope-changes.md` and `judged-scope.md`, which the test plan doesn't read.

## Considered

- One file, with the plan hashing only its top part — the test plan already does this for its own planned part, so it would work. We didn't choose it because every reader would need the same command to cut the file.
- Rows in the event log — it already records what happened on a branch. We didn't choose it because the log stays in the local state folder, while the spec folder is stored with the branch's other evidence.

## Consequences

An editorial edit costs one row and no review. There are three files to keep consistent, so one command writes them all. A requirement the maintainer kept out can stay in the issue, and the next typo fix doesn't raise it again.

## Verification

- A test edits only the issue's wording, records it as editorial, and checks that the hash of `agreed-scope.md` is unchanged and the next check passes.
- A test amends the scope and checks that the hash changed.

## Log

- 2026-12-15  proposed  — #1183: an editorial edit shouldn't make a reviewed test plan stale
