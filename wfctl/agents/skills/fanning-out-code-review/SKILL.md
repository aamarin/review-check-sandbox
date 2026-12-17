---
name: fanning-out-code-review
description: 'Review a change with a panel of independent reviewers instead of one: start each review group with wfctl, dispatch one fresh-context reviewer per id it prints, let wfctl confirm every one of them reported, then reconcile and verify the findings yourself. Use when asked to review this, review the PR, review a diff, check something before merge, and after finishing an implementation. Layers over code-review (the rubric) and resolving-engineering-findings (what to do with each finding); it owns neither.'
# No `disable-model-invocation`, for #124's reason: the moment a panel is most
# worth running — a change about to be opened or merged — is a moment nobody
# types a command. `install-skills` names this skill among those it mirrors into
# `.claude/skills/`, so the model can reach it without one.
---

# Fanning out a code review

One reviewer gives you one reading of a diff, and no way to tell a real defect
from that reader's blind spot. A panel of reviewers that can't see each other's
findings gives you a second signal for free. Agreement between two of them is
evidence, and a finding only one of them raised is a hypothesis you now have to
test.

The fan-out gives you independent context, not coverage. The design
follows from that distinction, as "The axes are not the split" below explains.

wfctl keeps the record of the panel, not you. It decides which commits each
review group covers, which reviewers it expects, whether each report counts,
and when a run is complete. The coordinator shouldn't decide those, since it
would be grading its own panel (`review-covers-unreviewed-commits`). The
worktree guard reads the same record and refuses `gh pr create` and
`gh pr merge` until every group has reviewed the newest commit.

**Announce at start:** "I'm using the fanning-out-code-review skill to run a
review panel over this change."

## What this skill does not own

| Skill | Owns |
| --- | --- |
| `.agents/skills/code-review/SKILL.md` | the rubric: the passes, the severities, the report format |
| `.agents/skills/resolving-engineering-findings/SKILL.md` | what to do with a finding: checking it, its disposition, fixing it, and when to stop patching |

Read them. Don't restate them here. This skill adds three things neither of
them has: the fan-out, reading wfctl's check that every reviewer reported, and
the reconciliation.

### The axes are not the split

The obvious panel is one reviewer per axis, such as correctness,
simplification, and over-engineering. Don't build that one. `code-review`
already folds those into a single pass on purpose ("*one* review instead of
four overlapping ones"), and simplification and over-engineering are each one
of its own passes. A panel by axis contradicts a skill this project ships, and
it gives each reviewer a narrower brief than a single reviewer would have had.

Every reviewer in a group runs that group's whole skill. Independence is what
varies between reviewers, and the rubric stays the same.

## Step 1: Start the group

A repository has one or more review groups, and each group has its own
reviewers and its own skill. List them in the order they run:

```bash
wfctl review groups
```

```text
security  reviewing-security  s1 s2 s3 claude
code      code-review         c1 c2 c3 claude
```

The second column is the skill each of the group's reviewers follows. Unless
the trunk marks a first group, described below, security and code run first,
in that order, and any group the repository adds runs after them. Run this
skill once per group, in that order. Commit each group's fixes before the next
group starts, so the code group reviews the security group's fixes and a later
group reviews both.

A repository can mark one group with `"when": "first"` in the trunk's
`wfctl.json`, such as a CodeRabbit group with an hourly limit. That group is
listed ahead of security and code, and it reviews once per branch. Run it
first, commit fixes for what it finds, and then run the other groups, which
review those fixes. After its one review, later commits don't need it, so
don't run it again when a later round repeats security and code. The
exception is a rebase that drops the commit it reviewed. The branch then owes
the first group again, so run it again before the others.

`review start` refuses every other group until the first group has reviewed:

```text
✗ rabbit runs first, and it hasn't reviewed this branch yet
  Run wfctl review start rabbit, commit fixes for what it finds, then start security.
  If rabbit can't run, ask the user to sign off on rabbit alone: wfctl review sign-off --group rabbit --head <sha>
```

If the first group can't run, for example because its CLI isn't installed or
its hourly limit is used up, tell the user and ask them to sign off on that
group alone. If they say to, run `wfctl review sign-off --group <name> --head
<sha>` with the branch's head commit. Never ask for an ordinary sign-off
instead, since that one also skips security and code.

Before starting a group whose skill is `testing-review`, read that skill's
`### Reconciling post-code findings`, since its paragraph on running
`wfctl verify` at the head comes before `review start`.

Start the group:

```bash
wfctl review start security --reason correction --from-fixes 1
```

The two options record why the run happened, for `wfctl measure`. `--reason` is
`first` for a group's first run on the branch, `correction` when the commits
since the last run fix its findings, `changed-input` when they change something
else, `asked` when the user asked for the run, and `other` for anything else.
`--from-fixes` is how many of the previous run's findings in this group were
caused by earlier fixes. Leave it out on a first run, or when you can't tell,
since a guessed 0 reads as a measured one.

```text
security run 003 · delivery 1 · round 3 of 4 · 2 commits since a1b2c3d · head 9f8e7d6
run: <state>/reviews/security/runs/003/run.json
reports: <private>/reviews/security/runs/003/
s1 claude
s2 claude
s3 codex  codex exec --sandbox read-only
```

wfctl writes a run record, `run.json`, at the path on the `run:` line. The
reports go in a different folder, the one on the `reports:` line, which no
repository can commit. The record lists the reviewers it expects, the run's
head, and the commits the run covers, which are every commit since the group
last completed a run. Each reviewer reads the commits from that file, so every
reviewer reviews the same commits and wfctl counts the same ones.

When the group has nothing new to review, `review start` prints
`security is up to date at 9f8e7d6` and writes nothing. Go on to the next group.
After a sign-off, `review start` runs the group again, up to `review.rounds`
more times, and its header names the sign-off. Once those rounds are used and
the sign-off covers every commit left, `review start` says nothing is left to
review and exits 0. Go on to the next group. When it refuses
at the cap, stop and follow `opening-a-change` Step 1, which asks the user
whether they want more rounds, a new delivery, or a sign-off. After either of the
first two, run `review start` again, since neither marks a commit as reviewed.

If wfctl was upgraded partway through an issue with more than one branch, or the
refusal says "at most" and "record which branch", it can leave out another
branch's older reviews. Before the user signs off, read each group's latest
reports on every branch for the issue, including merged and deleted ones, as
`opening-a-change` Step 1 says.

Under auto-approve, the refusal's second line says so, and the cap ends the
review instead. In every round before that, don't defer a blocker, a security
finding, or a material finding: fix it on this branch. If the fix doesn't
belong on this branch, stop and ask the user, who decides whether to fix it
first in a separate worktree. If the refusal's second line names `wfctl review
start <group>`, run that group's next round and file nothing yet, even when
its last round had a blocker, since that round reviews your fix. If the line
asks the user to sign off, stop and ask. Once the line names `wfctl review
agent-sign-off`, read each group's last round. If a group's last round has a
blocker, or a group reported a blocker or a security finding you didn't fix in
any round since the user's last sign-off, stop and ask the user, without
filing anything. Do the same for a material finding that wasn't fixed or
couldn't be checked in any round since the user's last sign-off. An issue on a
public tracker can describe an exploit before its fix ships, and a PR signed
off over a blocker is one the user shouldn't merge. Each round reviews only
the commits since the round before, so a finding you deferred in an early
round doesn't show up in the last one. Stop and ask the same way, whatever its
priority, for a question in the test plan only a person answers, or a finding
that the change departs from the testing policy, as `opening-a-change` Step 1
lists them. Filing an issue doesn't answer one. Otherwise file an issue for
each nonmaterial finding you didn't fix, through the `writing-an-issue` skill
as agent-initiated, and link each issue in its finding's row of the
disposition table. A security finding stops the run before anything is filed,
so this path never passes `--security`. If `writing-an-issue` judges a finding
from any group to be a security finding, it hands the finding back unfiled.
Stop and ask the user, the same as for a security group's finding. A finding
you rejected isn't filed. Then run `wfctl review agent-sign-off --head <sha>`
with the branch's head commit, as `opening-a-change` Step 1 says.

A line with `✗ unavailable` names a reviewer whose model's command isn't on
`PATH`, or whose model has no command in the trunk's `wfctl.json`. wfctl leaves
it out of the run and prints a `⚠` line saying which. Pass
that line on to the person you're working for, since a group with a model left
out is a smaller panel than the repository asked for.

## Step 2: Dispatch

A line with `model=`, such as `c1 claude model=sonnet`, names the model the
user asked for with `wfctl config review`. Start that reviewer on it. If your
host can't set a reviewer's model, tell the user before any reviewer starts,
since the run record would name a model the reviewer didn't run on. Never
change the model on your own. Pass each `⚠` override line on to the user too,
since an override can mean a smaller panel than the repository asked for.

Launch one reviewer per id `review start` printed, and give each one only three
values: its id, the path on the `run:` line, and the reports folder. Don't give
a reviewer a commit range or a trunk branch to build one from. `run.json`
already holds the commits, and a range built with `git diff` or `git log`
includes merge commits and the commits a merge brought in from the trunk, which
wfctl leaves out.

Each reviewer also gets what the change is supposed to do, such as its spec,
plan, or issue, and the
project's rules. Never give it your session history, and never another
reviewer's findings. A reviewer primed with your reasoning or with the first
reviewer's report is not a second opinion. If your host can't start a
reviewer with a clean context, write no report under its id, tell the person
you're working for, and leave the run incomplete for them to decide.

Every dispatch instruction carries these seven:

- **Read the group's skill by its path and follow it,** such as
  `.agents/skills/code-review/SKILL.md` for the code group or
  `.agents/skills/reviewing-security/SKILL.md` for the security group. Don't
  invoke a Skill named `code-review`, or a Skill with any group's skill name.
  The path matters because a host can ship its own command under the same
  name, and a reviewer that uses the Skill tool gets the host's command
  instead of this rubric. Claude Code's built-in `/code-review` is a different
  review. It fans out helper agents that report into your session and never
  receive the bullets below, and on two panels an agent running under it
  edited the shared tree. Give the path rather than pasting the rubric, so that
  each reviewer reads all of it and not your summary of it.
- **Review the commits listed in `run.json`, at the path on the `run:` line,**
  each with `git show <sha>`, and report a finding only if it's still there at the run's
  `head`.
- **Write the report to `<reports folder>/<id>.md`.** The report includes a
  `Reviewed: <sha>` line naming the run's head, and its last line is the
  verdict. wfctl counts a report only when its `Reviewed:` line names the head
  with at least seven digits and it ends with `Verdict: Approve` or
  `Verdict: Request changes`. A report cut off partway has no verdict at its
  end, so it doesn't count.
- **Say which passes ran and what each covered,** whether or not it found
  anything. `code-review` Step 5 ends a clean report at the over-engineering
  metric and a verdict. That shows a reviewer worked, but not what it looked
  at. This skill's Step 5 gives a reviewer that found nothing a row whose
  Finding cell carries its coverage, and this bullet is how that requirement
  reaches the reviewer.
- **Report only. Change nothing.** Reviewers share a worktree with each other
  and with you. Three agents editing a tree a fourth is reading corrupts all
  four, and you can't recover afterwards, since you can't tell whose
  half-applied edit produced the state you're looking at. A reviewer writing
  its own report isn't editing the tree, but touching anything under review
  is. Anything the project later reads back as evidence is off limits too,
  including files outside the tree. Under wfctl, that means `wfctl verify`
  and `wfctl verify --light`. Each writes one record per branch outside the
  worktree, so a reviewer that runs either replaces the parent's proof of
  done with one taken mid-review.
- **Report any design decision nothing on the change covers:** new stored
  state, a new file or setting the code reads, a new command or flag, or a
  boundary drawn or moved. A record or spec that the change names covers the
  decision. The change calling itself a bug fix doesn't. When the branch
  recorded that it needs no spec, `wfctl status --json` carries the reason in
  its `no_spec` field. That reason answers the three spec questions from step
  1 of `.agents/skills/design-passes`, so report any part of the diff that
  contradicts one of its answers. No check confirms the
  author asked before writing code, and an agent that skipped the question can
  still record "no" afterwards.
  A reviewer that reads only the diff is the first reader who didn't write it,
  so it is best placed to notice. The coordinator shows these findings in the
  table before the PR opens, and the author writes the "Needs a spec?" answer
  after reading them.
- **Read `brief.md` in the reports folder before the commits.** Do this when
  `run.json` has a `brief` field. wfctl writes the brief for every run after
  a group's first, from the group's earlier runs and their recorded findings.
  The brief is context, not a verdict, so you still review every commit under
  the group's skill. Put one line above the `Reviewed:` line of your report
  saying whether you read the brief: `Brief: read`, `Brief: not read`, or
  `Brief: none` when `run.json` has no `brief` field. It goes above, since
  wfctl counts a report only when its last line is the verdict. Use the brief
  three ways:
  1. For each commit marked as correcting a finding, check that it fixes that
     finding and breaks nothing around it.
  2. Raise a rejected finding again only when the evidence at the run's head
     contradicts the recorded check, and say why.
  3. Give each commit marked `no earlier finding` or `no recorded finding`,
     and the code it changes, the group's whole skill.

**A security reviewer's brief states no security bar and names no threat-model
record.** When the change touches a security control, `reviewing-security`
has the reviewer find the control's threat model and judge against the version
the user accepted. A bar written into the brief can be stricter or looser than
that record. On #792 the brief said the guard must not let any real accept
through, which the guard had never promised, and three security rounds chased
forms it had already given up. Naming the record isn't safe either, since a
brief that names one record can leave another out. Say what the change is
meant to do, as the bullets above ask, and leave the bar to the record.

Dispatch them in parallel, since they are independent by design. Sharing one
tree is a deliberate choice, not a limitation to work around. A harness that
gives each reviewer its own worktree removes the need for the report-only rule
but gains nothing, since a reviewer produces findings and the parent does the
verification either way.

### A reviewer on another model

A line with a command after the model, such as `s3 codex  codex exec --sandbox
read-only`, is a reviewer you run yourself. The command comes from the
`review.commands` key in `wfctl.json` on the trunk, not the branch under review,
so a branch can't change the command its own review runs. In a repository you
don't own, read the trunk's copy of that key before running the command, as you
would read a hook the repository ships.

Use the scratch folder your harness gives you, never a fixed path such as
`/tmp/panel/`. Another session, or another user on the same machine, can write
to a shared path, and a report planted there would be relayed as this run's.

To run the reviewer:

1. Write the reviewer's whole prompt, with the seven instructions above, to a
   file in your scratch folder.
2. Run the printed command with that file as its input, and redirect its output
   to a second file:

   ```bash
   codex exec --sandbox read-only < <scratch folder>/s3-prompt.md > <scratch folder>/s3-report.md
   ```

3. Relay the output file, as the next section describes, with the reason
   `read-only sandbox`.

### A reviewer that couldn't write its report

A reviewer whose write was denied, or one on a read-only model, returns its
report to you instead of writing it. Save the reply to a file in your scratch
folder with your own file tool, then relay it:

```bash
wfctl relay s2 --reason "write denied" --from <scratch folder>/s2-report.md
```

wfctl saves the report under that id in the group's latest run, marked as
relayed with the reason, and the roster shows the reason on that reviewer's
line. wfctl refuses a relay with no reason.

**Never put a report in a command's text,** whether in a heredoc, an `echo`, or
an argument. The worktree guard matches command text, and a security report
quotes the commands the guard refuses, such as `gh pr create`. The guard then
refuses any command carrying the report while the branch is unreviewed, and the
branch is always unreviewed during a run. A file keeps the report out of the
text the guard reads, which is why `wfctl relay` reads the report only from
`--from`.

Check each relay reason against what you saw. If the reviewer wasn't really
blocked, such as a reviewer that said its write was denied when no denial
reached you, tell the person you're working for. A reviewer that could write
and didn't is a gap in the process that the roster can't show.

**Most often, another skill triggers this one, not something a person said.**
`.agents/skills/opening-a-change/SKILL.md` runs this skill for every group
before a PR opens. An unattended run takes that path, since nobody says
anything and the description above matches nothing (#187).

The reconciled table from Step 5 is this skill's output, and it goes to the
person you're working for, in the conversation. A change description carries
nothing from the panel. `opening-a-change` says the same: no finding of any
disposition, no table, and no roster or status line.

**Comments already on the change are panel members you didn't pay for,** such as
a bot's review or a person's note. Collect them in the same pass. They qualify
because whoever wrote them never had your session. They read the change and
nothing else, which is what this step hands a dispatched reviewer and the only
thing a panel buys. wfctl doesn't count them, since they aren't reviewers in
the run. As a result, they never move a group's record forward. Name them on
the roster line in Step 5, beside the run's reviewers.

## Step 3: Let wfctl confirm every reviewer reported

**This is the step the skill exists for.** In a fan-out, a reviewer that
returns nothing looks the same as a reviewer that found nothing, and an agent
will report the second. One real run produced the completion message *"this is
the completion notification for the review I already relayed above — same
finding, nothing new. No action needed"* for a review that had never arrived.
Asked again, that reviewer produced the only confirmed correctness defect in
the change.

That's why you don't count reports from memory, and you don't count them
yourself. wfctl checks the reports folder against the reviewers it expected:

```bash
wfctl review check security
```

```text
security run 003 · head 9f8e7d6
s1 claude ✓
s2 claude ✓ relayed: write denied
s3 codex  ✗ no report
incomplete: 1 of 3 expected reports missing
```

The roster comes from `run.json`, never from the files on disk, so a reviewer
that never wrote a file shows as `✗ no report` rather than dropping out of the
count. Once every expected report counts, the last line reads
`complete: security reviewed through 9f8e7d6`, and wfctl moves the group's last
reviewed commit to the head. Any other result exits 1.

wfctl accepts a verdict in each form this project's reviewers write it. The
four forms in this project's own spec root all count: `Verdict:`,
`**Verdict: Approve**`, `## Verdict`, and `### Verdict`. Prose that only
mentions a verdict doesn't count.
`test_report_counts_with_each_verdict_spelling_reviewers_use` fails if any of
those forms stops counting, so read it before tightening the rule.

A `✗` line carries one of these reasons:

| Reason | What it means | What to do |
| --- | --- | --- |
| `no report` | nothing on disk for that id | wait if the reviewer is still running, otherwise re-ask it |
| `names <sha>, not <head>` | it reviewed another commit | re-ask it, naming the head |
| `no Reviewed: line` | it didn't say which commit it reviewed | re-ask it |
| `no verdict at the end` | the report has no verdict as its last line | re-ask it |
| `can't read report: <error>` | the file is there and unreadable | re-ask it |
| `unavailable: <reason>` | its model couldn't run | nothing; the run doesn't wait for it |

**`no report` is two different states, and only one of them is a failure.** A
reviewer still running has written nothing yet, and that is the normal state
while a panel works. You can read the roster then, as long as you don't record
the result. A reviewer that has finished and left no report is a failure, not a
pass. Judge whether a reviewer has finished by what the dispatch tells you, not
by what the reviewer says. A reviewer's own "I already reported" is the
recollection this step exists to doubt. The end of its run is something you
observe, so you don't have to take the reviewer's word for it. If you write `✗ no report` into the
table for a reviewer that was only slow, you pay for that reviewer's work twice
and put a false statement in the table (#173).

**A finished reviewer with no counted report gets asked again.** Ask it for its
findings in the format `.agents/skills/code-review/SKILL.md` specifies, or the
format of its group's skill, and remind it to read that file rather than invoke
a Skill named `code-review`. A reviewer that wrote nothing may have run the
host's command the first time, and a re-ask that names the skill sends it back
to that command. If a reviewer insists it already reported, ask again,
since the report is the evidence and its recollection is not. A reviewer that
still reports nothing after the re-ask didn't run, so dispatch a replacement
under the same id. A file with no verdict is also the most likely sign that a
reviewer ran the host's command, since that command's output has no verdict
line.

Run `wfctl review check` again after each re-ask, until the last line reads
`complete`. A group isn't done until then, and don't start the next group
before it is.

A run where no reviewer could run never completes. `review check` prints
`incomplete: no reviewer in security could run`. The only ways forward are to
make a model available or to have a person sign off. Tell the person, since the
sign-off is their decision. If the group is the first group, ask for the
`--group` sign-off described above. Otherwise, if they say to sign off, run
`wfctl review sign-off --head <sha>` with the branch's head commit, and Claude Code asks them
to approve it first. In a host that can't ask first, the guard refuses the
sign-off, so the user runs it in their own terminal.

### The roster is the whole panel

wfctl checks that every reviewer it expected reported. You check the reverse,
that every report came from a reviewer you dispatched, and skipping that check
lets a stranger's report in.

**A report from an agent you didn't dispatch is not a reviewer's, and being
right doesn't make it one.** On one run, two agents this panel never
dispatched finished while all three real reviewers were still working, and
reported on the same diff through the same channel the reviewers use. One of
their findings was a genuine defect. The panel found it independently forty
minutes later and confirmed it by mutation (#205). A session that folded it in
would have taken a true finding from a source with no independence behind it,
and nothing would have told it so. That's why the rule has no "unless it is
correct" exception: when you read a contaminated report, it looks correct.

**The disqualifier is inheriting your context, not the agent's type.** This
skill hands a reviewer the run, the intent, and the project's rules, and never
your session history. An agent that inherited your context has already read
your reasoning, so its agreement with you is evidence about your reasoning
rather than about the diff. An agent's type can't tell you whether it inherited
your context. Of the two agents above, `ListAgents` listed one as a fork and
didn't list the other, so a rule keyed on type catches one of the two.
Comparing against the ids you dispatched catches both.

wfctl counts only the files named for the run's ids, so a stranger's file in
the reports folder never counts toward a run. A report that arrives as a
completion notification leaves no file, so as each one arrives, check the id it
reports under against the ids `review start` printed.

A report from outside the panel doesn't enter the roster line, doesn't get a
disposition row, and isn't re-asked, because you never asked it for anything.
Name it under the table instead, so a reader can see that five reports arrived
and three of them came from the panel.

## Step 4: Reconcile and verify

Read the reports the roster counts and the comments already on the change, all
of them and nothing else. Then group the findings:

- **Two or more reviewers, same defect** → evidence. Verify it anyway, and
  verify it first.
- **One reviewer only** → a hypothesis, not noise. Don't try to predict how
  often this happens. One three-reviewer run produced three separate sets of
  findings with no overlap, and the most valuable finding came from one
  reviewer alone. The next run produced unanimous agreement on a single defect.
  Both are normal. Verify a lone finding, and don't discount it.
- **Reviewers contradicting each other** → they read the same code and
  disagree, which means the code supports two readings. That is a finding in
  itself.

`wfctl review findings` numbers each finding by its severity line, such as
`WARNING file:L4 — …` or `* Severity: High`. Read each report for a concern
written any other way, such as one raised only in prose under `Verdict:
Approve`. If you find one, ask that reviewer to rewrite only the format, so the
concern gets its own severity line, without starting a new review. If the
reviewer has already exited, start the same model again with its report and
that one instruction. Check that no finding was added, removed, or changed.
Don't make a `<slot>.before-format.md` copy yourself. `wfctl` writes it when it
refuses a report, and it then accepts changes only on the lines it flagged.

Then resolve each finding by
`.agents/skills/resolving-engineering-findings/SKILL.md`. Don't delegate this
or fan it out, since checking findings from several reviewers against one
codebase is the synthesis a parent can't hand off.

Check each fix commit's `Corrects` name against the finding it fixed. A rule
given two names slips past the count that stops a third correction.

In the real run, this step changed the disposition of half the findings, and
two of the four would have been wrong to apply as written.

## Step 5: Report a disposition table

List every finding from every reviewer, with what you did about it and why.
Don't leave one out, since an unmentioned finding looks like one nobody raised.

Report the table to the person in the conversation, not in a change
description. That holds for every later round on a change that is already open,
too. One description that gained a row each round grew to 15 rows, 12 of them
already applied.

When several groups ran, report one table covering all of them, and name each
reviewer by its id and model, such as `s3 codex`.

```
## Review panel: <target> — security and code, 6 reviewers, 4 findings

| # | Reviewer | Finding | Disposition |
|---|---|---|---|
| 1 | s2 claude | the guard reads the hook's own directory, not the payload's `cwd` | applied — reproduced it first |
| 2 | s3 codex | `--auto` merges a head the check never judged | applied — confirmed `gh` accepts it |
| 3 | c1 claude | the mirror-membership test is near-tautological | accepted — for a sharper reason than the one given (see below) |
| 4 | c2 claude | the `_MIRRORED_SKILLS` comment rationale doesn't apply here | rejected — ran test_the_pinned_set_is_the_whole_intersection, which fails without the entry |
| — | s1 claude | no findings — both security reviews over the 2 commits in run 003 | clean |
| — | c3 claude | no findings — eight passes over the installer, the fence, and its tests | clean |

roster: s1 ✓  s2 ✓  s3 ✓ relayed: read-only sandbox  c1 ✓  c2 ✓  c3 ✓ (c2 re-asked once)
```

A finding gets one of the five dispositions in
`resolving-engineering-findings`: **applied**, **accepted**, **rejected**,
**unverified**, or **deferred**. A rejected row names the check that settled
it, the file and line you read or the test you ran and its result. A finding
you can't check in this run is **unverified**, names the check that would
settle it, and counts as open. A run where every finding was applied hasn't
exercised the reconciliation, and it has only relayed three reports. `clean`
also appears in that column but isn't a disposition, since it disposes of no
finding and carries no reason.

A group whose skill is `testing-review` reconciles by that skill's
`### Reconciling post-code findings`, not by the five dispositions alone. A
testing finding can also take `escalated`, a disposition for testing
findings only, when an obligation needs a person to close it. Read that
section before giving any testing finding a disposition, since it rules out
some rejections and bars recording a risk as accepted unless a person
accepted it.

Under auto-approve, a blocker or a security finding you verified is applied
in the same round, never deferred or left for later. wfctl reads only each
group's last round, so a finding left in an earlier round isn't caught by
anything but you. If the fix doesn't belong on this branch, stop and ask the
user, as Step 1 says. A material finding is the same: apply it or ask.

**A reviewer that found nothing gets a row, not a tick.** Its `#` cell holds
`—`, not a number or an empty cell, since there is nothing to number and a
blank cell in a pipe table looks like an omission. Its Finding cell holds what
the report says it covered. A clean review is a result the panel paid for, and
the roster line can't show it. `c3 ✓` only shows that a report counted, and a
reviewer gets the same mark for a page of blockers.

**Every name in the Reviewer column is on the roster line.** The line carries
the whole panel: the ids wfctl counted, and the free members named beside them.
If a name in the column isn't on the line, it is a report from outside the
panel, and anyone reading the table can see that. The roster line records a
re-ask by its outcome, `c2 ✓ (re-asked once)`, never by its history. Name a
report this skill excluded below the roster, by id, without counting it:

```
roster: s1 ✓  s2 ✓  s3 ✓  c1 ✓  c2 ✓  c3 ✓  + codex (review comment on the PR)
not read: correctness-angles, r4 — agents this panel did not dispatch
```

### Record the table

Once the table is reported, record each completed run with `wfctl review
findings`, so `wfctl measure` can show what was decided. Write one JSON list per
group to a scratch file, with one entry for every severity line in that run's
reports:

```json
[
  {"slot": "s2", "n": 1, "disposition": "applied",
   "evidence": {"kind": "test", "ref": "tests/test_x.py::test_y"},
   "commits": ["3f2a9c1e"], "rule": "guard/notes-write",
   "summary": "the guard reads the hook's own directory"},
  {"slot": "c1", "n": 1, "disposition": "rejected",
   "evidence": {"kind": "code", "ref": "wfctl/guard.py:40"},
   "same_as": "code/001/c2/1"}
]
```

1. `slot` is the reviewer's id, and `n` counts that report's severity lines from
   1, in order.
2. `disposition` is one of the words above. `applied` and `accepted` need
   `commits`, the branch's commits that made the fix.
3. `evidence.kind` is `test`, `check`, `code`, `issue`, `held`, `doc`, or `none`.
   Every kind but `none` needs a `ref` that names the evidence, except on a
   security finding (item 5). `deferred` takes `issue`,
   `none` goes only with `unverified`, and `held` only with an unverified
   security finding.
4. `same_as` names the finding this one repeats, as `<group>/<NNN>/<slot>/<n>`.
5. A security finding can't be `deferred`. It also takes no `summary`, `ref`, or
   `rule`, unless the trunk's `wfctl.json` sets `file_security_findings`. Mark
   one found outside the security group with `"security": true`, and say with
   `vulnerability` whether it's `confirmed`, a `weakness`, or `not-security`.

Then run:

```bash
wfctl review findings <group> --file <table.json>
```

A run with no findings still needs a table, `[]`, or the fixes from the run
before it can read `unverified`.

It takes the group's latest completed run, or `--run N`. Nothing is written when
it refuses, and each `✗` line names what to fix:

1. A line that opens like a finding in a form wfctl can't number, or a `Request
   changes` verdict with no numbered finding. wfctl keeps the original as
   `<slot>.before-format.md`. Ask the reviewer to rewrite only the format of the
   lines it named, and run the command again. Don't start a new review. If the
   `✗` line says to add a severity line, ask it to keep every line and add one
   for each concern.
2. A report that differs from its `.before-format.md` copy in more than those
   lines, or no longer counts. Restore the original, then start a new run.
3. A missing or wrong entry. Fix the table and run again.

## Step 6: Hand back to the pipeline

When `wfctl status` lists `review` as a step, this panel is that step, and an
unattended run reached it from `EXECUTE_COMMAND`. Invoke `speckit-orchestrate`
once the table is reported. It reads whether every group has reviewed HEAD and
says what comes next: the story complete, or another round when a fix commit
left a group behind.

Don't decide that yourself. Only `wfctl review check` completing a run and a
person's sign-off mark the step done, so the agent that ran the panel doesn't
mark its own review finished.

## Red flags

- Recording a reviewer as clean because it said it had nothing to add. This
  skill was written after that sentence. A report earns a `clean` row
  by naming what it covered, not by declining to.
- Counting reports yourself instead of reading `wfctl review check`, or
  starting the next group before the last line says `complete`.
- Giving a reviewer a commit range or a trunk branch instead of the reports
  folder. Its review then covers commits wfctl doesn't count.
- Putting a report in a command's text instead of relaying it from a file.
- Giving each reviewer a different lens. That is a coverage split, and
  `code-review` already covers those axes in one pass.
- Letting a reviewer edit the tree, or fixing findings while reviewers are
  still running. Both corrupt the diff the others are reading.
- Handing reviewer 2 what reviewer 1 found, or handing any of them your session
  history. Both destroy the independence that is the only thing a panel buys.
- Reconciling a report from an agent you didn't dispatch. A correct one is hard
  to catch, but being correct doesn't make it a panel member.
- Applying findings straight from the reports. Half of them changed shape under
  verification.
- A disposition table with fewer rows than the findings collected.
