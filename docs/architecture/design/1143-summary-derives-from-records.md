---
status: proposed
governs: evidence-and-derivation, consumer-repo, agent-host
---

# The measurement summary is derived from a records file

## Context

`wfctl measure` reads agent logs, review records, the event log, and git, and writes a summary an evaluating agent reads. The logs stay on one machine and get deleted. For example, the #1062 script, re-run for #1042, #1065, and #1080 after their logs were gone, printed 0 calls and 0 tokens. The maintainer asked that the summary can be reproduced, and that every input it needs is preserved and identified.

## Verified

- `docs/architecture/scans/1062-measure.py` turns logs into records and builds its summary from those records plus wfctl's event log, the install manifest, and git, which the records file doesn't hold.
- Review runs are kept one folder per run, with `run.json` and one report per reviewer (`wfctl/_review.py`).
- `plan-review.md` and `testing-review.md` are replaced on every run, and the plan review scan appends one section per run (`wfctl/agents/commands/plan-review.md`).

## Assumed

- A records file stays small enough to read and to commit on every publication. A delivery with tens of thousands of records would show whether it does.

## Direct baseline

Compute the summary straight from the sources on each collection, and write only the summary. It's the least code, but a collection after the logs are deleted overwrites a measured total with nothing.

## Decision

Every source is read into one kind of record, and the summary is computed from the records file alone. A collection merges new records into the file by identity and never drops one. A reader that can't reach a source adds nothing, and the summary reports the values that depended on it as `unavailable`.

A forked session's log starts with a copy of the conversation so far, so the same call, prompt, or subagent report can appear in two logs. The records file keeps one record for each of them, and a later collection changes a stored record only when it has better evidence:

1. A reread of the same session's log replaces the stored values, since a message collected while it was still being written has its final usage in the next read.
2. A copy from another session replaces the stored record only when the copy is earlier, since the earliest copy is where the event happened. A subagent's final context is the exception, where the latest report wins, since a subagent that's sent another message reports its size again.
3. A count of log lines keeps its largest value, since the count drops only when a log is deleted.
4. A call's token counts keep their largest values, whichever copy holds them, since usage only grows while a message is being written.

This means deleting a log never changes what's stored. For example, if a subagent reported 20,000 tokens before a fork and 90,000 after it continued in the original session, deleting the original log leaves 90,000 stored instead of the fork's copy of 20,000.

Which session a copied record is credited to doesn't change the branch's totals or its breakdown by role, stage, and model. If both copies exist at the first collection and have the same time, the copy in the log read first gets the credit, and later collections keep it there.

## Diagram

```
            baseline                               decision

stable    ┌──────────────────┐               ┌──────────────────┐
          │ summary          │               │ summary          │
          └──────────────────┘               └──────────────────┘
             ▲     ▲     ▲                            │ reads
═════════════│═════│═════│════════════════════════════▼═══════════════
             │     │     │                   ┌──────────────────┐
             │     │     │                   │ records (new)    │
             │     │     │                   └──────────────────┘
             │     │     │                      ▲     ▲     ▲
volatile    logs events git                   logs events  git
```

A new agent, or a source that changes its format, is one new reader that writes records. In the baseline it changes the code that computes the summary.

## Considered

- **Compute from the sources (the direct baseline).** Not chosen, because deleted logs take the earlier values with them.
- **A records file for agent logs only, with review, event, and git data read at summary time.** This is what the script does. Not chosen, because rebuilding the summary then needs the state folder and the branch, which don't travel with it.

## Consequences

- Rebuilding a summary needs the records file and the extractor and rules versions it names.
- The records file is written into the consumer repository's spec folder, so it's as visible as that repository's specs.
- A record of a wrong value stays until a later extractor version replaces it by identity, so each record kind needs a stable identity.

## Verification

- A test rebuilds `measurement.json` from the records file alone and gets the same digest.
- A test collects, removes the logs, collects again, and keeps every record and total.
- A test collects a forked session and its original, deletes the original log, collects again, and gets the same records file byte for byte.

## Log

- 2026-12-12  proposed    — #1143: the maintainer's condition on reproduction
- 2026-12-13  revised     — #1143: a copy in a forked log no longer overwrites a stored record once the original log is deleted
- 2026-12-13  revised     — #1143: a call's token counts keep their largest values, so a fork's final usage replaces a partial one
