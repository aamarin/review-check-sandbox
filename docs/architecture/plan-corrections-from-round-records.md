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
3. **It checks that the history is complete.** Each review that ran has a `## Review` section with a time in `scans/plan-review.md`. If no round was recorded between one review and the next, the count is unknown. It's also unknown for every finding in the plan if any round file is lost, since that round may have held a link between two of them. A round file is lost if it's missing, can't be read, or was moved out of the folder. The count is unknown for the same reason if the latest report leaves out a finding that a saved round lists, or if a link names a finding that no round lists. A review from before the rule's first finding doesn't matter, so it's ignored once a saved round lists none of the related findings.
4. **It restarts after a reassessment.** The reassessment in `plan.md` sets a new baseline for the rule. It names the round it was written in and the corrections already made in that round. wfctl counts every correction after that point, including later ones in the same round. The earlier corrections stay in the round records, and wfctl still prints how many there were in all. An unrecorded review from before the baseline no longer matters. A lost round file or link still does.

The maintainer's answer and the count are separate. The answer settles what the agent does next, and only evidence settles the count. If evidence the count needs is missing, the count stays unknown after the maintainer answers, and wfctl doesn't rebuild the lost history. The evidence of the loss is kept: if the agent moves a damaged round file out of the folder, it adds a line to `plan.md` that names the lost round, and the line stays until the file is restored. The agent reuses the earlier answer while it covers every reason wfctl prints, and asks again only for a new reason.

For example, PR-001 is fixed, and then PR-002 is added with `Repeats: PR-001`. Fixing PR-002 brings PR-001 back. The rule has been corrected twice, so wfctl prints 2, and the agent reassesses before the third fix.

An unknown count is never printed as zero. wfctl prints it as unknown, with the corrections it did find and the reviews that have no record. The agent can recover a round by recording a report that's still on disk, or by restoring a round file from the spec store. If neither works, it escalates the finding to the maintainer, the way `/plan-review` already does for a decision only the maintainer makes.

This replaces the count in `design/1039-plan-repeats-counted-from-report.md`. The `Repeats` links and the rest of that record still apply, including what a security finding's reassessment leaves out.

## Boundary

![wfctl counts plan corrections from the saved rounds, and a missing round makes the count unknown.](drawings/plan-corrections-from-round-records-data-flow.svg)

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
- Finding a missed round from a gap in the round numbers. We didn't choose this because an unrecorded review leaves no gap.

## Consequences

The count needs no new file and no new field in the round records. The reassessment in `plan.md` gains one line naming its round and the corrections already made in it. wfctl prints that line for the agent to copy. If the line leaves a correction out, that correction still counts, so a mistake can only cost an extra reassessment. The agent records each fix before it counts for the next related finding, so fixes made in the same run count too.

A plan that was already under review when #1182 shipped has reviews with no record. Its older findings read as unknown, so the next fix to one of them waits for the maintainer unless the history can be recovered. Once the maintainer answers, the agent writes a reassessment, and the count covers only the corrections after its baseline. That count is known if the history it needs is complete. The agent never writes a reassessment to clear an unknown count before that answer.

A lost round keeps every count in the plan unknown, even after a reassessment, because wfctl can't tell which findings that round linked. For example, only the lost round said that PR-004 is the same defect as PR-001. A fix of PR-004 also counts toward PR-001, and wfctl can't see that. It prints "at least n", counted from the baseline. At "at least 2", the agent still reassesses first. This costs the maintainer one answer for each reason, and not one for each fix. It can also ask about a lost round that held no link.

If nothing on disk shows that a round or a finding is missing, wfctl can't detect the loss, and the count can be too low. For example, the latest round file disappears unnoticed, and the next review reuses its number.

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
