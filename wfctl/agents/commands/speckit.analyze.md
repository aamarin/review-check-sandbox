---
description: Perform a cross-artifact consistency and quality analysis across spec.md, plan.md, and tasks.md after task generation, then write a scan file into the spec folder recording what it covered.
allowed-tools: Read Glob Write Edit Bash(.specify/scripts/bash/check-prerequisites.sh*) Bash(wfctl status*) Bash(wfctl feature-paths*) Bash(wfctl issue create*) Bash(wfctl report-block*) Bash(mkdir*) Bash(cat *) Bash(git hash-object*) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(wfctl issue search*) Bash(wfctl auto-approve) Bash(wfctl issue comment*) Bash(wfctl issue edit*) Bash(wfctl issue label*) Bash(wfctl arch-root*) Bash(wfctl arch context*) Bash(wfctl scope check*) Bash(wfctl scope save*) Bash(wfctl scope record*) Bash(wfctl ask*)
---

## User Input

```text
$ARGUMENTS
```

You **MUST** consider the user input before proceeding (if not empty).

Read `.agents/skills/speckit-analyze/SKILL.md` (or `../skills/speckit-analyze/SKILL.md` relative to this file, if `.agents/skills` isn't present) for the complete analysis workflow.

## Check the agreed scope first

Run `wfctl scope check` before anything else here. It compares the issue with
what this branch agreed to deliver. If the issue changed, settle the change
before you analyze, as
`.agents/skills/resolving-engineering-findings/references/agreed-scope.md` (or
`../skills/resolving-engineering-findings/references/agreed-scope.md` relative to
this file, if `.agents/skills` isn't present)
says. That page also says what to do when the check can't tell. Analyzing a
spec that's missing a new requirement would report full coverage.

The same command prints `acceptance-coverage` lines after the scope's. Record a
`✗ acceptance-coverage` line as a CRITICAL finding, since `tasks.md` can be
consistent with the spec and plan while a criterion the branch agreed to
deliver has no obligation at all. Record a `⚠` line that says a criterion
waits on the maintainer as a finding only they can decide, naming the criterion
and the obligation, even when the same criterion also has planned coverage.

Your reply reports that coverage in one or two lines: "4 of 4 agreed criteria
have planned verification. No gaps found.", or the count and then each
exception with what it needs next. Planned isn't delivered, so don't say a
criterion is met. Name any criterion covered only by an accepted risk or an
exemption, since nothing is planned to verify it. The `Obligations` table in `test-plan.md` shows which, since the
`wfctl scope check` lines don't.

## When only the scan file is missing

Run `wfctl feature-paths` and read `FEATURE_DIR` from its output, then run
`wfctl status --json`. If the `analyze` step's `annotation` is `no scan file`,
`scan file has no verdict`, or `scan file has no coverage rows`, and
`FEATURE_DIR/checklists/analysis-report.md` ends with a `Remediation: settled`
line, the analysis and its remediation already ran and only the scan file is
missing or short.

In that case, write the scan file from `analysis-report.md` as *Write the scan
file* below describes, and stop. Don't rerun the detection passes, edit any
artifact, or file an issue. A full rerun would file the findings the first run
already filed as new issues, and the person would have to close the duplicates
by hand. Any other reading runs the whole analysis below.

A report without that line is one step 6b wrote before step 8 was settled, so
writing a scan from it would mark the step done with findings neither fixed nor
filed. Run the whole analysis instead.

That run may still have filed some findings before it stopped, such as when the
session restarts partway through step 8. So before step 6b overwrites the old
report, read its `Filed as #<n>` lines (see *Filing, and the gate it meets*
below). In step 8, a finding whose cause one of those lines names is already
filed: cite that issue instead of creating a new one.

The report only covers `spec.md`, `plan.md`, and `tasks.md` as they were when it
was written, and nothing records which versions it read. So a scan written from
it claims coverage of those three files even if one changed afterwards. If you
know one did, such as from an edit earlier in this session, run the whole
analysis instead.

## Read this feature's design records

Follow `.agents/skills/reading-design-records/SKILL.md` (or
`../skills/reading-design-records/SKILL.md` relative to this file, if
`.agents/skills` isn't present). It owns how the list is resolved, the four
states, and how they are reported. What it does not own is when this step reads
them, which is below.

**Before step 4's detection passes**, because pass G below consumes the result.
A record that will not read produces no pass G finding: one nobody could open is
not one a task can be shown to contradict.

## Pass G — design-record contradiction

A seventh detection pass, run beside step 4's six and reported with them.

**What it asks**: for each task in `tasks.md`, and each record in the list above,
does the task do the opposite of what the record binds?

Not *is the task unrelated to the record* — most are. Not *does the task fail to
cite the record* — a record is not a checklist. The question is reversal: the
record says the strategy is chosen at the call site, the task says inject it.

**Two sections bind, and the rest of the record does not.** Compare against
`Decision` and `Consequences`. A decision's constraints do not all fit in its
first paragraph — "this is now harder", "the failure mode this introduces" — and
a task reversing one of those reverses the decision as surely as one contradicting
its summary.

Never compare against `Considered`, `Direct baseline`, or the baseline half of
`Diagram`. Those describe what was **rejected**, so a task implementing the shape
that won reads as contradicting them — which turns every correctly-implemented
record into a finding. This is why pass G reads two named sections rather than
the whole record: more text is not more signal when half of it is the road not
taken.

**Tasks, and not `plan.md`.** The plan is what the tasks were derived from, so a
contradiction there surfaces as the tasks that carry it; reporting both would
double every finding.

**Severity comes from the record's frontmatter `status`:**

| `status` | A task reversing it |
| --- | --- |
| `approved` | CRITICAL |
| `proposed` | HIGH |
| `superseded` | no finding |
| `rejected` | no finding |
| absent or unrecognised | HIGH, and say the status was unreadable |

Both severities are step 5's own — the scale is CRITICAL / HIGH / MEDIUM / LOW
and pass G invents nothing. `approved` means a human ratified the decision, so
reversing it is a defect rather than a change of mind, and it reaches CRITICAL by
step 5's first clause. `proposed` means the decision was put and not ratified, so
a task reversing it may be the design moving: HIGH, which is where step 5 already
files a conflicting requirement. A retired decision is not one a task can
violate.

A record whose `status` is missing or is not one of the four is read as
`proposed` for severity and reported as unreadable, rather than skipped. A record
nobody can classify is the one most likely to have been hand-written outside the
template.

**Do not gate on `approved` alone.** It is the literal reading of #121 item 6 and
it ships the pass dead: only a human moves a record past `proposed`, an
unattended run moves none, and every record in this repository is `proposed`
today.

**A finding carries the record by path and the task quoted, both:**

```markdown
- **G · Design-record contradiction, CRITICAL** — T014 reverses an approved
  decision.
  Record: `<arch-root>/design/<issue>-<decision>.md`
  Decision: "<the record's Decision section, quoted>"
  Task: "<the task, quoted>"
```

Both halves, because this pass is a model's judgment rather than a mechanical
check — two runs over the same tasks can disagree — and a reader who thinks the
pass misread the record needs both to say so.

**Pass G reports; it never gates.** What step 8 does about a finding is settled
by *When nobody answers* below and by nothing here, and nothing here refuses a
transition. A CRITICAL finding is a CRITICAL finding, not a stop.

That is not in tension with the verdict rule below, which reads `unsatisfied`
while a CRITICAL stands. A verdict is a *statement about this scan*, written into
the scan file for a reviewer; a gate is a refusal to advance the pipeline.
`unsatisfied` records that a CRITICAL is open and lets the run continue — which
is what makes it worth writing down rather than worth arguing with.

**Here rather than in `speckit-analyze/SKILL.md`**: that skill is
`github/spec-kit`-derived (`vendor-upstream-skills`), so an in-place edit is
reverted by the next upstream pull with no conflict to notice. Same layer, and
the same reason, as the scan-file instruction below.

## The test plan's two findings

Read `FEATURE_DIR/test-plan.md` beside the three artifacts, and report two more
kinds of finding, both HIGH. If there's no `test-plan.md`, run
`/test-planning` first and analyze the plan it writes, since a missing plan
isn't a plan with nothing to test. `/test-planning` writes the plan, not
analyze, so the write isn't a third override of the skill's read-only rule.

1. **An input whose identity doesn't match.** Recompute each row of the plan's
   `Inputs` table, as its contract says, before reading anything else in the
   plan. A row whose id differs means that input changed after the plan was
   written, so the obligations may no longer match it. A planning file that has
   no row changed too, as the contract says. Report one finding per such input
   under pass F, naming it, and remediate it by running
   `/test-planning`.
2. **An obligation no task carries.** Each obligation whose disposition is
   `planned` needs a test task in `tasks.md` naming its ID. Report each one
   that has none under pass E. Adding the task is an in-scope fix by the policy
   below, since the plan already states the obligation.

Both are HIGH because step 5 puts an implementation task missing its
verification path there, which is what an obligation with no task is. A stale
plan stops `/speckit.implement` anyway, so CRITICAL would add nothing.

## When nobody answers

**Step 8 offers remediation and waits, and since #325 this step is automatic.**
`speckit-orchestrate` enters the command rather than printing it and stopping, so
a run with nobody watching reaches the offer and has to settle it. The #299 run
already did: it got past this pause by an agent judging that acting was fine. The
judgment was right and it was nobody's rule, which is what the rest of this
section is.

| Where it pauses | When no answer arrives |
|---|---|
| Step 8, *"Would you like me to suggest concrete remediation edits for the top N issues?"* | Settle it against the policy below rather than waiting on it. Every finding is applied, or filed — and written down for filing where the host refuses the create. The counts say which findings were applied; `### Filing` is what separates a filing that happened from one somebody still has to do. |
| Step 8's *"(Do NOT apply them automatically.)"*, and the skill's *"Do **not** modify any files"* | Overridden for an in-scope fix, and for nothing else. Stated as an override rather than left to be reconciled: a wrapper that silently contradicts the skill it points at teaches the reader to discount both. The scan-file section below counts this file's overrides of that rule. |
| Step 7's Next Actions, *"Recommend resolving before `/speckit.implement`"* | Still written, and computed against what stands *after* remediation. A Next Actions block derived from the pre-fix report tells the reviewer to resolve findings this run already resolved, which reads as the fixes not having happened. Step 7's three outcomes do not cover what that ordering leaves most often — remediation is what clears CRITICALs, so a standing HIGH with no CRITICAL above it is the normal end state. Say so in its own line: what stands, at what severity, and that it was filed rather than fixed. *"only LOW/MEDIUM"* is false there, and reporting it as proceed-with-suggestions is the one wrong answer. |

**Deliberately not conditional on `auto_approve`.** That grant moves approval
authority for design gates, and only a human hands it over; nothing here moves
any. An in-scope fix stays inside three artifacts the pipeline regenerates, every
fix is reported on the scan file's `→ Fixed:` line, and the one outward-facing
action in this policy — filing — is gated by the host already, and a refusal is
reported rather than routed around. Reading the mode would also leave ungoverned
the exact run that has no rule today: #299 was an unattended pass nobody granted
anything to.

**The `→ Fixed:` line is the reviewable artifact, and the edit itself is not.**
`FEATURE_DIR` resolves outside the working tree in this repo and is gitignored at
the default path, so a reviewer opening the pull request sees none of `spec.md`,
`plan.md` or `tasks.md` — which is #307's defect, and the reason the scan file
exists at all. An unattended remediation is therefore only as reviewable as the
line that reports it: say what changed, not that something did.

### In scope, and what it means

**A finding whose fix is in scope is applied. Every other finding is filed, or
written down for filing where filing is refused.** There is no third door. A
finding left neither fixed, filed, nor written down for filing is one this step
found and then lost, and the counts below are what make that visible.

**Where filing is refused, writing it down is how that door closes rather than a
failure to reach it.** A run that reads the refusal as an action left unfinished
has no completed state left to reach, and this step ends with no scan file at
all — the defect the section below exists to prevent, met through the policy
rather than through the pause. The `### Filing` block is what the outcome
becomes, and reaching it is what finishing looks like.

In scope is two conditions and a size limit. A fix meets both conditions, and is
not materially larger in the sense the third paragraph below gives, or it is out:

1. The fix is confined to `spec.md`, `plan.md` and `tasks.md` — the three
   artifacts this step reads, taken as a set. A terminology drift is corrected in
   every file carrying it, because a rename applied to one of two files creates
   the drift it was called to remove.
2. It decides nothing those three, this feature's design records, and the
   project constitution's MUSTs have not already decided. The skill extracts
   SHOULDs as well; a SHOULD leaves the choice open, which is the case condition
   2 exists to keep out.

**The constitution is on that list because the skill puts it there.** A conflict
with a constitution MUST is automatically CRITICAL, and the skill's own words are
that such conflicts *require adjustment of the spec, plan, or tasks—not dilution,
reinterpretation, or silent ignoring of the principle*. Left off the list, the one
class of finding the skill refuses to let stand would be the class this policy
files, which is the one outcome those words rule out.

**Bringing a drifted artifact back into line decides nothing only where
compliance has one shape.** Where the constitution says something must exist
without saying what it looks like — *every library exposes a CLI* — choosing that
shape is a decision the constitution did not make, and condition 2 puts the fix
out however small the edit is. So the list entry moves some of this class from
filed to applied and not all of it: a constitution finding that is materially
larger, or that needs a choice the principle never made, is still filed, and
`_evidence.analyze` still reads only the report's existence. What that leaves
open is the gap *A check could see this* below already owns, not one this entry
closed.

Making one artifact say what the others already say satisfies the second
condition rather than bending it. Choosing a number the artifacts never chose,
adding a requirement, or picking between approaches the plan deliberately left
open fails it, however small the edit that would carry the choice.

**A pass G finding against a `proposed` record is out of scope, whatever
condition 2 says read alone.** Pass G grades a reversal of a `proposed` record
HIGH rather than CRITICAL for a stated reason — *a task reversing it may be the
design moving* — and only a human moves a record past `proposed`
(`a-human-accepts-a-decision`). So an unattended run that rewrites `tasks.md` to
conform has ratified the record by acting on it, which is the one transition this
repository reserves for a person. File it. A reversal of an `approved` record is
the opposite case and is applied: somebody already ratified that one.

**A coverage gap is in scope, and it is the case this definition exists to
settle.** Pass E finds a requirement with zero tasks; the fix adds a task, so
`tasks.md` gains a line it did not have. It still decides nothing: `spec.md` set
the scope when it stated the requirement, and `tasks.md` failing to cover it is
the defect rather than the boundary. Filing it instead sends the feature into
`implement` without the requirement and books the omission as separate work,
which inverts what this step sits before `implement` to do.

**Materially larger is a third route out of scope.** A fix that cannot be written
as an edit to named sections of those artifacts — because it restructures the plan,
or cascades through every task the plan derives — is filed whatever it decides,
and the finding gives its size as the reason.

### Filing, and the gate it meets

**A filed finding is an issue, filed through the `writing-an-issue` skill as
agent-initiated.** The skill searches for an issue that already covers the
cause, drafts the body, and creates it with `wfctl issue create`. wfctl does not
decide whether that may run — the host's permission layer does, and it refuses
before wfctl starts (`wfctl-records-outward-actions-and-never-gates-them`). So
attempt the create. Do not look for a way around a refusal — `gh` directly, or
any other client — which is the one gate there is defeated by the run it
constrains.

**In an attended session, ask about filing only after `analysis-report.md` and the scan file are written.**
Each finding here is agent-initiated, so when auto-approve is off the skill
asks `File this?` before it files. A run nobody is watching would stop at that
question with no report and no scan file. So write both first, with each
finding still to file reading `Not filed: waiting on the user.` under its
`→ Accepted:` line, and its title and body in `### Filing` the same way a
refused create keeps them, so a session that ends before anyone answers
leaves the drafts on disk. Decide first whether each one is a security
finding, as step 5 of `writing-an-issue` says, because a security finding's
draft never goes into `### Filing`. `wfctl store specs` pushes the scan file
to `specs-trunk`, which can be public. Then ask about all of them in one question, and
settle each finding by its answer:

1. **yes**: file it, then add its line at the end of `analysis-report.md` as
   the next paragraph says, and change `Not filed: waiting on the user.` to
   `Filed as #<n>.`
2. **change it**: redraft it as the user says and ask again for that one.
3. **skip**: change the line to `Not filed: the user declined (<their
   reason>).` and drop its title and body from `### Filing`.

The step doesn't wait on the answer. A finding still waiting is written down
for filing, so the report still ends `Remediation: settled`, and #1095 moves
the reminder for unfiled findings to pre-open. Under auto-approve the skill
files without asking, so file each finding as it's settled.

**Write each filing into `analysis-report.md` as soon as the create succeeds,**
as a line `- **<cause>** — Filed as #<n>.` at the end of the report. If the run
stops before the report is rewritten, that line is the only record a rerun can
read, and *When only the scan file is missing* above has the rerun cite it
instead of filing the same cause twice. When the skill comments on an existing
issue instead of creating one, the line reads `Filed as #<n> (existing).`

**If the host refuses the create**, the finding is still `Accepted`, and its
reason carries both halves — why it stands, and that nobody was told:

```markdown
→ Accepted: out of scope — quantifying "responsive" is a product decision.
  Not filed: the host refused the create ("<what it said>").
```

That is not the finding being lost. The scan file stays in the spec folder,
where `wfctl store specs` saves it with the spec it reviewed. What the second line buys is that a finding already filed and a
finding somebody still has to file stop reading identically.

The refusal also needs a record wfctl can read, because it never saw one:

```bash
wfctl report-block issue-create --reason "<what the host said>"
```

It holds `analyze` so the pipeline reads the scan as unfinished rather than
complete with a filing nobody made. A later successful `wfctl issue create`
lifts the hold by itself; a person who files the issue outside wfctl lifts it
with `wfctl report-action issue-create`.

**If wfctl holds a security finding**, because the trunk's `wfctl.json`
doesn't set `file_security_findings` to `true`, the finding is still
`Accepted`, and its second line gives the first line of wfctl's reason:

```markdown
→ Accepted: <why it stands>.
  Not filed: held as a security finding ("<what wfctl said>").
```

Its title and body stay out of the scan file and `### Filing`, as above. The
refusal is wfctl's, not the host's, so record it with nothing else,
and not `wfctl report-block`, which holds the step for an action the host
refused.
Then stop and tell the user, even under auto-approve, since only they decide
where to report it privately.

**Here rather than in `speckit-analyze/SKILL.md`**, for the same reason pass G
and the scan-file override above are: that skill is spec-kit-derived, and an
in-place edit is reverted by the next upstream pull with no conflict to notice.

**One issue per cause, not per finding.** Three findings that are one ambiguity
seen from three passes get one issue, cited by all three. The alternative turns a
thorough analysis into tracker debt, which is the failure the apply half of this
policy exists opposite. It also puts `Accepted: 4` and *three issues* on the same
run, so the count alone does not say how much tracker work is outstanding — the
`### Filing` block below is what does.

**A filing that was refused keeps its title and body, in `### Filing`.** The
reason line says somebody still has to file it; without the text it also says
they have to write it again, from a report that by then is one of several in the
same file. Record them as fields rather than as a `wfctl issue create` line — a
real body is several paragraphs, and a command form either truncates it to fit
one argument or breaks the block it sits in.

### The counts say what happened

**`Acted on` is the applied half and `Accepted` is everything else — filed or
not.** `Acted on` counts a finding this run fixed in the artifacts. A finding
filed is `Accepted`: the run took an action about it and none to it, which is
what the verdict rule below already assumes when it says a filed CRITICAL still
stands. Counting a filing as `Acted on` would let a run close every CRITICAL by
opening issues.

The section below reports `Findings: N · Critical: N · Acted on: N · Accepted:
N`, and **`Acted on` plus `Accepted` equals `Findings`**. That is what "no third
door" looks like once it is written as arithmetic. Every `Accepted` carries a
reason — `writing-a-scan-file` already asks for one, and this policy is what
makes it load-bearing, because a finding fixed and a finding nobody touched are
the same row in a table until the reason separates them.

**A check could see this, and the planned one does not yet.** The counts, the
arithmetic between them, and a reason on every `Accepted` row all land in the
scan file, which is an artifact this work already produces — the yes side of
`a-rule-is-expressed-as-a-check`. `Acted on` plus `Accepted` against `Findings`
is the cheapest of them: three integers on one line of one file, and a check that
needs no judgment. wfctl's analyze reader checks only that the scan file has a verdict line
and a coverage row (#598), so it does not reach this — whichever change ships that block
has to widen it or say why not. #355 is the same gap met from the other side: a
CRITICAL this policy correctly files still leaves `implement` next, because the
predicate reads that the report exists and nothing in it.

## Write the scan file

Follow `.agents/skills/writing-a-scan-file/SKILL.md` (or
`../skills/writing-a-scan-file/SKILL.md` relative to this file, if
`.agents/skills` isn't present). It owns the destination, the session rule, and
how to see that wfctl read the file. What it does not own is what *this* step scanned, which is
below.

**The scan file is written on every exit path, including an abort.** Step 1 above
halts when `spec.md`, `plan.md` or `tasks.md` is missing. That is exactly the
`inconclusive` case below, and reaching the abort without writing the file leaves
an analysis that *could not run* looking identical to one nobody started — which
is the defect #307 is about, met on the failure path instead of the success one.
Write the section with `Verdict: inconclusive` naming which artifact was missing,
then stop.

**This overrides the skill's read-only rule, and it is the narrower of this
file's two overrides of it.** `speckit-analyze` states the rule twice —
**STRICTLY READ-ONLY** under Operating Constraints, *"NEVER modify files"* under
Analysis Guidelines — and neither is scoped to the artifacts it analyses, so both
of this file's overrides are real overrides rather than readings of it. The
skill's own step 6b mandates writing `analysis-report.md`, which its rule as
written forbids; nothing reconciles that, and this file does not try to. *When
nobody answers* above lifts the rule for a remediation edit and bounds which
edits qualify; what this section adds is
independent of that and holds on a run that remediates nothing — one new file the
step writes about its own work, at `FEATURE_DIR/scans/analyze.md`. Both are stated rather than left for a reader to reconcile, because a
wrapper that silently contradicts the skill it points at teaches the reader to
discount both.

**File**: `FEATURE_DIR/scans/analyze.md`.
**Detail**: `FEATURE_DIR/checklists/analysis-report.md`.

**Rewrite `analysis-report.md` after remediation, before writing this file.**
Step 6b writes it before step 8 runs, so on a run that remediated anything it is
already stale — and it is both what `Detail:` sends the reader to and the
artifact `_evidence.analyze` reads beside the scan file. Leaving it is the same defect the Next Actions
row, the verdict and the coverage percentage each avoid, in the one artifact a
reader is pointed at by name.

Rewrite it on every run that reaches step 8, including one with no findings or
one whose only remediation was filing. End it with the line
`Remediation: settled` once every finding is fixed, filed, or written down for
filing. Keep
the `Filed as #<n>` lines in the rewrite. *When only the scan file is
missing* above reads that line to tell a report written after step 8 from one
written before it.

**Write it after step 8, and never leave the step without having written it.**
Not after step 6b: `Acted on` and `Accepted` are not knowable until remediation
has been settled, and a scan file written between the report and that
conversation records counts that are already stale.

**The two halves of that sentence used to be the same instruction and are not
since #325.** Step 8 asks the user whether to apply remediation. With nobody
there to answer, a run that treats it as a stop leaves `analysis-report.md`
written and no scan file at all. Since #598 wfctl holds `analyze` on that and
sends the run back to this command, so a stop there costs a second pass over
everything this one already did. Before #325 the pause happened *outside* this
command, with nothing yet written.

So where step 8 cannot be answered, settle it rather than waiting on it, and
write the section with the counts that settlement produced. `Accepted` is the
honest value for a finding nobody acted on, and it takes a reason — a finding
fixed and a finding nobody touched read identically as a row in a table, which
`writing-a-scan-file` already says is the difference a reviewer needs. The policy
for settling is *When nobody answers* above (#331); what this paragraph holds is
the narrower thing it cannot, that no settlement ends with an unwritten scan
file.

**Coverage rows** — the six detection passes of step 4, in its order, then pass G,
plus one measurement. Read down the left column and then the right; across the
rows gives A, D, B, E, C, F, which is not step 4's order:

```
A · Duplication          D · Constitution alignment
B · Ambiguity            E · Coverage gaps
C · Underspecification   F · Inconsistency
                         G · Design-record contradiction
```

Then a final row `| Requirement-to-task coverage | N% |`. **That row carries a
percentage rather than one of the four statuses**, and it is the only row that
does — the metric step 6 already computes, kept beside the passes because a
reader comparing thoroughness reads them together. Pass G sits between
`F · Inconsistency` and that row, so the statuses stay contiguous and the one
measurement stays last.

**Pass G's row is written on every run, including one that read no records** —
`Deferred` with its reason when the pass could not run, never absent, which is
the shared skill's rule and not a new one. A run that found nothing, a run whose
input was missing and a run nobody started must not render identically; that is
#307's argument one directory over, and it is why this is a coverage row rather
than a findings line.

Its status is one of the same four every other row carries. The count goes in a
parenthetical, because the row above about `Requirement-to-task coverage` being
the only one carrying a measurement stays true:

```
| G · Design-record contradiction | Clear (2 records read)        |
| G · Design-record contradiction | Outstanding (1 CRITICAL)      |
| G · Design-record contradiction | Outstanding (2 HIGH)          |
| G · Design-record contradiction | Resolved (1 HIGH, task fixed) |
| G · Design-record contradiction | Clear (design.md lists none)  |
| G · Design-record contradiction | Deferred (no design.md)       |
| G · Design-record contradiction | Deferred (no records section) |
```

`Clear` twice, and they are different facts: the pass read N records and found
nothing, or it ran against a `design.md` that lists none. Both mean the pass
reached its answer. The two `Deferred` rows mean it could not — no `design.md`,
or one predating the section — which the shared skill calls `unknown`.

**A pass with one finding applied and another accepted takes `Outstanding`, and
its parenthetical carries both.** One row per pass and one status per row, so the
status answers the only question a status can: is anything from this pass still
open. `Resolved` there would be false and `Outstanding` alone erases the fix,
which is why the count beside it is two numbers rather than one:

```
| E · Coverage gaps | Outstanding (1 MEDIUM; 1 CRITICAL resolved) |
```

**Verdict, for this step**: `satisfied` — all three artifacts were read and no
CRITICAL finding stands. `unsatisfied` — at least one CRITICAL finding is open.
`inconclusive` — an artifact was missing or unreadable, so coverage could not be
computed; name which one.

**A CRITICAL this run fixed does not stand; one it filed does.** The verdict is
read after remediation, not from the report step 6 produced, so a pass that found
three CRITICALs and applied all three is `satisfied` and says so honestly. An
`Accepted` CRITICAL keeps the verdict `unsatisfied` however good its reason —
filing it moves who finishes it, not whether it is open.

**`Critical: N` counts what was found, not what stands.** It sits beside
`Findings: N`, which counts the same way, and the verdict two lines above is
already the statement about what stands. Read the other way, a run that found a
CRITICAL and fixed it reports `Critical: 0 · Verdict: satisfied`, which is
indistinguishable from a run that found no CRITICAL at all. The run that did the
most work would render as the one that found the least, and the finding a
reviewer would most want to see would be the one the counts erase.

**`Requirement-to-task coverage` is also post-remediation.** It is the metric
step 6 computes, recomputed after step 8 for the reason the Next Actions row
above gives: a pre-fix percentage on the same row as a `Resolved` coverage-gap
status says the gap was both closed and not.

**Section shape**:

```markdown
## Session YYYY-MM-DD

- Verdict: satisfied
- Scanned: spec.md, plan.md, tasks.md — all three present and read
- Findings: N · Critical: N · Acted on: N · Accepted: N
- Detail: <FEATURE_DIR>/checklists/analysis-report.md

### Coverage

| Pass | Status |
| --- | --- |
| A · Duplication | Clear |
| … the five others |
| G · Design-record contradiction | Clear (N records read) |
| Requirement-to-task coverage | N% |

### Findings

- **<pass>, <severity>** — what was wrong.
  → Fixed: <what changed>. Decided against <the alternative>: <why>.
  → Accepted: <why this stands rather than being fixed>.
    Not filed: <why nobody was told>.

### Filing

- **<cause>** — <the findings it covers>. Filed as #<n>.
- **<cause>** — <the findings it covers>. Not filed: <why>.
  Title: <the title it would have carried>
  Body: <the body, as many lines as it needs>

### Deferred

- **<pass>** — <what was left, and why it belongs to a later step>.
```
