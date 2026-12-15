---
status: accepted
governs: evidence-and-derivation
---

# One value finds every review run file

## Context

`review-report-sync-opt-in.md` moves review reports, and the files built from them, out of the state dir and into a private folder. `run.json` stays in the state dir. Runs from before the change keep their reports in the state dir, so a reader has to check both places.

Currently, each reader builds a report's path itself from the state dir. If one reader checks only the old place, it reports "no report" for a review that finished. If one writer uses the old place, the report syncs.

## Verified

- `wfctl/_review.py:987` `group_dir` returns `agent_dir / "reviews" / group`, and its callers add `runs/<NNN>`.
- `judged_roster`, `relay`, and the check for an open blocker in `wfctl/_review.py` each join `<id>.md` onto a run's folder.
- `wfctl/evidence/_findings.py` joins report and `findings.json` paths in six places (lines 183, 254, 280, 494, 705, and 728).
- `run_records` and `finding_records` in `wfctl/evidence/_measure/_sources.py` glob `reviews/*/runs/*` under the state dir.
- `resolve_agent_dir` returns `WFCTL_STATE_DIR` as given, so a pinned state dir's path doesn't hold the project or the branch.

## Assumed

- #1212 keeps `<project>/<branch>` as the layout inside a pinned state dir. If it chooses another layout, only the function that builds the private folder's path changes.

## Direct baseline

Each function that takes `agent_dir` also takes a `private_dir`. Each one tries the private folder, then the state dir. No new type is added.

## Decision

A small frozen dataclass, `ReviewFolders`, holds the branch's state dir and its private folder. Each command builds it once from the repo and the branch, and passes it where `agent_dir` is passed today. It has one method for a run's record, one for the path a new report is written to, and one that finds an existing report. The last one checks the private folder first and then the state dir.

The private folder's path comes from a new module in `core`, `_private.py`. `_paths.py` doesn't change, since #1212 and #1207 are both changing it.

## Diagram

```
          baseline                                  decision

stable                                              ┌───────────────┐
                                                    │ ReviewFolders │
                                                    │ (new)         │
                                                    └───────────────┘
                                                      ▲     ▲     ▲
                                                asks  │     │     │
volatile  ┌─────────┐ ┌──────────┐ ┌─────────┐ ┌──────┴┐ ┌──┴─────┐ ┌┴────────┐
          │ _review │ │ _findings│ │ measure │ │_review│ │_findings│ │ measure │
          └────┬────┘ └────┬─────┘ └────┬────┘ └───────┘ └────────┘ └─────────┘
         joins │     joins │      globs │
               ▼           ▼            ▼
          private folder, then state dir
```

The change this absorbs is a move of where reports are kept. In the baseline, that move changes eleven places across three modules. In the decision, it changes one.

## Considered

- **Pass `private_dir` beside `agent_dir`.** This is the direct baseline. We didn't choose this because the order of the two lookups would be repeated in eleven places, and a reader that misses one gives a wrong answer with no error.
- **Work out the private folder from the state dir's path.** This would change no function signatures. We didn't choose this because a pinned state dir's path doesn't name the project or the branch.
- **Save the report folder's path in `run.json`.** We didn't choose this because the path breaks when `XDG_STATE_HOME` changes or the run is read on another machine.
- **Replace each old report with a link to the private folder.** We didn't choose this because the state repository would track the links, and #1167 showed how often links point a write back into it.

## Consequences

Every function that takes `agent_dir` to find a report changes its signature, so the first commit is a refactor with no change in behavior. #1182 reads its records from the spec folder and isn't affected, but both changes edit `_findings.py`, so whichever merges second rebases.

## Verification

- A test puts a report in each place and checks that `review check`, `review findings`, `relay`, the brief, and `wfctl measure` find it.
- A test fails if any module other than the one holding `ReviewFolders` joins a path under `reviews/`.

## Log

- 2026-12-15  proposed  — #1175: eleven places build a report's path, and the reports are moving
- 2026-12-15  accepted  — the maintainer accepted the record with the design doc
