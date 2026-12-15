---
status: accepted
governs: evidence-and-derivation, design-method
---

# The brief is written once when a run starts

## Context

`review-brief-from-records.md` gives reviewers a brief of a group's earlier rounds, built by wfctl from the records. This record decides when wfctl builds the brief and where it's stored.

Every reviewer in a run has to read the same brief, the same way every reviewer reads the same `run.json` commits. A later reader, such as `wfctl measure` or a person checking a review, also has to see what the reviewers were given. The finding records the brief reads from keep changing during a round, since the coordinator records dispositions while reconciling.

## Verified

- `wfctl/_review.py` `start` writes `run.json` with `write_atomic` into a new `runs/<NNN>/` folder, under a per-group lock, and the folder number comes from `mkdir` with `exist_ok=False`.
- Each earlier run's folder keeps its `run.json` and its `<id>.md` reports. The 1167, 1143, and 1078 branches' state dirs hold every run from 001 onward.
- `run.json` already records why a run started (`reason`, `from_fixes`) and the `method` it ran with, for `wfctl measure` (`_review.py`, `start`, and the `notes` argument).
- The fan-out skill gives each reviewer only its id and the reports folder, and every reviewer reads its commits from `run.json` in that folder.

## Assumed

- #1159's finding records are readable from the branch's state dir at `review start`, without a tracker or network call. If #1159 stores them somewhere `start` can't read quickly, the brief would need a different source.
- Reviewers read a file in the reports folder as reliably as they read `run.json`. A reviewer that skips the brief still reviews correctly, so this assumption only affects the savings.

## Direct baseline

`review start` builds nothing new. The fan-out skill tells each reviewer to read the earlier runs' folders and the finding records itself, from the paths in the state dir.

## Decision

`review start` builds the brief in the same locked step that writes `run.json`, and writes it as `brief.md` in the new run's folder. `run.json` gains a `brief` field naming the file, its content hash, the earlier runs it drew on, and whether each one's findings were recorded. A first run writes no brief and no field.

The brief is never rewritten after the run starts. A disposition recorded during the round shows up in the next run's brief.

## Diagram

```
          baseline                               decision

stable    ┌──────────────────────┐               ┌──────────────────────┐
          │ earlier run records  │               │ earlier run records  │
          │ finding records      │               │ finding records      │
          └──────────────────────┘               └──────────────────────┘
             ▲ reads    ▲ reads                     ▲ reads
             │          │                           │
════ wfctl writes, reviewers read ═══════════════════╪═════════════════════
             │          │                  ┌────────┴──────┐
             │          │                  │ review start  │
             │          │                  └───┬───────┬───┘
             │          │             writes   │       │ writes
             │          │                      ▼       ▼
             │          │               ┌────────┐  ┌──────────────┐
             │          │               │run.json│  │brief.md (new)│
             │          │               └────────┘  └──────────────┘
             │          │                   ▲ reads     ▲ reads
volatile  ┌──┴──┐    ┌──┴──┐             ┌──┴───────────┴──┐
          │ c1  │    │ c2  │             │   c1, c2, c3    │
          └─────┘    └─────┘             └─────────────────┘
```

The two graphs differ by one file and one arrow per reviewer. In the baseline, each reviewer depends on both record stores directly, so three reviewers add six arrows into the state dir. In the decision, each reviewer depends only on the run folder. The change this is built to absorb is a new format for #1159's finding records, and it touches one reader in `review start` rather than the instructions every reviewer follows.

## Considered

- Reviewers read the records themselves (the direct baseline). We didn't choose this because three reviewers reading the same records at different moments can see different dispositions, and nothing records what any of them read.
- A `wfctl review brief <group>` command that a reviewer runs when it starts. This gives each reviewer the current records. We didn't choose it because reviewers then get different briefs when the coordinator records a disposition mid-round, and a reviewer running wfctl commands is the kind of side effect the fan-out skill's report-only rule exists to keep out.
- The brief stored inside `run.json` as a JSON field rather than a markdown file. It's an equally sound option, since `run.json` is already read by every reviewer. We didn't choose it because reviewers read the brief as prose, and keeping it in its own file leaves `run.json` a small record that `wfctl measure` and `review check` parse.

## Consequences

Every reviewer in a run reads identical text, and the run folder shows afterwards exactly what they were given. A disposition recorded during a round reaches reviewers only in the next round, which is the intended lag, since the current round's findings shouldn't reach the current round's reviewers.

`review start` now does more work under its lock. If reading the finding records fails, `start` writes the brief with that run's findings marked unrecorded rather than refusing the run, since the brief is optional context and the run's coverage doesn't depend on it.

## Verification

1. A test starts two runs and checks that the second run's `brief.md` is byte-identical across reads, and that recording a disposition after the start leaves it unchanged.
2. A test checks that a run's `commits` and `reviewers` in `run.json` are the same with and without a brief.
3. A test checks that `brief.md` contains no text from the current run's reports or from an earlier run's raw reports.
4. A test checks that a missing or unreadable finding record reads as unrecorded in the brief, never as zero findings.

## Log

- 2026-12-14  proposed  — #696 needs every reviewer in a run to read the same brief, and a later reader to see what they read
- 2026-12-15  accepted  — Andre, in the #696 session, during the acceptance review of PR #1185.
