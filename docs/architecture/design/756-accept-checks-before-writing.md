---
status: proposed
governs: architecture-records
---

# The accept checks every named record before writing any

## Context

`wfctl arch accept` now takes several record names in one run, and one approval covers all of them (`prompt-approves-person-commands.md`). If one of the records fails a check, none of them should be accepted. Otherwise, the user approves three records, gets two, and has to work out which ones are in force.

Currently, one function in `wfctl/cli.py` does the whole accept for one record. It runs the checks, prints each refusal, writes the record, and then marks the record it supersedes. The checks and the write can't be run separately.

## Verified

- `_accept_record` in `wfctl/cli.py` is the one body behind `wfctl arch accept`, `wfctl arch check-accept`, and `wfctl arch agent-accept`. It exits with `typer.Exit(1)` at the first failed stage (7f7694e).
- `accept` and `redraw` in `wfctl/arch/_records.py` write a record with `write_atomic`, which replaces the file in one step. A failed write leaves the record as it was.
- `accept` refuses a record that is already accepted, unless it was amended since. A second run on the same record can't add a second `accepted` line.
- `predecessor_outcome` reads the older record's status from the list of records it's given, so its answer is only as current as that list.

## Assumed

- A write rarely fails once every check has passed. The file would have to be moved, locked, or changed between the check and the write. If this happens in normal use, printing what's left isn't enough, and the command would need to undo the earlier writes.

## Direct baseline

Call `_accept_record` once for each name, in a loop. This needs no new function. Each record still gets every check, and the first one that fails ends the run.

The records before the failed one are already accepted by then. Checking them all first with a dry run would fix that, but the second pass would run every check again and print each note twice.

## Decision

`_accept_record` is split into two functions in `wfctl/cli.py`:

1. The check runs every refusal for one record and prints what's wrong. If the record passes, it returns what the write needs. It writes nothing.
2. The write takes that result, changes the record, and marks the one it supersedes.

The accept command runs in this order:

1. It checks every named record, so the user sees every problem in one run. A name given twice counts once.
2. If any record failed, it says that nothing was accepted and exits 1.
3. Otherwise, it writes the records in the order they were named. Before each write, it reads the records again to see whether the older record still needs to be marked superseded. The result is the same as accepting them one at a time.
4. It ends with the count, such as `2 of 2 accepted`.

If a write fails, the command stops there and exits 1. It lists the accepted records and the outstanding ones, then prints the command that accepts only the outstanding ones. Running the original command again is safe too. It refuses, since some of its records are already accepted, and it writes nothing.

`wfctl arch check-accept` and `--dry-run` run the check alone, on as many names as they're given. `wfctl arch agent-accept` runs the check and the write for its one record, with the same output as today.

## Diagram

![The baseline checks and writes each record in turn, and the decision checks them all before writing any](../drawings/756-accept-checks-before-writing.svg)

The decision has one more function and one more arrow than the baseline. In the baseline, the write sits behind the same call as the check, so the command can't wait for the other records. In the decision, the command makes two calls and decides between them whether to write. The boundary is the one already in force: only the arch package changes a record file.

## Considered

- **The baseline, a loop over the single accept.** It's the smallest change. We didn't choose it because a failed check on the third record leaves the first two accepted.
- **Undo the earlier writes when a later one fails.** This would make the whole run all or nothing. We didn't choose it because the undo is another write that can fail, and it would remove `accepted` lines from a `Log` that only grows. Every check has already passed by then, so a failure here should be rare.
- **Put the whole run in the arch package.** We didn't choose this because most of the check's code picks the wording for each refusal, and the arch package leaves that to the command. It already has the part that must hold for every caller, which is that `accept` refuses a record with problems.
- **Save a file that records how far the run got.** We didn't choose this because each record's `Log` already says whether it was accepted, and a second copy could disagree with it.

## Consequences

- The user never gets part of a run because of a failed check. A failed write is the one case that leaves some records accepted, and the output names them.
- If the process is killed between two writes, nothing prints the list. The missing count line shows that the run didn't finish, and each record's status shows whether it was accepted.
- A new refusal goes in the check. If someone adds it to the write instead, a run could stop partway, and the dry run wouldn't report it.

## Verification

- A run with one good record and one bad one leaves both files unchanged and prints the bad one's problem.
- A run with two bad records prints the problems of both.
- A write that fails on the second of three records reports one accepted and two outstanding. The command it prints then accepts those two, and each record's `Log` has one new `accepted` line.
- A run naming a record and the one that supersedes it leaves the same files as two separate accepts in that order.
- The tests for `check-accept` and `agent-accept` still pass unchanged.

## Log

- 2026-12-15  proposed  — #756 level 3: the user chose to check every record before accepting any, with a final count and a way to resume after a failed write
