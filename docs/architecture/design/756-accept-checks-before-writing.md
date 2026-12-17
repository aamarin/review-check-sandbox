---
status: proposed
governs: architecture-records
---

# The accept checks every named record before writing any

## Context

`wfctl arch accept` now takes several record names in one run, and one approval covers all of them (`prompt-approves-person-commands.md`). If any record fails a check, none of them should be accepted. Otherwise, the user approves three records, gets two, and has to figure out which ones are in force.

Currently, one function in `wfctl/cli.py` handles the accept for one record. It runs the checks, prints each refusal, writes the record, and then marks the record it supersedes. A dry run stops after the checks, but a write always runs the checks again first.

## Verified

- `wfctl arch accept`, `wfctl arch check-accept`, and `wfctl arch agent-accept` all run the same function, `_accept_record` in `wfctl/cli.py`. It exits with `typer.Exit(1)` at the first stage that fails (7f7694e).
- `accept` and `redraw` in `wfctl/arch/_records.py` write a record with `write_atomic`, which replaces the file in one step. A failed write leaves the record unchanged.
- `accept` refuses a record that is already accepted, unless it was amended since. As a result, a second run on the same record can't add a second `accepted` line.
- `predecessor_outcome` reads the older record's status from the list of records it's given, so its result is only as current as that list.

## Assumed

- Once every check has passed, a write rarely fails. The file would have to be moved, locked, or changed between the check and the write. If this happens in normal use, printing the outstanding records isn't enough, and the command would need to undo the earlier writes.

## Direct baseline

Call `_accept_record` in a loop, once for each name. This needs no new function. Each record still gets every check, and the first record that fails ends the run.

By then, the records before the failed one are already accepted. A dry run of every record first would fix that, but the second pass would repeat every check and print each note twice.

## Decision

`_accept_record` is split into two functions in `wfctl/cli.py`:

1. The check runs the checks the accept runs today on one record, and prints the same refusals. If the record passes, it returns what the write needs. It writes nothing.
2. The write takes that result, changes the record, and marks the one it supersedes.

The accept command runs in this order:

1. It checks every named record, even after one fails, so the user sees every failing record in one run. A name given twice counts once. The check also refuses an accepted record named after the one that supersedes it, since it would already be superseded when its turn came.
2. If any record fails, it prints that nothing was accepted and exits 1.
3. Otherwise, it writes the records in the order they were named. Before each write, it reads the records again to check whether the older record still needs to be marked superseded. The result is the same as accepting them one at a time. If the text or any drawing of the record being written changed after the check, the write fails, since wfctl accepts only the version it checked.
4. It ends with the count, such as `2 of 2 accepted`.

If a write fails, the command stops there and exits 1. It lists the accepted and outstanding records, then prints the command that accepts only the outstanding ones. Running the original command again is also safe. If any of its records was accepted, it refuses and writes nothing. If none was, it starts over.

`wfctl arch check-accept` and `--dry-run` run only the check, on as many names as they're given. `wfctl arch agent-accept` runs the check and the write for its one record, and its output doesn't change.

## Diagram

![The baseline checks and writes each record in turn, and the decision checks them all before writing any](../drawings/756-accept-checks-before-writing.svg)

The decision has one more function and one more arrow than the baseline. In the baseline, one call runs both the check and the write, so the command can't wait for the other records. In the decision, the command makes two calls and decides between them whether to write. The boundary doesn't change: only the arch package changes a record file.

## Considered

- **The baseline, a loop over the single accept.** It's the smallest change. We didn't choose it because a failed check on the third record leaves the first two accepted.
- **Undo the earlier writes when a later one fails.** This would make the run all or nothing. We didn't choose it because the undo is another write that can fail, and it would remove `accepted` lines from an append-only `Log`. Every check has already passed by then, so a failure here should be rare.
- **Put the whole run in the arch package.** We didn't choose this because most of the check's code picks the wording for each refusal, and the arch package leaves that to the command. The arch package already has the part that must hold for every caller: `accept` refuses a record with problems.
- **Save the run's progress in a file.** We didn't choose this because each record's `Log` already says whether it was accepted, and a second copy could disagree with it.

## Consequences

- A failed check never leaves only some of the records accepted. A failed write still can, and the output names the accepted ones.
- If the process is killed between two writes, the command never lists the accepted and outstanding records. The missing count line shows that the run didn't finish, and each record's status shows whether it was accepted.
- If you add a new refusal, put it in the check. In the write, it could stop a run partway, and the dry run wouldn't report it.

## Verification

- A run with one good record and one bad one leaves both files unchanged and prints the bad one's problem.
- A run with two bad records prints both records' problems.
- A write that fails on the second of three records reports one accepted and two outstanding. The command it prints then accepts those two, and each record's `Log` has one new `accepted` line.
- A run that names a record and the one that supersedes it leaves the same files as two separate accepts in that order.
- A run that names an amended record after the one that supersedes it leaves both files unchanged.
- If the second record's text or drawing changes after its check, the run accepts the first, leaves the second unaccepted with the edit still in it, and says that the second changed.
- The tests for `check-accept` and `agent-accept` still pass, except the ones that use `--agreed`, since this change removes that option.

## Log

- 2026-12-15  proposed  — #756 level 3: the user chose to check every record before accepting any, with a final count and a way to resume after a failed write
