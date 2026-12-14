---
status: proposed
governs: session-continuity
---

# The end event records a hash of the handoff

## Context

A session can stop without refreshing its handoff, and the next session then
reads the previous session's prose as if it were current. On an issue branch,
`/start-session` quotes the first action from that prose and starts on it
without asking. This happens in three ways:

1. Someone runs a bare `wfctl end` without `/end-session`.
2. The agent skips step 4 of `/end-session`, which is the step that fills in
   the handoff.
3. The run is cut off after step 3 and before step 4.

#354 proposed a warning from `wfctl end`. That can't work, because `end` runs
at step 3 and the agent writes the handoff at step 4. When `end` runs, an old
handoff is the normal state on every session after a branch's first, so a
warning there would fire on almost every run.

The fact that matters is whether the file changed after the stop, and only a
reader that runs after step 4 can see it. `wfctl start` already runs one such
check for the `## In Flight` section, for the same reason
(`_report_unfilled_in_flight` in `wfctl/cli.py`). This record decides what
that check compares against.

No level-2 record constrains the choice. `a-rule-is-expressed-as-a-check`
asks for a check, since a stale handoff shows in a file the work already
produces.

## Verified

- `wfctl/session/_session.py:226` `end` writes `session-summary.md` only when
  the file is missing, and then appends an `end` event.
- `wfctl/cli.py:364` `_report_unfilled_in_flight` runs in `wfctl start`
  before the early return, so it runs on every `/start-session`, including
  the ones after a restart.
- `wfctl/session/_restart.py:641` `amend_summary_for_late_events` appends a
  `## Recorded After This Summary Was Written` section to the handoff after
  `end`, just before the restart clears the pane.
- The only code that writes `session-summary.md` is `end` and
  `amend_summary_for_late_events`. Outside wfctl, `worktree-handoff` copies a
  file in, and the agent edits it at step 4.
- `wfctl/core/_io.py:71` `append_event` timestamps events to the second.

## Assumed

- A refresh always changes the file's bytes. A step 4 that writes the same
  bytes back would read as stale. That can't happen with the template, since
  step 4 writes a new `End time` line each time.
- Sessions refresh the handoff after `wfctl end`, as `/end-session` orders
  it. A session that rewrites the handoff first and runs `end` afterward gets
  a warning it doesn't need. The warning says the handoff "may" be old for
  this reason.
- Nothing else appends to the handoff after `end`. If a second writer starts
  doing that, its section has to be left out of the hash the same way the
  restart's section is, or a stale handoff reads as refreshed.
- A refresh appended below an old restart note doesn't start with a line in
  the note's own entry shape, `- <timestamp> — <action>`. If it does, the
  hash reads that line as part of the note, and the warning fires on a
  handoff that changed.

## Direct baseline

`wfctl start` compares the handoff's modification time with the timestamp on
the last `end` event. If the file is no newer than the stop, it warns. This
adds nothing to the event and reads only what is already there.

## Decision

`end` adds two fields to its event: `summary_sha256`, a hash of the handoff
as `end` leaves it, and `summary_written`, which says whether `end` created
the file. `wfctl start` reads the last `end` event for the branch. It warns
when `end` kept an existing file and the file's hash still matches.

Both hashes leave out the restart's `## Recorded After This Summary Was
Written` sections at the end of the file, so a restart's own note doesn't
count as a refresh. A note an earlier session left higher up stays in the
hash, so a refresh written below it still counts. The hash reads the note
one line at a time, so the restart writes each entry on one line. A line
break or other control character in an action is written escaped, since
`wfctl report-action` accepts any text.

When `end` wrote the scaffold, the check says nothing. An unfilled scaffold
holds no old prose to act on, and the existing checks already report it: the
In Flight warning in `wfctl start`, and the empty `Next Session TODO` that
sends start-session to ask instead. For the same reason, the check says
nothing when the handoff is empty, or when its `Next Session TODO` is still
the placeholder. The second case covers a second `end` over a scaffold nobody
filled.

## Diagram

```mermaid
flowchart TB
  subgraph baseline
    direction TB
    B_end["wfctl end"] -- writes ts --> B_log[("events.jsonl")]
    B_agent["agent, step 4"] -- writes --> B_file[("session-summary.md")]
    B_cp["worktree-handoff cp"] -- writes, may keep mtime --> B_file
    B_start["wfctl start"] -- reads ts --> B_log
    B_start -- reads mtime --> B_file
  end
  subgraph decision
    direction TB
    D_end["wfctl end"] -- "writes ts, **sha256 (new)**" --> D_log[("events.jsonl")]
    D_end -- reads --> D_file
    D_agent["agent, step 4"] -- writes --> D_file[("session-summary.md")]
    D_restart["restart amend"] -- appends section --> D_file
    D_start["wfctl start"] -- "reads **sha256 (new)**" --> D_log
    D_start -- reads bytes --> D_file
  end
```

Both graphs have the same writers and one reader in `wfctl start`. The
decision has one more edge, where `end` reads the file to hash it, and it
reads the file's bytes where the baseline reads its modification time. That
choice is meant to absorb a new writer of the handoff. In the baseline, any
writer that touches the file counts as a refresh, so it has to be audited for
what it does to the timestamp, which is two edges today: the `cp` and the
restart's amend. In the decision, only a writer that appends after `end`
needs handling, which is one edge today: the restart's amend.

## Considered

- Modification time against the stop's timestamp, the baseline. We didn't
  choose it because the restart's amend rewrites the file after the stop, so
  every restarted session reads as refreshed. That's the case where the
  handoff matters most. An editor that saves the file unchanged also counts
  as a refresh.
- A self-check at the end of `/end-session`, run before the skill reports
  done. We didn't choose it because it runs only when the skill reaches that
  step, so it misses a bare `wfctl end` and a cut-off run, which are two of
  the three failures. It would also need a new command to run the check, and
  #1155 asks us not to add a command only to replace prose.
- Writing the hash to a separate file in the state folder. We didn't choose
  it because the hash describes the stop, and the `end` event is where every
  other fact about the stop is kept (`last_stop` reads `continued` from the
  same line). A second file can also disagree with the log.
- Warning in `wfctl status --session` instead of `wfctl start`. Both run at
  the start of a session, but start-session's report already carries every
  warning `wfctl start` prints. The In Flight check sits there for the same
  reason, so the new check sits beside it.

## Consequences

The next session gets a warning when the last session's stop left an old
handoff in place, whichever of the three ways it happened. Start-session
routing doesn't change, so on an issue branch the agent still acts on the
quoted first action after reporting the warning. Changing that routing is
start-session's job, which #434 and #1078 cover.

`end` now reads the handoff on every run, not only under `--continued`. If
the file can't be read, `end` records no hash and the check says nothing, so
a stop is never refused because of it.

An `end` event written before this change has no hash, so the first session
after the upgrade gets no warning.

A session that ends before `wfctl end` runs at all, such as one whose pane was
closed, leaves no stop of its own. The last stop is then the previous
session's, which refreshed its handoff, so the next session gets no warning
over a handoff one session old. The check is keyed on the stop, and nothing
records a session that never stopped.

## Verification

- A test runs `end` over an existing handoff, leaves the file alone, and
  checks that `wfctl start` prints the warning. A second test edits the file
  after `end` and checks that the warning is gone.
- A test runs `end` and then `amend_summary_for_late_events`, and checks that
  `wfctl start` still warns.
- A test runs `end` with no handoff and checks that `wfctl start` prints no
  stale warning.
- `wfctl end` runs for real on this branch, once with the handoff refreshed
  after it and once without.

## Log

- 2026-12-13  proposed  — written for #354, when the warning moved from `end` to `start`
- 2026-12-13  amended  — named the two quiet cases, the notes the hash leaves out, and a session that never runs `end`, after the code review of #354
- 2026-12-13  amended  — the restart writes each note entry on one line, after the second code review of #354
