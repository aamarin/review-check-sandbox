---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, design-method
---

# wfctl counts plan corrections from saved review rounds

## Decision

Before the agent fixes a plan review finding, wfctl counts how many times that rule has already been corrected, using the round records in `findings/plan-review/`. If the count is two or more, the agent writes a reassessment before it makes another fix. If the count is unknown, the agent recovers the missing history or escalates to the maintainer, and makes no fix until then.

wfctl counts in four steps:

1. **It finds the related findings.** The reviewer links a finding to an earlier one of the same kind with `Repeats` in the report, and a record's `same_as` links two IDs for one finding. Every finding reachable through those links counts toward the same rule. A finding with no link counts alone.
2. **It counts corrections.** A finding is corrected in a round when it's `open` there, and either its recorded disposition is `applied` or `accepted`, or the next round that lists it says `fixed`. A finding first listed as `fixed` counts as one correction. Each finding counts at most once per round.
3. **It checks that the history is complete.** Each review that ran has a `## Review` section with a time in `scans/plan-review.md`. If no round was recorded between one review and the next, the count is unknown. It's also unknown for every finding in the plan if any round file is missing, incomplete, or changed, since that round may have held a link between two of them. wfctl finds those with a checksum list, described below. The count is unknown for the same reason if the latest report leaves out a finding that a saved round lists, or if a link names a finding that no round lists. A review from before the rule's first finding doesn't matter, so it's ignored once a saved round lists none of the related findings. If the times can't show whether a review ran before the starting round was saved, the count is unknown, as described below.
4. **It restarts after a reassessment.** The reassessment in `plan.md` sets a new baseline for the rule. It names the round it was written in and the corrections already made in that round. wfctl counts every correction after that point, including later ones in the same round. The earlier corrections stay in the round records, and wfctl still prints how many there were in all. An unrecorded review from before the baseline no longer matters, as long as the times show it ran before. A lost round file or link still does.

wfctl keeps the checksum list in `plan-review.rounds.json`, in the spec folder beside the report. Each save writes to the list twice:

1. Before it writes any round file, wfctl lists the number of the round it's saving and of every round already in the folder. A round it's about to write has no checksum yet.
2. After the files are written, wfctl adds their checksums.

If a save stops after the first write, the round's number is already on the list, so wfctl notices if its file is lost later. Before it counts or saves another round, wfctl compares every file with the list:

1. If a listed round has no file, the round is missing. wfctl never gives a listed number to another round, so the gap stays until the file is restored. A save that stopped before it wrote the file looks the same, since wfctl can't tell whether the file ever existed.
2. If a file's checksum doesn't match, the file is incomplete or was changed. The count is unknown, and wfctl saves no other round until the file is restored or moved out of the folder. An older copy of the same round counts as changed.
3. If a round has no checksum on the list, nothing shows that its file is whole. This is the case for every round saved before the list existed, for a save that stopped partway, and for every round if the list itself is lost. The next save lists the round's number, so losing the file after that still shows. wfctl never adds a checksum for it, because that would vouch for a file it can't check.

In all three cases, the count is unknown for every finding in the plan. Restoring the original file or list makes it known again. After a save that stopped partway, or for a round from before the list, there's nothing to restore, so the count stays unknown.

The checksum list shows that the saved rounds are whole. It can't show which reviews ran, and only the scan file does. wfctl matches the two by time, and a `## Review` heading has no seconds. This means that a review in the same minute as the starting round's save could have run before it or after it. In that case, the count is known only if every earlier review that could be the starting round's own is needed for another saved round. If one is left over, the count is unknown. For example, round 002 is saved at 10:10, and another review at 10:10 was never recorded. The count is unknown, since that review's fixes may be missing from it. The count is also unknown if that review's heading has an earlier time than one above it, since sections are only added at the end.

The maintainer's answer and the count are separate. The answer settles what the agent does next, and only evidence settles the count. If evidence the count needs is missing, the count stays unknown after the maintainer answers, and wfctl doesn't rebuild the lost history. The checksum list keeps the evidence of the loss, so the agent writes nothing to `plan.md` when it moves a damaged file out. The agent reuses the earlier answer while it covers every reason wfctl prints, and asks again only for a new reason.

For example, PR-001 is fixed, and then PR-002 is added with `Repeats: PR-001`. Fixing PR-002 brings PR-001 back. The rule has been corrected twice, so wfctl prints 2, and the agent reassesses before the third fix.

An unknown count is never printed as zero. wfctl prints it as unknown, with the corrections it did find and the reviews that have no record. The agent can recover a round by recording a report that's still on disk, or by restoring a round file from the spec store. If neither works, it escalates the finding to the maintainer, the way `/plan-review` already does for a decision only the maintainer makes.

This replaces the count in `design/1039-plan-repeats-counted-from-report.md`. The `Repeats` links and the rest of that record still apply, including what a security finding's reassessment leaves out.

## Boundary

![wfctl counts plan corrections from the saved rounds, and a missing or changed round makes the count unknown.](drawings/plan-corrections-from-round-records-data-flow.svg)

A solid arrow is a write or a result handed back, and a dotted arrow is a file read later. The red edge is refused: wfctl takes no count from the agent.

## Context

The shared method in `resolving-engineering-findings` stops a third correction of one rule until the agent reassesses the approach. For commits, `wfctl corrections` counts `Corrects` trailers. A plan fix has no commit, so `/plan-review` has the agent count the related findings that the report lists as `fixed`.

The report holds only each finding's current status. When a later fix brings back an earlier defect, the reviewer marks that finding `open` again, and the count goes down. In the example above, the rule was corrected twice, but the report shows one `fixed` finding. This means the third fix goes ahead with no reassessment.

The report also hides a fix that didn't work. If the agent fixes PR-001 and the next review still finds it open, that correction never appears as `fixed`.

#1182 now saves one record per review round, with each finding's status and what was decided about it. That history holds both cases. However, wfctl numbers the rounds in the order they're recorded, so a review nobody recorded leaves no gap in the numbers. #1182's own plan shows this: three reviews ran, and one round was saved.

## Direct baseline

The agent keeps counting, and reads the round files instead of the report. That needs no change to wfctl. However, the agent has to follow links across several files and notice a review with no record. When agents counted commit trailers by hand on #1167, they miscounted twice, which is why `wfctl corrections` exists.

## Owns truth

wfctl owns "how many times has this rule been corrected in this plan?". The agent shouldn't answer it, because the agent that made the fixes would be counting its own corrections, and it can't see a review that another session ran and didn't record.

The reviewer owns "is this the same kind of defect as an earlier one?". wfctl can't answer that, since it takes reading the plan. The agent that wrote the fix shouldn't, since calling a repeat a new problem would restart the count.

## Considered

- The reviewer writes a running count in the report, and each reviewer copies it forward. We didn't choose this because it's a counter someone maintains by hand, and one wrong copy carries into every later round.
- The agent's `rule` name on each record, matching how commits are counted. We didn't choose this because the agent would decide which of its own fixes count together, and the field is left out of a security finding's record.
- Counting only findings that go from `open` to `fixed`. We didn't choose this because a fix that didn't work wouldn't count, so an agent could make three failed corrections with no reassessment.
- Counting each review round once, however many related findings it fixed. This is closer to how commits are counted. We didn't choose this because the accepted record already counts each finding, and counting rounds would delay the reassessment.
- Reassessing on an unknown count and then going ahead with the fix. We didn't choose this because the agent would be approving what could be a third correction without knowing what the earlier ones were.
- Comparing each round with the other files that name its findings: the report, the rounds around it, and the scan file. This was the approach until 2026-12-16. We stopped using it because two fixes in a row each left another kind of damage that gave a known count that was too low, such as a removed decision in an earlier round.
- A checksum inside each round file. We didn't choose this because a deleted round takes its checksum with it, and an older copy of a round still matches its own.
- A checksum inside each round file that also covers the round before it. We didn't choose this because nothing covers the latest round, so a deleted or older copy of it goes unnoticed.
- Adding checksums for the rounds that already exist. We didn't choose this because a round that's already damaged would then pass the check.
- Listing a new round only after its file is written. This was the approach until the #1190 security review. We stopped using it because a save that stopped in between left a round with no number on the list. If its file was then lost, the count was known and too low.
- Taking the number off the list again when a save fails. We didn't choose this because a process that's killed never runs that step, and the number is what shows the loss.
- Ignoring every review up to the minute of the starting round's save. This was the approach until the acceptance review of PR #1258. We stopped using it because a review missed in that minute gave a known count that was too low, even zero.
- Saving each round with the review it belongs to. This would also remove the false alarm when two saved reviews share a minute. We didn't choose this for #1190 because it changes what a round file holds, and #1228 covers it.
- Finding a missed round from a gap in the round numbers. We didn't choose this because an unrecorded review leaves no gap.

## Consequences

The count needs one new file, the checksum list, and no new field in the round records. The comparisons with other files and the `Lost round` line in `plan.md` are removed. The reassessment in `plan.md` gains one line naming its round and the corrections already made in it. wfctl prints that line for the agent to copy. If the line leaves a correction out, that correction still counts, so a mistake can only cost an extra reassessment. The agent records each fix before it counts for the next related finding, so fixes made in the same run count too.

A plan that was already under review when #1182 shipped has reviews with no record. Its older findings read as unknown, so the next fix to one of them waits for the maintainer unless the history can be recovered. Once the maintainer answers, the agent writes a reassessment, and the count covers only the corrections after its baseline. That count is known if the history it needs is complete. The agent never writes a reassessment to clear an unknown count before that answer.

A plan with rounds saved before the checksum list existed reads as unknown for good, even after a reassessment. wfctl still prints "at least n", and the maintainer answers once for that reason. A plan whose first round is saved after the change isn't affected.

A lost round keeps every count in the plan unknown, even after a reassessment, because wfctl can't tell which findings that round linked. For example, only the lost round said that PR-004 is the same defect as PR-001. A fix of PR-004 also counts toward PR-001, and wfctl can't see that. It prints "at least n", counted from the baseline. At "at least 2", the agent still reassesses first. This costs the maintainer one answer for each reason, and not one for each fix. It can also ask about a lost round that held no link.

wfctl can't detect four kinds of loss, and the count can then be too low:

1. The whole spec folder goes back to an earlier copy, so the rounds, the list, and the report all agree with each other.
2. A plan has only one saved round, and that round and the list are lost together.
3. Someone edits a round and writes a matching checksum to the list. The list detects accidents, and it isn't a security control.
4. A save stops before it writes anything. The files are unchanged, so the count leaves out the fix that save was recording until the agent records it again.

A save that stops partway makes every count in the plan unknown for good, even if it's run again and succeeds. This means the maintainer answers once for that reason, as with a lost round.

An unknown count never allows another fix by itself. `wfctl corrections --plan` exits 1 and says not to read it as zero, and `/plan-review` has the agent make no fix until the maintainer answers, whether auto-approve is on or off. wfctl doesn't block an edit to `plan.md`, so an agent that ignores the command can still make one.

An unrecorded review from before the baseline can still cost a question. If the starting round was saved in the same minute as its own review, the files look the same whichever of the two reviews was missed. wfctl says the count is unknown, and the maintainer answers once. The next reassessment then starts from a later round. If each round named its own review, wfctl could tell the two apart, and #1228 covers that.

If the agent records a round late, after the next review has started, wfctl treats the earlier review as unrecorded. This can cost an extra question to the maintainer, and never skips a reassessment.

The third fix can be to the test plan alone. The agent still writes the reassessment in `plan.md`, so a revise run is allowed to edit that section for a finding that cites only `test-plan.md`.

The count still depends on the reviewer linking a repeat. If the reviewer misses one, the finding counts alone, as it does today.

#1224 counts review rounds to decide whether another review is allowed. That's a separate count, and this one doesn't change it.

## Log

- 2026-12-15  proposed    — #1190 gap 10: a reopened finding lowered the count, so a third fix could go ahead with no reassessment
- 2026-12-15  proposed    — #1190: an unknown count is recovered or escalated, as the issue now requires
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/plan-corrections-from-round-records-data-flow.svg sha256:365f9a50f089
- 2026-12-15  amended     — #1190 plan review: a reassessment also names the corrections already made in its round, so later ones in that round start a new count and the earlier history stays
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/plan-corrections-from-round-records-data-flow.svg sha256:365f9a50f089
- 2026-12-15  amended     — #1190 plan review: the maintainer's answer settles what the agent does and not the count, so a count with a link that may be lost stays unknown after a reassessment, and the agent reuses an answer that still applies
- 2026-12-15  amended     — #1190 testing review: any lost round file makes every count in the plan unknown, instead of a list of signs that a link was lost, and a line in plan.md keeps the evidence of a moved file
- 2026-12-16  accepted    — approved at the permission prompt · drawing drawings/plan-corrections-from-round-records-data-flow.svg sha256:365f9a50f089
- 2026-12-16  amended     — #1190 code review: wfctl keeps a checksum list of the saved rounds, so a damaged, incomplete, or missing round makes the count unknown, in place of comparing each round with other files
- 2026-12-16  accepted    — approved at the permission prompt · drawing drawings/plan-corrections-from-round-records-data-flow.svg sha256:6459ea7beb21
- 2026-12-16  amended     — #1190 security review: a save lists every round's number before it writes any round file, and adds the checksums last, so a round left by an interrupted save can't be lost unnoticed
- 2026-12-16  accepted    — approved at the permission prompt · drawing drawings/plan-corrections-from-round-records-data-flow.svg sha256:6459ea7beb21
- 2026-12-17  amended     — #1190 acceptance review: a review whose time can't show that it ran before the starting round was saved makes the count unknown, instead of counting as an earlier one
- 2026-12-17  accepted    — approved at the permission prompt · drawing drawings/plan-corrections-from-round-records-data-flow.svg sha256:6459ea7beb21
