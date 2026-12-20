---
description: Review the feature's plan.md against its spec and design records before tasks, or revise plan.md against the BLOCKER and undecided MAJOR findings the last review left open, either in a run of its own or as the continuation of a review that left no BLOCKER open, and record each review in a scan file in the spec folder.
allowed-tools: Read Glob Write Edit Bash(wfctl status*) Bash(wfctl feature-paths*) Bash(wfctl state-dir*) Bash(wfctl issue create*) Bash(wfctl report-block issue-create*) Bash(wfctl report-block issue-comment*) Bash(wfctl report-block issue-edit*) Bash(wfctl issue search*) Bash(wfctl issue comment*) Bash(wfctl issue edit*) Bash(wfctl issue label*) Bash(git hash-object*) Bash(git diff --no-index*) Bash(wfctl check security-findings*) Bash(wfctl corrections --plan*) Bash(cp*) Bash(mkdir*) Bash(date -u*) Bash(cat *) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(wfctl arch context*) Bash(wfctl review findings*) Bash(wfctl scope check*) Bash(wfctl scope save*) Bash(wfctl scope record*) Bash(wfctl ask*) Bash(sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' -e '/^## Implementation$/,$d')
---

## User Input

```text
$ARGUMENTS
```

You **MUST** consider the user input before proceeding (if not empty).

This command runs in one of three modes, and section 1 chooses which:

1. A **review** first settles what the last report left undecided, which can
   edit `plan.md`. Section 3 lists everything a run may write. The review then
   runs the testing review, which reads the test plan and writes `testing-review.md` and the test plan's `Assessment` section. It then
   reads the plan with the `plan-review` method and writes three things: the
   report, a byte copy of the plan it read, and one section of the scan file.
2. A **revision** edits `plan.md` against the open BLOCKER findings and the
   undecided MAJOR findings the last review left. It runs when section 1
   chooses it, or as the continuation of a review run whose report has no
   open BLOCKER (section 8). When a finding also cites `test-plan.md`, it runs
   `/test-planning` for that half.
3. A **scan** writes the scan file section the last review should have left,
   from that review's report, and runs no review.

On a `done` pass where nothing changed since the last review, the run is none
of the three. It reviews nothing, writes nothing, and hands back.

The method lives in the `plan-review` skill and names no pipeline. Everything
below is what this pipeline adds to it: which mode a run is in, where the files
go, and the scan file. The split is `plan-review-boundaries`.

**Finish section 1 before reading anything else.** Do not open the
`plan-review` skill, even alongside this file, until section 1 has chosen the
review mode. A revise run never reads that skill.

## 1. Which run this is

Run `wfctl feature-paths` and read `REPO_ROOT` and `FEATURE_DIR` from its
output. Do not build the feature directory from the branch name, since it can
resolve outside the working tree.

Run `wfctl status --json`. Take the entry in `steps` whose `name` is `plan`, then
the entry in its `sub_steps` whose `name` is `plan-review`, and read that entry's
`state` and `annotation`. From the same payload, read `auto_approve`. Anything
other than `true`, including an absent key or a failed command, means
auto-approve is off, and section 3's approval step reads it. Choose the mode
from this table:

| The pass reads | Mode |
| --- | --- |
| `in_progress` or `done`, annotation `no scan file`, `scan file has no verdict`, or `scan file has no coverage rows` | scan |
| `in_progress`, annotation `N BLOCKER findings open`, every checked input row matches its file now, every open BLOCKER either waits on a person or has a `rejected` entry at the current `plan.md` identity, and no undecided MAJOR is open | none: name the rejected BLOCKERs and who each waiting one waits on, as section 3 says, write nothing, and stop without handing back |
| `in_progress`, annotation `N BLOCKER findings open`, every checked input row matches its file now, every open BLOCKER that cites `test-plan.md` also cites `plan.md`, waits on a person, or has a counting `rejected` entry, no open BLOCKER without a counting `rejected` entry has a recorded answer to its `Waits on` line, and either (a) an open BLOCKER neither waits on a person nor has a `rejected` entry at the current `plan.md` identity, or (b) an undecided MAJOR is open | revise |
| `in_progress`, annotation `N BLOCKER findings open`, and an open BLOCKER that neither waits on a person nor has a counting `rejected` entry cites `test-plan.md` and not `plan.md` | review |
| `in_progress`, annotation `N BLOCKER findings open`, and an open BLOCKER whose `Waits on` line has its recorded answer has no counting `rejected` entry | review |
| `in_progress`, annotation `N BLOCKER findings open`, and a checked input row does not match its file now | review |
| `in_progress` with no annotation, or with `no review recorded`, `the review records no plan.md identity`, `stale; plan.md changed since the review`, or `the review records no BLOCKER count` | review |
| `done` with no annotation, every checked input row matches its file now, no testing review is owed, and no undecided MAJOR is open | none: say nothing changed since the last review, write nothing, and hand back |
| `done` with no annotation, every checked input row matches its file now, no testing review is owed, and an undecided MAJOR is open | revise |
| `done` with no annotation, and a checked input row does not match its file now or a testing review is owed | review of the same plan, which the method runs as a re-review when the plan copy matches and in full otherwise |
| `skipped`, `pending`, or no `plan-review` entry at all | review |

The handoff is `$(wfctl state-dir)/session-summary.md`, and its `rejected`,
`stands`, and `deferred` entries are the lines under `## In Flight` that
section 3 writes. An entry belongs to an open finding only when its feature is
the last folder of this run's `FEATURE_DIR`, and its ID and title both match
that finding in the report. A reused branch name gets the earlier branch's
handoff, and IDs are unique only within one feature, so another feature's
`PR-001` must not carry its ruling over to this one. An entry whose ID matches but whose title
doesn't is about a different finding, so it doesn't count, and you tell the
user about it instead of applying it.
If the maintainer has said a rejected BLOCKER stands, replace its line with the
`stands` line before choosing, as section 3 describes. Take the current
identity from `cat plan.md | git hash-object --stdin` in `FEATURE_DIR`. A
`rejected` entry for an older identity doesn't count, since the plan has
changed since that rejection. A `stands` entry counts whatever the `plan.md`
identity, since it records the maintainer's ruling on the BLOCKER and not on
one version of the plan. A BLOCKER with a `stands` entry has no `rejected`
entry, so it chooses revise.

A `rejected` entry counts only at the `plan.md` identity it names, whether it
is for a BLOCKER or a MAJOR, so a rejected MAJOR is checked again after any
edit to the plan. A `deferred` entry counts at any identity, since the
follow-up issue it names holds the finding whatever the plan now says.

An *undecided* MAJOR is a MAJOR finding whose status in the report is `open`
and that has no counting `deferred` or `rejected` entry and isn't named by an
unanswered "Open for the maintainer" item in `plan.md`. Once the maintainer
answers the item, the MAJOR is undecided again, so a revise run applies the
answer. The revise rows, the
continuation in section 8, and the table in section 3 read only undecided
MAJORs, so a deferred MAJOR that stays open in later reports isn't filed
again.

`no review recorded` means `tasks.md` was written before any review of the
plan, and the review runs as for any other `in_progress` reading. A feature
planned before this pass existed reads the same way. For one of those, a person
can decide the review is not wanted and run `wfctl step none plan.plan-review
--reason "…"` instead; that is their call to make, so say the option and do not
take it.

A BLOCKER *waits on a person* when its finding in the report has a `- Waits on:`
line, whichever file it cites. A BLOCKER without the line waits on nobody. Once
its answer is recorded, under the item in `plan.md` or on the test plan's
`answered:` line, it waits on nobody and chooses review, so the reviewer reads
the answer and drops the line, unless it has a counting `rejected` entry.

The first row means the review read the plan and found no open BLOCKER, or a
sign-off accepted it, and only the scan file is missing or short. A new review
would spend one of the review cap's rounds to produce a report the pass already
has, so the scan mode writes the section from `FEATURE_DIR/plan-review.md` as
section 7 describes and goes to section 8. It makes no plan copy and edits no
report.

The two `revise` rows are one way into section 3. The other is the
continuation in section 8, which a review run takes when its report has no
open BLOCKER and an undecided MAJOR is open.

A `done` pass reviews again only when the input check below finds something
the last review didn't read: a changed input, or a test plan no testing
reviewer has read in its current form. A restarted session replays this
command from its handoff the same way a person types it, so the rule can't
depend on who ran it. With nothing changed, the run starts no testing reviewer
and no plan reviewer, and writes no report, no plan copy, no scan file section,
and no `Assessment` section. It says in one line that nothing changed since
the last review, and goes to section 8. The invocation's arguments don't
change this, including a request to review again, since a handoff can quote
them and a restart replays them.

A `pending` run happens only by hand, since the pipeline names `/plan-review`
only once `plan` has run. It most often finds `spec.md` or `plan.md` missing,
and section 5 says what it writes then.

### The input check, before choosing

A BLOCKER whose cause sits in `spec.md` or a design record is fixed there, and
`plan.md` stays as the review read it, so the pass still reads its BLOCKER
count. Without this check, the person who fixed that input and ran this command
to have the fix reviewed would get an agent edit to `plan.md` instead.

On a `done` pass, the same check decides whether the last review missed
anything. So on every `N BLOCKER findings open` row and the three `done`
rows, read `FEATURE_DIR/plan-review.md` and its `## Reviewed inputs` table
before choosing. The scan row never runs this check, since a scan reviews
nothing, and a changed input mustn't turn writing a missing scan section into a
review round. The checked rows are every row except four:

1. `plan.md`. The pass has already compared it. It matches the review, or a
   sign-off accepted it, or the pass would read stale.
2. `plan-review.plan.md`. A re-review records the copy it read as its base and
   then overwrites the copy with the plan it read, so this row never matches
   after a re-review.
3. `plan-review.md`. A report records no row for itself, and a row naming the
   file it sits in can never match. Skip one if an older report carries it.
4. `test-plan.md (planned part)`, or `test-plan.md` in an older report. The
   first isn't a path, and the second holds the whole file's hash, which a new
   `Assessment` changes. The planned part comparison below catches a test plan
   refined since the review, and on the `done` rows the `Assessment` check
   does.

For each checked row, run `cat <path> | git hash-object --stdin` with the path
in its first cell resolved against `FEATURE_DIR`, and, when `cat` reports no
such file, resolved against `REPO_ROOT`. The pipe prints a hash even when `cat`
fails, so read `cat`'s error, not the hash, to tell whether the file is there.
No file at both is how a gone or still-absent file shows itself, not an error.
The row does not match when any of these is true:

1. The hash differs from the row's second cell.
2. The row recorded an identity, and the file is now gone.
3. The second cell says `absent`, and the file now exists.
4. The second cell is neither 40 lowercase hex characters nor `absent`.

On the `done` rows, a report with no `## Reviewed inputs` table, or with no row
left to check once the four above are skipped, counts as changed. A sign-off
can leave a `done` pass over a report like that, and with nothing compared
there's no evidence the inputs are unchanged.

On the `N BLOCKER findings open` rows, compare the test plan's planned part,
its text above the first `## Assessment`, `## Open clarifications`, or
`## Implementation` line, with the `test-plan.md (planned part)` row of
`FEATURE_DIR/testing-review.md`.
Recompute it in `FEATURE_DIR` with:

```bash
cat test-plan.md | sed -e '/^## Assessment$/,$d' -e '/^## Open clarifications$/,$d' -e '/^## Implementation$/,$d' | git hash-object --stdin
```

Where you can't `cd` into `FEATURE_DIR`, give `cat` the plan's full path
instead. The bytes are the same, so the id is too.

A different id means the test plan was refined after the testing review read
it, and that chooses review. When `testing-review.md` is missing, as for a
feature reviewed before the testing review shipped, there is nothing to
compare, and that also chooses review, so the first run after the upgrade gets
a testing review. The exception is a `FEATURE_DIR/scans/plan-review.md` whose
`Testing adequacy` row in the file's last `## Review` section reads
`Deferred (testing review did not run: …)`, unless its reason is that no
reviewer could start. The testing reviewer couldn't run last time and would
fail again, so the other rows decide, and revise can still fix the plan's own
findings. A reviewer that couldn't start may start in this session, such as the
new session a person started for it, so that reason chooses review. Section
6 says when the session that wrote the plan stops instead. A match leaves the
other rows to decide, so revise is still chosen when every row matches.

On the `done` rows, a testing review is owed unless the test plan's
`Assessment` section has a `Reviewed: test-plan.md (planned part) <id> on
<timestamp>` line and `<id>` equals the planned part, recomputed as above. This is
the check `/speckit.implement` runs before its first task. Every other state
means no testing reviewer has read the current test plan, and chooses review:
a missing `test-plan.md` or `Assessment`, a pending line, the older
`Reviewed: plan.md` line, or an id that doesn't match. A testing reviewer that
couldn't start leaves `Assessment` as it was, so the same check finds that
case too. The `done` rows read neither the `testing-review.md` row nor the
`Testing adequacy` row. Either one can say the review ran while `Assessment`
names an older plan, and then this command would hand back while implement
stopped and named `/plan-review` again, so neither command would move the
pipeline.

One row that does not match means review. Carry the paths of the inputs that did
not match into the review, which names them in its review scope, re-reads each
one in full, and reviews the whole of `plan.md` against it, since the plan diff
may be empty.

An open BLOCKER that cites `test-plan.md` and not `plan.md` also means review,
unless it waits on a person or has a counting `rejected` entry. Reviewing the
same files again wouldn't change either of those. An open BLOCKER whose
`Waits on` line now has its recorded answer means review too, whichever file it
cites, unless it has a counting `rejected` entry.
A finding carried from the testing review cites `test-plan.md` in its
evidence (section 4), so an open one routes the same way.
A revise run can't clear a BLOCKER about the test plan alone, so without this
rule it would repeat until the stall count stopped the pipeline. The review refines the test plan before it starts, as
section 4 says, and the review cap stops a run whose refinement leaves the gap
in place.

On the `N BLOCKER findings open` rows, a check that misfires can only choose
review, which costs one more run where a revision was due. On the `done` rows, a
false match skips a review that was owed. That's why anything the check can't
compare counts as changed there. The check needs no grant beyond `cat`,
`git hash-object`, and the planned part's `sed`, and runs the same way
attended or not.

The bytes go through `cat` because the spec folder can be another worktree,
and the worktree guard refuses `git hash-object <path>` on a file there.
`--stdin` applies no filter, so it prints the same id as `git hash-object
--no-filters <path>`.

## 2. The method, for the review mode only

Read `.agents/skills/plan-review/SKILL.md` (or `../skills/plan-review/SKILL.md`
relative to this file, if `.agents/skills` isn't present) for the complete
review method, and follow it with the names and paths sections 4 and 5 give.

A revise run does not read the `plan-review` skill. The method never edits what it reviews,
never iterates until its findings clear, and never hands control on, and a
revision does all three. Keeping the revision out of the method is what keeps
those three rules true.

## 3. The revise mode

Reached when section 1 chooses a `revise` row, or through the continuation in
section 8 after a review run.

Before you recommend or make any fix, read these two:

1. `.agents/skills/resolving-engineering-findings/SKILL.md`. A revise run skips
   the `plan-review` skill. That rule doesn't cover this skill, which says how to
   judge and settle each finding.
2. `FEATURE_DIR/scans/plan-review.md`, for the correction history. Check that
   every earlier review has a section, and that each one after the first has a
   `From fixes` line.

Say in your reply how many material defects earlier corrections caused, or that
the history is incomplete. At two, or when you can't recover missing history,
reassess the delivery before any fix, as "When corrections have caused two material
defects" in that skill's `references/delivery-convergence.md` says.

That count covers every rule. `wfctl corrections --plan` counts the fixes of one
rule, and "A defect that keeps coming back" below decides what its count means.
If its count is unknown, that stops the fix and the reassessment of that rule. It
doesn't hold back the delivery reassessment.

Then take these steps:

1. Read `FEATURE_DIR/plan-review.md`, and take each finding under `## Findings`
   whose priority is BLOCKER and whose status is `open`, and each undecided
   MAJOR (section 1). This mode takes BLOCKER and MAJOR findings only. A MINOR
   finding stays recorded in the report, and this mode gives it no
   disposition (#1184).

   Assess every open finding for materiality, whatever its priority, by step 2
   of the findings skill, and say the result in your reply. Group the nonmaterial
   ones in one line when they share a reason. Name each material MINOR on its
   own, with what it breaks, so the user can decide about it.
2. Check each such finding before editing, by
   `.agents/skills/resolving-engineering-findings/SKILL.md`. Its checking,
   materiality, and disposition steps apply to BLOCKERs and MAJORs alike, and
   its commit trailers don't. Edit `FEATURE_DIR/plan.md` so that each
   BLOCKER's evidence no longer holds, following its suggested response where
   it gives one.

   For an undecided MAJOR, the materiality step decides what happens:

   1. A material MAJOR is fixed in `plan.md`, or put to the user when the fix
      needs a decision this run can't make.
   2. A nonmaterial MAJOR is deferred or rejected. To defer it, file a
      follow-up issue through `.agents/skills/writing-an-issue/SKILL.md`, then
      append `deferred: plan review <feature> <ID> "<title>" to #<n>` under
      `## In Flight`, with `<n>` the issue it filed. To reject it, append the
      `rejected` line below, with the check that settled it.
   3. A security MAJOR is fixed in this round or put to the user. This run
      never defers or rejects one alone.

   A rejected MAJOR doesn't make the run stop instead of handing back. Only
   rejected BLOCKERs do that. Before acting on any MAJOR, follow the approval
   step below.

   A BLOCKER the check doesn't bear out is `rejected` with the check that
   settled it, and this run's first edits leave it out. Don't clear it
   yourself either. The plan's author rejecting its reviewer's BLOCKER isn't
   an independent review, so don't run `wfctl step sign-off` for it. Instead,
   once this run's edits are done, run each rejected BLOCKER's check again
   against the edited `plan.md`, since an edit for another BLOCKER can make
   it hold. A BLOCKER that holds now is no longer rejected, so edit for it
   like any other BLOCKER. That edit can make another rejected BLOCKER hold,
   so repeat the pass until it edits nothing. Each pass either edits for at
   least one rejected BLOCKER or ends the loop, so it ends. For each one
   still rejected, append one line under
   `## In Flight` in `$(wfctl state-dir)/session-summary.md`, as
   `rejected: plan review <feature> <ID> "<title>" at plan.md <identity>:
   <the check and its result>`. `<feature>` is the last folder of the
   `FEATURE_DIR` that `wfctl feature-paths` prints, `<title>` is the finding's
   heading in the report after its ID, and the identity comes from `cat
   plan.md | git hash-object --stdin`. If the file or its `## In Flight`
   heading is missing, add it. Then tell the user. The maintainer decides
   whether to sign off the plan with the rejection as the reason (using `wfctl
   step sign-off plan.plan-review`), or to say the BLOCKER stands. If it
   stands, whichever session hears the ruling replaces its line with `stands:
   plan review <feature> <ID> "<title>": <who said so, and where>`. A revise
   run edits `plan.md` for a BLOCKER with a `stands` entry, without rejecting
   it again.
3. This run may write these, and nothing else:
   1. `plan.md`, with its `## Reassessment` section and its "Open for the
      maintainer" items. For a finding that cites `test-plan.md` and not
      `plan.md`, the reassessment and the item are the only edits to `plan.md`,
      and both go in before `/test-planning` runs.
   2. The test plan's `answered:` line, and the one `plan.md` row of the test
      plan's `Inputs` table that "A decision only the maintainer makes" names.
      `/test-planning` makes every other edit to that file.
   3. The handoff's `rejected`, `stands`, and `deferred` lines under
      `## In Flight`.
   4. The follow-up issues a deferral files.
   5. The round records, through `wfctl review findings`.
   6. The agreed scope's three files, through `wfctl scope`, when the findings
      skill has you save the scope or record a decision about it.

   Reading an input a finding cites, such as
   the requirement in `spec.md`, is fine. Leave the report, the plan copy, the scan
   file, `spec.md`, `design.md`, the design records, and every other planning
   artifact exactly as they are.
   A BLOCKER, or a MAJOR this run fixes, that cites both `plan.md` and
   `test-plan.md` is the one exception: edit `plan.md` for its `plan.md` half,
   and run `/test-planning` with that finding's ID for the test plan's half. An undecided MAJOR that cites
   `test-plan.md` and not `plan.md` goes to `/test-planning` with that
   finding's ID, and this run edits `plan.md` for none of it, except its
   reassessment and its "Open for the maintainer" item. It needs a
   reassessment when the count calls for one, and an item when the finding
   needs a decision only the maintainer makes, such as one whose `Decides`
   names the maintainer. Add both before running `/test-planning`, so the test
   plan records the edited `plan.md`.
4. Do not run `setup-plan.sh`, and do not run `/speckit.plan`. `setup-plan.sh`
   copies the plan template over `plan.md`, which deletes the plan this run is
   revising.
5. A finding whose cause is outside `plan.md`, such as a requirement in
   `spec.md` that contradicts a design record, is one this run cannot fix. Leave
   it, and say which finding it is, where its fix belongs, and that a person
   fixes it there and runs `/plan-review` again, which then reviews because an
   input changed. An open BLOCKER that waits on a person is another
   finding this run can't fix. Leave it, and say who it waits on.
6. Do not review the edit. A fix makes the pass read stale, and the next run
   reviews it with the method, in a fresh context where the host allows one
   (section 6), and counts toward the review cap of 3. A run that only
   deferred or rejected MAJORs leaves `plan.md` unchanged, so the pass reads
   `done` and the plan goes on to tasks with no extra round.
7. Record what this run decided about each finding, as *Record each round's
   findings* says. A fix is recorded as soon as it's made, and the other
   decisions before the run ends. Do this even when the run only deferred or rejected
   findings and left `plan.md` unchanged.
8. Go to section 8.

### A defect that keeps coming back

Before each fix, run `wfctl corrections --plan <ID>` with the finding's ID. It
counts the earlier fixes of every finding that shares the rule, including a fix
of a finding that has since reopened, and no other count decides this. What it
prints decides what to do next:

1. **Fewer than two:** make the fix.
2. **Two or more:** write the reassessment first, then make the fix.
3. **Exit 1:** the count is unknown, and the command names what's missing. Make
   no fix, and write no reassessment yet. If it says the report has no saved
   round, record the report and count again. Otherwise, recover what's missing,
   such as by putting back a round file that was moved, or follow "When the
   count is unknown" below. If `wfctl store specs` pushed the file, the
   maintainer can restore it from the spec store.

Record each fix as soon as it's made, as *Record each round's findings* says,
before counting the next finding. Never fix two findings of one rule in one
step, since the second one's count would leave out the first one's fix.

When the count reaches two, write the reassessment before the third fix. Add a
`## Reassessment` section at the end of `plan.md` if it has none, with one
`### <first ID in the family>` subsection holding the five answers from
`.agents/skills/resolving-engineering-findings/references/reassessment.md` and
the choice of continue, redesign, or escalate. Write it before the approval
table, so the table's row can carry its choice. Also copy the `- Round:` line the
command prints under its heading, exactly as printed, and add nothing to it. It
reads `- Round: 002` when that round holds no fix of this rule yet, and
`- Round: 002, after PR-004` when it does. The next count starts from that line,
and without it the command keeps asking for the same reassessment. If a later
count says that line names a finding with no correction in its round, it was
copied wrong. Put back the line the command printed before the reassessment, and
count again. Don't use the line it prints now, since that one leaves out the
fixes made since. If you can't tell what it first printed, ask the maintainer.
If auto-approve is off and the finding is a MAJOR, write the five answers and the choice into the table's
row instead, and add the section to `plan.md` once the user answers, since an
attended run edits `plan.md` for no MAJOR before the user answers. A BLOCKER
has no row in the table, so its reassessment goes into `plan.md` before the
third fix in either mode. With auto-approve off, a reassessment that comes due after
the user answered the table gets its own row and answer before that fix. A
finding that is deferred or rejected owes no reassessment, since nothing is
fixed a third time.

**When the count is unknown,** look for the maintainer's recorded answer, under
the item in `plan.md` or on the test plan's `answered:` line. If it covers every
reason the command prints, apply it and don't ask again. A new reason needs a
new answer. If there's no such answer, ask the maintainer, as "A decision only
the maintainer makes" says. Once the answer is recorded, write the reassessment
with the `- Round:` line the command prints, and never before. A lost round or
link keeps the count unknown even then. The answer covers it, so go by the
number the command prints: "at least 2" still means a reassessment before the
next fix.

wfctl keeps a checksum for each saved round in `FEATURE_DIR/plan-review.rounds.json`,
so it can tell when a round is missing or was changed. Never edit, delete, or
rebuild `plan-review.rounds.json`, and never edit a round file.

If a round file is damaged and can't be restored, ask the maintainer what to do with
it, since `wfctl review findings` saves no other round while it's there. It
lists the round's number even when it refuses, so run it before you move the
file out, if they have you do that. The count then stays unknown, so `plan.md`
needs no note about it. A round saved before wfctl kept checksums has none, and
the count stays unknown. If wfctl can read its file, it blocks no save, so leave
it where it is.

wfctl keeps the decisions already in a round while its file exists. If the
latest round's file was lost and you record its report again, put every
decision already made on it in the table. If you can't establish those, treat
it as missing history and ask the maintainer.

A security family's subsection follows the rule under "What a security finding
puts in the plan files", below.

Item 3 of those answers reads the earlier findings in the family, and the
plan identities in the `Reviewed` lines of the earlier sections in
`FEATURE_DIR/scans/plan-review.md`. The report keeps only the latest review's
identities, and plan edits aren't commits, so git has no history of them. A
redesign that moves a boundary or changes an accepted record goes to
`.agents/skills/design-levels/SKILL.md` before any other edit to `plan.md` for
the finding. An `escalate` choice goes to the maintainer, as
"A decision only the maintainer makes" says.

### Approving MAJOR dispositions

Read `auto_approve` from `wfctl status --json` again before this step, and
read it the way section 1 does. The third plan review turns auto-approve off
while the pass is outstanding, so the value section 1 read before the review
can be out of date.

If auto-approve is off, show the user one table before acting, with a row for
each undecided MAJOR: the finding, the proposed disposition, and the reason or
check behind it. BLOCKERs stay out of the table, since the steps above edit
for them without asking. Act on no row until the user answers. The user
answers each row in one of three ways:

1. Accept: act on the row as proposed.
2. A different disposition: act on that one instead.
3. "Stands": treat the finding as material, and fix it or ask how.

If the user hasn't answered yet, end the turn with the table and don't hand
back. The next turn acts on the answer.

When a reassessment was written for a finding, its row also carries the
reassessment's choice, and the agent waits for the user's answer before acting
on that choice.

If auto-approve is on, set each disposition without asking, except a decision
only the maintainer makes, which the next step reserves. The PR body doesn't
list dispositions until #1159's finding record exists. Until then, each one
stays traceable in an artifact that outlasts the session: the finding stays
in `plan-review.md` under its ID, a deferral is a filed issue, and a
reassessment is the `## Reassessment` section of `plan.md`. `wfctl store
specs` keeps both files on `specs-trunk`. A rejected MAJOR's check is in the
round's record, which `wfctl store specs` pushes, and in the handoff line,
which `wfctl store state` pushes. Mark a security finding in the table, as
*Record each round's findings* says, so wfctl keeps its details out of the
record unless the trunk lets it store them. Until then, keep them out of the
handoff line too.

### A decision only the maintainer makes

wfctl holds the pass only on an open BLOCKER, so this step turns each decision
only the maintainer can make into one, whatever the approval mode:

1. When this run puts a finding to the maintainer, or a reassessment chooses
   `escalate`, and the conversation holds no answer, add an item to
   `plan.md`'s "Open for the maintainer" section. The item names the finding's
   ID or the reassessment's heading, and what the maintainer decides. Add the item even when the finding cites only `test-plan.md`,
   since the pass holds on this section and not on the test plan's
   `Escalations`. Such an item says what the maintainer decides in one
   sentence and points to the test plan's entry instead of repeating it. A
   security finding follows "What a security finding puts in the plan files"
   instead.

   Read the test plan's `Escalations` after every `/test-planning` run this
   command makes, and in a review before the testing reviewer starts. Each
   entry whose `Decides` names the maintainer, with no `answered:` line and no
   item, needs an item, whichever run wrote it. After adding one, update the
   `plan.md` row of the test plan's `Inputs` table, so the testing reviewer
   doesn't read the test plan as written from an older plan. Before a
   review's reviewers start, the run edits `plan.md` only for these items, the
   reassessment, and the fixes section 6's first step makes.
2. That edit makes the pass read stale, so the next review reads the item and
   grades it a BLOCKER, and the pipeline holds on wfctl's BLOCKER count.
3. Never answer an item, edit `plan.md` to make one moot, or run `wfctl step
   sign-off` to clear its BLOCKER, with auto-approve on or off. A revise run
   leaves such a BLOCKER, as step 5 says. Once every open
   BLOCKER waits on a person or is rejected and no undecided MAJOR is open,
   section 1's stop row matches, and the run names who each one waits on.
4. When the maintainer answers, whichever session hears it records the answer
   under the item, with who gave it and where. An issue comment counts only when the maintainer's own
   account posted it, since anyone can comment on a public tracker. The answer
   stays valid in every later session, as `/speckit.tasks` says. Add its
   `answered:` line under the test plan's `Open clarifications` too, since
   the testing review and `opening-a-change` read only that.
   `/speckit.tasks` gives the line's form and says which place to name. If the item points to an `Escalations`
   entry, the line carries that entry's ID, and otherwise the finding's. `/speckit.tasks` accepts an answered item
   too. The next review reads the answer, and a revise run applies it, since the MAJOR the
   item names is undecided again.

A revise run that could not change `plan.md` at all still hands back. The pass
then reads the same BLOCKER count, and the pipeline's stall count is what stops
a run that repeats a pass which changes nothing.

A revise run that rejected every open BLOCKER and changed nothing stops instead
of handing back, since another revise would read the same BLOCKERs and change
nothing again. A later run on the same plan stops at section 1 the same way. If
the run edited `plan.md` for some BLOCKERs and rejected others, it hands back as
usual, and the next review reads the edited plan.

When every open BLOCKER has a counting `rejected` entry and an undecided MAJOR
is open, the revise row matches and the run revises for the MAJORs. If those
dispositions edited `plan.md`, the run hands back, and the next review reads
the edit. If they left `plan.md` unchanged, the run stops for the rejected
BLOCKERs.

Nothing checks that a revise run left the report alone. The rule is prose, and
a revise run that rewrote the report would change the report's hash, which the
review cap counts as a review.

### What a security finding puts in the plan files

First ask wfctl whether the trunk allows those details in pushed files:

```bash
wfctl check security-findings
```

This rule is off only when the command exits 0. It stays on for every other
exit, and when the command can't run. The command reads the trunk's setting and
never the branch's, since a branch can edit its own copy. It gives the same
answer as `wfctl issue create --security`.

Where the rule is off, write a security finding in these two files like any
other, since the maintainer merged the setting that allows it. This covers only
`plan.md` and `test-plan.md`. Step 6 of
`.agents/skills/resolving-engineering-findings/SKILL.md` still keeps the
details out of every other place it names.

Where the rule is on, follow the list below. `plan.md` and `test-plan.md` are
both pushed to `specs-trunk`, so neither one describes a weakness that isn't
fixed:

1. The "Open for the maintainer" item names only the finding's ID.
2. The `Escalations` entry gives the ID in place of the question, and keeps
   `Decides: maintainer` and a `Held` that doesn't describe the weakness, since
   the testing reviewer looks for both. An escalation with no finding behind it
   is named by its `E` ID.
3. The reassessment holds only the finding IDs, the `- Round:` line, the choice,
   and a line saying the maintainer has the five answers.
4. The maintainer's answer, whether under the item or on the test plan's
   `answered:` line, says only that it was answered, by whom, and where, and that the
   maintainer has the outcome.
5. An obligation for that answer cites the `answered:` line as its `Source`, and
   its `Expected outcome` says only `the maintainer has the outcome`. It stays
   `planned`, so it still gets a case, a task, and a test. Every other row about
   it, in `Cases`, `Failure families`, `Assumptions`, or `Implementation`,
   gives only IDs and commits.

A task for such an obligation, in `tasks.md`, names only the IDs, whatever the
setting, since the setting covers only `plan.md` and `test-plan.md`.

Give the maintainer everything left out in the conversation. A session that
finds such an answer and wasn't in that conversation asks the maintainer for it
again, and never infers it.

## 4. What this pipeline names that the method does not

The method names no pipeline, so the review run supplies these to it:

1. The review sits after `plan` and before `tasks`, and runs late when tasks
   were written without it. `analyze` runs later, over
   `tasks.md`, and checks consistency across the three artifacts. This review
   does not do that job, and `analyze` does not do this one.
2. `spec.md` marks an unresolved question with `[NEEDS CLARIFICATION`. A marker
   still standing is a finding in the `Missing Information` category, graded by
   what it blocks like any other finding.
3. The constitution lives at `.specify/memory/constitution.md` under
   `REPO_ROOT`. When it is not there, the report records the row
   `| .specify/memory/constitution.md | absent | constitution |`, and the review
   goes on. A missing constitution does not make the review inconclusive.
4. The design records are the ones `design.md` lists. Resolve them with
   `.agents/skills/reading-design-records/SKILL.md` (or
   `../skills/reading-design-records/SKILL.md` relative to this file, if
   `.agents/skills` isn't present).
5. The inputs section 1 found changed, when it found any.
6. The test plan, `FEATURE_DIR/test-plan.md`, with the role `test plan`. The
   report lists it as `test-plan.md (planned part)`, with the identity from the
   planned part command in section 1 or `absent`, and has no row for the whole
   file. A re-review compares that row using the same command. `wfctl review
   findings` reads the row to check that a fix changed the test plan. The
   method reads it with its verification lens against the spec, and reports
   each gap in it as a finding like any other: an obligation with no case, a
   requirement no obligation traces, or an outcome no source states. If the
   file is missing, run `/test-planning` in the session that invoked this
   command before the review starts, then go on. Do the same when a row of its
   `Inputs` table doesn't match or a planning file has no row, recomputed as
   its contract says, since a revise changes `plan.md` and the review would
   otherwise grade the test plan against the old one. Do the same when
   section 6's first step decided to fix a finding about the test plan, such as
   an open BLOCKER that cites `test-plan.md`. Pass `/test-planning` the ID of
   each finding section 6's first step decided to fix that cites
   `test-plan.md`, BLOCKER or MAJOR. Pass no IDs when only an input changed and
   no finding is left to fix. The method's own finding counts as it is, and
   one carried from a `TR` finding counts only while that finding is still open
   in `testing-review.md`. Findings
   that share a rule go in separate `/test-planning` runs, with the first fix
   recorded and the count run again in between. Either way, add
   an item for each open maintainer escalation, as section 3's step on
   maintainer decisions says, before the testing reviewer starts. Section 6 still
   starts the testing reviewer in a fresh context, so the session that wrote
   the test plan doesn't judge it.
7. The testing review's report, `FEATURE_DIR/testing-review.md`, with the role
   `testing review`. The testing reviewer writes it before the method starts
   (section 6). The method reviewer carries each open `TR` finding into
   `plan-review.md` as a finding with its own `PR` ID, the `TR` ID in its
   summary, the category `Verification Gap`, and the `test-plan.md` evidence
   in its evidence. It's carried at the same priority the testing review gave
   it, which overrides the method's own grading, since the testing reviewer read
   the plan against the rubric that sets it. A `fixed` one is not carried as
   a new finding. On a re-review, an earlier carried finding whose `TR`
   finding is now `fixed` is marked `fixed` like any other earlier finding. A
   gap the testing review already reports isn't reported a second time under
   the method's own ID. The `testing-review.md` row changes on every review,
   since the testing reviewer rewrites the file first, so a changed row there
   is expected and isn't a finding.
8. The plan's "Open for the maintainer" section is where the plan reserves a
   decision for the maintainer, the named decision-maker the rubric's BLOCKER
   test reads.
9. The plan's `## Complexity Tracking` table is its table of justified
   complexity, which lens 8 reads first.
10. The materiality test the rubric's security BLOCKER test follows is step 2
    of `.agents/skills/resolving-engineering-findings/SKILL.md`.
11. The coverage of the agreed criteria. Run `wfctl scope check` and read its
    `acceptance-coverage` lines, which it prints after the scope's. A
    `✗ acceptance-coverage` line is a BLOCKER, since the plan has no obligation
    for a criterion the branch agreed to deliver, or names one that doesn't
    exist. A `⚠` line that says a criterion waits on the maintainer is a finding
    only they can decide, so report it as section 3 says for a maintainer
    decision. A `⚠` line that says the test plan predates the agreed scope means
    coverage wasn't counted, so run `/test-planning` and check again.

## 5. Where the review writes

1. The report is `FEATURE_DIR/plan-review.md`, replaced whole on every review.
   The method reads the earlier one first, since a re-review starts from it.
2. The plan copy is `FEATURE_DIR/plan-review.plan.md`. Make it with
   `cp "FEATURE_DIR/plan.md" "FEATURE_DIR/plan-review.plan.md"`, with the real
   directory in place of `FEATURE_DIR`, and never by reading `plan.md` and
   writing it back out, which does not reliably reproduce CRLF line endings,
   trailing whitespace, or a long file byte for byte. Copy only after the method
   has finished reading the earlier copy as its base.
3. After copying, run `cat <copy> | git hash-object --stdin` and check that
   it equals the identity the report records for `plan.md`. On a mismatch, copy
   once more. If the second copy also differs, add a line to the report's
   `## Review scope` saying that the plan copy does not match the plan the
   review read, and leave the copy in place. The next run treats a copy whose
   identity differs from the report's `plan.md` row as missing, and reviews in
   full.
4. A re-review diffs the copy against the plan with
   `git diff --no-index "FEATURE_DIR/plan-review.plan.md" "FEATURE_DIR/plan.md"`.
   It exits 1 when the files differ, and that is the diff, not an error.
5. When `spec.md` or `plan.md` is missing, the review cannot run. The method
   still writes its report for a review that could not run, and this command
   makes no plan copy. Write the scan file section with the verdict
   `inconclusive`, naming the missing input, and stop. This exit, section 6's
   stop when this session wrote the test plan and no reviewer could start, and
   the stop on BLOCKERs that wait on a person (sections 1 and 3) are the
   three that don't hand back.
6. The testing reviewer writes the test plan's `Assessment` section, as
   `.agents/skills/testing-review/SKILL.md` says, and this review doesn't. A
   plan review finding that cites `test-plan.md` and carries no `TR` ID stays
   in `plan-review.md`, and reaches the test plan through `/test-planning`
   when section 1 sends it there. The revise and scan modes leave
   `Assessment` alone, since neither reviewed anything, and the planning agent
   never writes it, since it would be judging its own plan. A report's
   existence isn't a pass, and `adequate` doesn't mean the tests pass. Both
   say what a reviewer found, and the verdict rule in section 7 is what the
   pipeline reads.

## 6. Independence

A review runs two reviewers in order, each in a fresh context, such as a
subagent. The plan review reviewer can fall back to this session, and the
testing reviewer can't, as the end of this section says.

If this session wrote or refined `test-plan.md`, the last `## Review`'s
`Testing adequacy` row reads `Deferred (testing review did not run: no
reviewer could start)`, and this session still can't start a fresh context,
stop before the round, whichever row of the mode table chose it. Tell the
person no reviewer could start, and ask them to start a new session that runs
`/plan-review`. Another round would defer the testing review again and use up
a round of the review cap. That stop writes no scan file section and doesn't
hand back, since no review ran and the last section already says why. If
this session can start a subagent now, it runs the round as usual.

A testing reviewer waiting for a person's answer hasn't failed to run, so the
whole round waits, the plan review included, and no `Deferred` row is written
for it. That's the case for the in-place reviewer in a session the restart
hook started that can't start a subagent, as the testing review skill's
`### Independence` says.

### Settle the last report first

Only the session that invoked this command runs this step, and never a reviewer.
Run it before opening the method, whichever row of section 1 chose review. Skip
it when there's no earlier report.

Every open BLOCKER and undecided MAJOR in `plan-review.md` gets a disposition
before the testing reviewer starts, whichever file it cites. Section 3's
reading, checking, approval, count, and disposition rules apply, and so does its
list of what a run may write. With auto-approve off, the reviewers wait until the user
answers the approval table. A finding is settled when one of these is true:

1. This report's round record gives it `applied` or `accepted`.
2. The handoff has a counting `deferred` or `rejected` line for it.
3. It waits on a person: it has a `Waits on` line with no recorded answer, an unanswered "Open for the
   maintainer" item names it, or section 3's step 5 leaves it to a person. Say who
   it waits on.

A BLOCKER with a `stands` entry isn't settled until a fix made after that ruling
is recorded. A BLOCKER whose answer is recorded no longer waits, so apply the
answer and record the fix.

Check each finding before fixing it, since a changed input or an earlier run may
have fixed it already. If one did, record that and don't fix it again. A finding
that needs a fix and cites `test-plan.md` goes to `/test-planning`, as section
4's item 6 says. MINOR findings get no disposition here (#1184).

### The two reviewers

Both reviewers overwrite a report, so before they start, the round records hold
everything that was decided about the current ones, as *Record each round's
findings* says. They run in this order:

1. Start the testing reviewer first. After any `/test-planning` run section 4
   calls for has refined the plan, give it
   `.agents/skills/testing-review/SKILL.md` (or
   `../skills/testing-review/SKILL.md` relative to this file, if
   `.agents/skills` isn't present) and tell it to run the pre-code mode on
   `FEATURE_DIR`. It writes `testing-review.md` and the test plan's
   `Assessment` section. That write is the testing reviewer's, not the
   method's, so the method stays read-only toward what it reviews.
2. Once it has written both, start the plan review reviewer. Give it sections
   2, 4, and 5 of this file, the inputs section 1 found changed, and
   `testing-review.md`. It runs the method, which writes the report and the
   plan copy.

Write the scan file here from the report the second reviewer leaves. Both
reviewers run inside one `/plan-review` run, which is one round under the
review cap, so the testing review spends no round of its own. If the testing
reviewer can't run, such as when `test-plan.md` is still missing after
`/test-planning`, the plan review still runs, and the scan file's `Testing
adequacy` row says why.

This matters most after a revise run, when the conversation now reviewing has
just written the changes the review is about to judge. Where the host cannot
start one, run the plan review here. That run loaded the skill, so section 8's
continuation doesn't run after an in-place review (`plan-review-boundaries`).
The run hands back with the undecided MAJORs listed, and the next
`/plan-review` resolves them, since section 1 chooses a `revise` row for a
`done` pass with an undecided MAJOR. A session that wrote or refined
`test-plan.md` never runs the testing reviewer, as the testing review skill's
`### Independence` says. If it can't start one, the testing review is
unavailable: leave `Assessment` as it is, and write the scan file's `Testing
adequacy` row as `Deferred (testing review did not run: no reviewer could
start)`, word for word, since section 1 matches that reason. Then tell the
person no reviewer could start, and ask them to start a new session that runs
`/plan-review`. Implement stops on the unreviewed plan until that session
reviews it. A session that didn't write or refine `test-plan.md` runs the
testing reviewer in place once a person in it asks for it, as `###
Independence` says. A `/test-planning` run that section 4 calls for makes this
session the plan's author, so the testing review is unavailable again.

## 7. Write the scan file

Follow `.agents/skills/writing-a-scan-file/SKILL.md` (or
`../skills/writing-a-scan-file/SKILL.md` relative to this file, if
`.agents/skills` isn't present). It owns the destination and how to see that
wfctl read the file. What it does not own is what this pass reviewed, which is
below.

**The scan file is written on every exit path of the review mode, including a
run that stops because `spec.md` or `plan.md` is missing,** except section 6's
stop when this session wrote the test plan and no reviewer could start, whose
last section already says why. A review that could not run and a review nobody
started must not look the same. wfctl holds the pass until the file is there,
and a revise run writes no section, since it reviewed nothing. The scan mode
writes one section from the last report, with the timestamp of this run.

**File**: `FEATURE_DIR/scans/plan-review.md`.
**Detail**: `FEATURE_DIR/plan-review.md`.

**One section per run, headed `## Review <UTC timestamp>`.** Take the timestamp
from `date -u +%Y-%m-%dT%H:%MZ`. This overrides `writing-a-scan-file`'s rule that
a second run on the same day extends that day's section. Each review binds a
different plan identity, and two runs merged under one heading would put two
identities, and possibly two verdicts, under one section. Append the new section
at the end of the file, and never edit or remove an earlier `## Review` or
`## Sign-off` section. When the file is new, start it with
`# Plan review scan for #<issue>`, with `<issue>` the `issue` field of
`wfctl status --json`.

**Coverage rows**, every one on every run, in this order:

```
Deterministic checks
Requirements and traceability
Architecture and boundaries
Adversarial implementation and verification
Testing adequacy
Security and reliability
```

A row with any finding still open is `Outstanding`, and one whose findings are
all fixed is `Resolved`. The rubric's other lenses report under these rows:
verification and risk under `Adversarial implementation and verification`,
dependency and scope under `Architecture and boundaries`. A plan review
finding about the test plan with no `TR` ID reports under `Adversarial
implementation and verification`. `Testing adequacy` follows the `TR` findings
carried into `plan-review.md`: `Outstanding` with any open, `Resolved` when
all are fixed, `Clear` with none, and `Deferred (testing review did not run:
<why>)` when the testing reviewer couldn't run. The first four always
ran on a review that ran. `Security and reliability` is
`Deferred` with its reason when the lens did not apply. On a review that could
not run, every row is `Deferred (spec.md missing)` or `Deferred (plan.md
missing)`.

**Verdict, for this pass**: `unsatisfied` while any BLOCKER finding is open.
`inconclusive` when `spec.md` or `plan.md` is missing. `satisfied` otherwise,
however many MAJOR and MINOR findings are open.

The verdict reads open BLOCKER findings and nothing else. The skill grades every
finding with one of the three priorities the rule above names, and the two lists
are held together by a test, so a new priority added to one of them fails there.

**A finding carries no rejected alternatives.** A review reaches a finding from
evidence rather than by choosing among options, so there is no option set to
report. An open finding says why it stands, which is its evidence, and a fixed
one says what fixed it.

**Section shape**:

```markdown
## Review 2026-09-28T14:02Z

- Verdict: unsatisfied
- Reviewed: plan.md 9f2c1e0d4b6a8c2e1f3a5b7d9e0c2a4f6b8d0e1c, spec.md 3b7e0a9c1d5f2e8a4c6b0d2f9e1a3c5b7d9f0e2a, .specify/memory/constitution.md absent
- Review type: re-review
- Open: BLOCKER 1 · MAJOR 2 · MINOR 5 · Fixed since the earlier review: 1
- Detail: <FEATURE_DIR>/plan-review.md
- Reason: correction
- From fixes: 1

### Coverage

| Check | Status |
| --- | --- |
| Deterministic checks | Clear |
| Requirements and traceability | Outstanding (PR-003) |
| Architecture and boundaries | Clear |
| Adversarial implementation and verification | Resolved (PR-001 fixed) |
| Testing adequacy | Clear |
| Security and reliability | Deferred (no trust boundary is touched) |

### Findings

- **PR-003, BLOCKER, open.** `spec.md §FR-009` requires X, and `plan.md §Reader`
  does Y. Stands because the plan has no state for Z.
- **PR-001, BLOCKER, fixed.** Fixed by `plan.md §Reader`, which now lists Z.
```

`Reviewed` lists every row of the report's `## Reviewed inputs`, identity and
all, with the plan copy's row, which only a re-review records, marked `(base)`,
since the copy on disk has since been replaced. `Fixed since the earlier review`
counts the findings this run marked `fixed` that the earlier report carried as
`open`. `Detail` carries the real feature directory, not the placeholder. On a
review that could not run, `Review type` is `not run (<input> missing)`, `Open`
is `no count; the review did not run`, and the findings line names the missing
input. On a full review, `Review type` gives the method's reason, such as
`full (no plan copy from the earlier review)`. A run that found nothing still
writes every coverage row and a findings line saying so, such as "No finding;
every check and lens above ran and found nothing to report."

`Reason` and `From fixes` are what `wfctl measure` reads to show why each review
ran. `Reason` is one of `first` (no earlier section), `correction` (the plan was
changed to fix findings), `changed-input` (the spec, design, or plan changed for
another reason), `asked` (the user asked for the review), or `other`. `From
fixes` is how many of the previous section's findings were caused by fixes to
the findings before them, as a whole number. Leave the line out on a first
review, or when you can't tell, since a guessed 0 reads as a measured one.

Don't commit it. Check that wfctl read it as `writing-a-scan-file` says.

## Record each round's findings

Each review overwrites its report, so wfctl keeps one record per round in
`FEATURE_DIR/findings/`. wfctl reads the report and writes an entry for every
finding in it. You give only the findings you decided, and the rest are
recorded as undecided. The reviewer doesn't record, since it doesn't decide
what happens to a finding.

Record at three points:

1. **Once the review finishes** and its scan file section is written, record
   both reports. The table is `[]` when nothing is decided yet. Skip a report
   whose review didn't run.
2. **Before a reviewer overwrites a report**, record what was decided about
   its findings. That covers a revise run or continuation, whether it edited
   the plan or only deferred or rejected findings. It also covers a
   `/test-planning` run that fixed `TR` findings, which you record before the
   testing reviewer starts. Skip a report that doesn't exist yet, and one whose
   saved round already holds every decision. If the review ran and its report has
   no saved round, record it even when nothing is decided, with the table `[]`.
   If wfctl says a round changed after it was saved, start no reviewer until the
   round is restored or the maintainer answers.
3. **As soon as each fix is made,** before counting the next finding. The table
   holds only that fix, with the file's identity after the edit, since wfctl
   keeps the decisions already in the round. Unrelated findings that one edit
   fixed go in one table.

If wfctl refuses to record a fix, correct the table and record it again, and
never edit the report. If it still refuses, make no other fix of that rule,
since the count would leave this one out, and ask the maintainer.

Write the table to a scratch file outside the state directory, the spec folder,
and the repository, such as one in your host's scratch folder. Those three
get pushed, and the table can hold details of a security finding that the
round's record leaves out. Then run the command for the report it's about:

```bash
wfctl review findings --report testing-review --file <scratch folder>/round-table.json
wfctl review findings --report plan-review --file <scratch folder>/round-table.json
```

Each entry names the finding by its ID in that report:

```json
[
  {"id": "PR-001", "disposition": "applied",
   "evidence": {"kind": "doc", "ref": "plan.md 9f2c1e0d4b6a8c2e1f3a5b7d9e0c2a4f6b8d0e1c"}},
  {"id": "PR-002", "disposition": "deferred", "evidence": {"kind": "issue", "ref": "#1234"}}
]
```

The dispositions are the ones
`.agents/skills/resolving-engineering-findings/SKILL.md` defines. Give one only
to a finding you checked. A finding nobody looked at stays out of the table, so
its record shows that nobody decided it.

A finding fixed by editing a planning file has no commit, so it cites the file
and its identity after the edit, from `cat plan.md | git hash-object --stdin`.
`test-plan.md` is identified by its planned part, with the command section 1
gives. wfctl refuses an identity the review already read, since the file didn't
change. It also refuses a `plan.md` or `test-plan.md` fix when the report has no
row for that file under `## Reviewed inputs`. Cite the commit that fixed it when
there is one. A fix in a repository file, such as a design record, cites the
commit that made it, since wfctl accepts an identity only for a file in the spec
folder.

Mark a security finding with `"security": true`. Unless the trunk lets wfctl
file security findings, its entry can't carry a `summary`, a `rule`, or any
`ref` except the identity of the file that fixed it, which wfctl checks and
doesn't store.

Recording the same report again updates its round and keeps the decisions the
new table leaves out. A finding that comes back in a later round starts
undecided there, so decide it again. If wfctl refuses the report, it names the
line it can't read. Have the reviewer correct the format, then record again.

`wfctl status` lists the open MAJOR findings nobody decided beside `plan
findings decided`. The line holds nothing. It reads this round's record, while
sections 1 and 3 and `/speckit.tasks` read the handoff's `deferred` and
`rejected` lines, so write both. For example, a MAJOR deferred in an earlier
round isn't decided again in section 3, but the line lists it until this
round's table repeats the deferral.

## 8. Hand back

In the review mode, once the scan file section is written, read the report the
reviewer left. If it has no open BLOCKER and an undecided MAJOR is open, and
the review ran in a fresh context (section 6), continue into section 3 for the
undecided MAJORs in this session before handing back. This continuation is the
second way into section 3, since the pipeline would otherwise send the plan
straight to tasks. If the report has an open BLOCKER, hand back as usual, and
the revise row then takes the BLOCKERs and the undecided MAJORs together.

Every review-mode reply also reports the coverage of the agreed criteria, from
`wfctl scope check`, in one or two lines: "4 of 4 agreed criteria have planned
verification. No gaps found.", or the count and then each exception with what
it needs next. Planned isn't delivered, so don't say a criterion is met. Name
any criterion covered only by an accepted risk or an exemption, since nothing
is planned to verify it. The `Obligations` table in `test-plan.md` shows which, since the
`wfctl scope check` lines don't.

Invoke `speckit-orchestrate` once the scan file section is written and any
continuation is done, or, in the revise mode or the continuation, once its
dispositions are done. A revise run that rejected every open
BLOCKER and edited nothing doesn't hand back, as section 3 says. On a `done`
pass where nothing changed since the last review, invoke it right away, once
the run has said so. Whether the pipeline stops before `tasks` is the
payload's answer, not this command's.

Every review-mode or revise-mode hand-back that leaves an open BLOCKER or MAJOR
lists each one with its disposition: fixed in this run, deferred to its
issue, rejected with its check, put to the user, waiting on the maintainer,
or still undecided. The review cap needs no step of its own. wfctl turns
auto-approve off at the third plan review while the pass is outstanding, so
the third review's hand-back is the table the user reads at the cap. The hold
stays wfctl's, on an open BLOCKER, and the rubric's BLOCKER tests turn a
material security weakness and an unanswered maintainer decision into one.

## What this command does not say

It never says the plan is approved, rejected, or ready to implement, and it
never decides whether `tasks` may run. It does not restate the lenses, the
priority definitions, or the report's shape, which are the method's.
