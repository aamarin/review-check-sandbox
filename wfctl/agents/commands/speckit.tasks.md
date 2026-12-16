---
description: Generate an actionable, dependency-ordered tasks.md for the feature based on available design artifacts.
handoffs:
  - label: Analyze For Consistency
    agent: speckit.analyze
    prompt: Run a project analysis for consistency
    send: true
  - label: Implement Project
    agent: speckit.implement
    prompt: Start the implementation in phases
    send: true
allowed-tools: Read Glob Write Edit Bash(.specify/scripts/bash/check-prerequisites.sh*) Bash(wfctl feature-paths*) Bash(wfctl state-dir*) Bash(cat *) Bash(git hash-object*) Bash(wfctl check security-findings*) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(wfctl arch context*)
---

## User Input

```text
$ARGUMENTS
```

You **MUST** consider the user input before proceeding (if not empty).

Read `.agents/skills/speckit-tasks/SKILL.md` (or `../skills/speckit-tasks/SKILL.md` relative to this file, if `.agents/skills` isn't present) for the complete task generation workflow.

## Read this feature's design records

Follow `.agents/skills/reading-design-records/SKILL.md` (or
`../skills/reading-design-records/SKILL.md` relative to this file, if
`.agents/skills` isn't present). It owns how the list is resolved, the four
states, and how they are reported. What it does not own is when this step reads
them, which is below.

**Before generating tasks**, not after. A task that reverses a recorded decision
is a defect `/speckit.analyze` reports as pass G; writing it and catching it one
step later is worse than not writing it.

## Resolve undecided MAJORs before generating tasks

Before generating tasks, read `FEATURE_DIR/plan-review.md`,
`FEATURE_DIR/plan.md`, and the `## In Flight` lines of the handoff,
`$(wfctl state-dir)/session-summary.md`.

If `plan.md` has an unanswered "Open for the maintainer" item, generate no
tasks, with auto-approve on or off. An answer that doesn't name who gave it
and where counts as no answer. Name each unanswered item and stop, since only
the maintainer can answer it.

When the maintainer answers during this step, record the answer in both files:
under the item in `plan.md`, and as an `answered:` line under `Open
clarifications` in `test-plan.md`. In each one, quote the maintainer's words, and
say who gave the answer and where. The
`answered:` line has this form:

`- <id> answered: <person>: "<their words>" (<where, with the date>)`

The ID is the `Escalations` entry the item points to, or the finding's ID when
it points to none. Never write it under `Escalations`, since the testing review
reads that section and would be out of date. For the place, prefer an issue
comment from the maintainer's own account, since the post-code testing review
reads the answer where the line says it was given. It can't read a
conversation, so it asks the maintainer to confirm an answer given only there.
Name a conversation by its date, and never write "this session". If an
escalation has no item in `plan.md`, write only its `answered:` line. Once the
answer is recorded under the item, run `/plan-review`, which reads the answer,
and then `/speckit.tasks` again.

A recorded answer stays valid in every later session. Its evidence is the answer
itself, with who gave it and where. Don't ask again because this session didn't
hear it, even when it names a session of this command from today. Ask again only
when that evidence is missing, the two files disagree, the issue comment it names
isn't there or isn't from the maintainer's own account, or the question has
changed since. An answer that says only that the maintainer has the outcome still
follows the security rule below.

An answer about a security finding follows "What a security finding puts in the
plan files" in the `/plan-review` command, since `plan.md` is pushed. To see whether that rule is
on, run `wfctl check security-findings`.

An `Escalations` entry in `test-plan.md` whose `Decides` names the maintainer
stops this step the same way while it has no `answered:` line and no answered
item. A plan sign-off answers neither.

With no unanswered item, an open
MAJOR finding in the report needs a counting `deferred` or `rejected` line in
the handoff, as section 1 of the `/plan-review` command defines them. A MAJOR
whose item the maintainer has answered needs a line like any other. If an open
MAJOR has none, run `/plan-review` first and generate no tasks. That run
resolves the MAJOR, by revising or by a review that continues into revising,
so run `/speckit.tasks` again once it hands back. Everything this step reads is on disk,
so it works the same after a restart or a context compaction. It's an
instruction rather than a wfctl check, and nothing else stops tasks on an
undecided MAJOR until the durable finding record in #1159 exists.

## Carry the test plan's obligations

Read `FEATURE_DIR/test-plan.md` before generating tasks. First recompute each row of its
`Inputs` table, as its contract says, and if a row doesn't match, a planning file has no row, or there's
no `test-plan.md`, run `/test-planning` and come back. After that run, check
its `Escalations` again as the section above says, and stop if one is open.

Then read `Open clarifications`. Each `answered:` line that gives an outcome
needs an obligation whose `Source` cites it, and so does one that says the
maintainer has the outcome. If one has none, run `/test-planning` to add it and
then `/plan-review`, and generate no tasks in this run. The answer changes no
input, so nothing else notices that its outcome has no test. A line that defers
the question, or settles something other than what the change must do, needs
none.

1. Each test task names the obligation IDs it carries, after its story label,
   as `[O1, O4]`. A reviewer reads that tag to trace a test back to the
   behavior it shows.
2. Every obligation whose disposition is `planned` gets a task. One whose
   disposition is `reused` needs none, since its test already exists.

The tag is part of the task's text, which wfctl matches on when it compares the
task list against the copy `wfctl step complete implement` took. So retagging a
task that's still incomplete after `wfctl step complete implement` runs reads as
a new task and reopens the step. A ticked task isn't compared, so retagging one
changes nothing.

