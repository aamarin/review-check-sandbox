---
name: 'speckit-brainstorm'
description: 'Use when the pipeline reports `brainstorm` as the current step, or when `wfctl status` gives `/speckit.brainstorm` as the next command — runs the four design levels over a feature, writes the level-2 and level-3 records, and produces `design.md` for speckit pickup.'
allowed-tools: Read Glob Write Bash(wfctl feature-paths*) Bash(wfctl status*) Bash(wfctl arch-root*) Bash(wfctl arch context*) Bash(wfctl arch check*) Bash(wfctl arch none*) Bash(wfctl step none brainstorm.software-design *) Bash(wfctl arch check-accept *) Bash(wfctl arch agent-accept *) Bash(mkdir*) Bash(git log*) Bash(git add*) Bash(git commit*) Bash(cat *) Bash(git hash-object*) Bash(wfctl issue view*) Bash(wfctl issue content*)
compatibility: 'Requires wfctl to be installed'
---

# Brainstorm

Read `AGENTS.md` at the repository root for project overrides. It is optional —
if the file is absent, proceed silently. Then invoke the `design-levels` skill —
it governs which level each question gets answered at, and its gates run
throughout — and follow the `brainstorming` skill exactly.

Read which mode this feature is in before the first gate:

```bash
wfctl status --json      # read `auto_approve`
```

`false` is the default and today's behaviour: every pause below happens as
written. Treat any other answer — the key absent, the command failing, an older
wfctl — as `false`; the mode is the thing that removes a human, so an
inconclusive read has to leave one in.

When the answer is `false`, read
`.agents/skills/start-session/references/asking-the-user.md` before the first
question, and follow it for each design question and each approval you ask for.

`true` moves where the approval happens, and this skill is where that override
is stated. `brainstorming` and `idea-refine` are upstream-derived and stay
unedited (`vendor-upstream-skills`, accepted: *"Prefer layering to editing"*), so
they still read as unconditional and **this skill is the layer above them** — not
the `/speckit.brainstorm` wrapper, which points here and states no rule of its
own. A typed command and a model-initiated invocation reach the same file, so
there is one layer to read rather than two free to disagree. Five pauses, all of
them theirs, none of them wrong to have been written that way:

| Where it pauses | Under `auto_approve: true` |
|---|---|
| `brainstorming`'s HARD-GATE — no implementation "until the user has approved it" | The design is still presented, at every level, and still not skipped. What changes is who approves: each gate's answer goes into its record and the reviewer approves at the PR. Descending is not "taking implementation action" — the HARD-GATE's subject is code, and it still binds. |
| Step 3, one clarifying question at a time | Answer them yourself from the codebase and the tracker, and write each answer *and its basis* into the design. A question decided silently is the failure this step exists to prevent, and nobody being there to ask does not make it acceptable. |
| Step 5, approval after each level, and the two human diamonds in the `dot` flow | State the gate's answer in the form `design-levels` gives it, into the record, and descend. The flow's diamonds resolve to "yes" — they are not skipped. |
| `idea-refine`'s Phase 1 questions, which say "Do NOT proceed until you understand who this is for and what success looks like", and Phase 2, which starts "After the user reacts to Phase 1" | Don't wait for either. The approved design already says who the change is for and what success looks like, so take each answer from it and write the answer and its basis into `design.md`. Then react to the variations yourself: keep the direction the design approved, and say in one line why each other variation was set aside. A question the design doesn't answer is settled the way the step 3 row says, from the codebase and the tracker, and never silently. |
| Step 7 and the User Review Gate; `idea-refine`'s "Only save if they confirm" | Do not wait. Say which mode you are in, in one line, and write `design.md` — unless one is already there, in which case the re-entry rule below governs and this row does not license overwriting it. This is the pause that would otherwise strand the whole mode: an auto-approving run that stops here has done all the work and produced none of the artifact the reviewer was going to read. |

**None of this waives a record.** An auto-approving pass documents more than an
attended one, not less — every gate is still answered out loud, in its rendered
form, because those answers are what generate the level-3 requirements. A record
whose `Considered` is empty has skipped its gate more quietly, not passed it.
`wfctl`'s design gate holds a design step that produced no record — in both
modes, and it is unchanged by this file. It reports through the pipeline rather
than refusing the command: the step reads `in_progress` with the reason on it,
and `status`, `next` and `resume` all say so. Under `auto_approve` that is the
same stop it always was, arriving as state rather than as an exit code.

Under `auto_approve` the level-3 "no" is yours to give: when the change makes
no structural choice, run `wfctl step none brainstorm.software-design --reason
"<why>"` yourself, with a real reason. When the domain page lists contexts, add
`--context <name>` and run it once for each context in `design.md` that needs
no level-3 record. It writes the reason to `exceptions/` in
the branch's spec folder, which isn't part of the PR, so copy the reason into
the PR body, where `wfctl check-body` checks for it. The person reading the PR
approves it there, the same as for `wfctl arch none`, and no separate approval
is added. The grant in this file's `allowed-tools` covers that one command line
and no other exception. It doesn't stop an exception file being written by hand,
so the person reading the reason in the PR body is what catches a wrong one.

**Records land `proposed`.** Never edit a record's status to `accepted` by
hand. That transition belongs to a command, so the `Log` line records who
accepted it. Do not paraphrase the mode as approval you were given.

**Under `auto_approve`, accept a record your branch adds as soon as it's
complete.** Complete means its `Considered` section is filled and `wfctl arch
check-accept <slug>` passes. Then run `wfctl arch agent-accept <slug>`, so
specify, plan, and every later step read the record as in force. Its `Log`
line says the agent accepted it with no person asked, and the user reviews
that decision at the PR (`agent-accepts-own-records`). The command refuses a
record that was on the trunk before this branch, a record a person accepted
before, a record with a `## Threat model` section, a testing policy, a record
that supersedes another, and any record while the mode is off. Leave a refused record
`proposed` and say in `design.md` that the user accepts it.

The person's accept, `wfctl arch accept <slug>`, isn't yours to run on your own
judgment. Run it only when the user says to accept a record, and Claude Code
asks them to approve it before it runs. In Claude Code's auto mode the guard
refuses it instead, so ask the user to switch to the default mode or run it in
their own terminal. That holds under `auto_approve` too, so don't run it to
clear a gate. `a-human-accepts-a-decision` is the record, and
`agent-accepts-own-records` narrows it to allow the agent's accept above.

Create the destination directory:

```bash
wfctl feature-paths      # prints FEATURE_DIR='…/specs/<current-branch>'
```

Read `FEATURE_DIR` from that output and `mkdir -p` it. Substitute the real path —
`<branch>` in this file is a placeholder, never a directory name. The design
document is `design.md` inside that directory.

Level-3 records are written before `idea-refine` runs, not after. Invoke
`software-design-decisions` for each structural choice that weighed a credible
alternative, once level 2's records are written and while the reasoning is still
in front of you. The order is what makes the next paragraph possible: `design.md`
lists the records by path, so they have to exist before the file that points at
them.

The records land where that skill sends them and are committed there, which is
outside `FEATURE_DIR` on purpose — `specs/` is gitignored, so a record kept
beside `design.md` reaches no reviewer. That skill owns the check that it
actually landed.

Committing them here puts a record on the branch before step 7's review gate has
approved the direction. That is the intended order and not an oversight: records
land `proposed`, which is the status for a decision nobody has ratified, and a
direction the reader rejects leaves behind the argument for why it was
considered. A record is superseded by a later one rather than deleted.

After the brainstorming session concludes, invoke the `idea-refine` skill to
sharpen the chosen direction into an actionable one-pager. Its one-pager gains a
section `idea-refine` does not itself carry:

```markdown
## Software design decisions

- <arch-root>/design/<issue>-<decision>.md — <the decision in one line>
```

**A bullet is what a consumer reads; prose in this section is not.** Four
pipeline steps now take their record list from these entries
(`.agents/skills/reading-design-records/SKILL.md`), and they take **only** the
`- <path> — <text>` lines. So the one-line statement below, saying a level was
answered with no record, must not be written as a bullet — a bullet with no
resolvable path reads as a record that has gone missing. Prose is what that line
is for, and it is why the two forms are distinguished rather than being a style
preference.

Either an absolute path or one relative to the repository root is read; a
relative path resolves against `REPO_ROOT`, never against the directory holding
`design.md`, which is outside the working tree in any repo with a declared
`spec_root`.

`wfctl arch-root` prints that root. Writing the default in is the assumption this
feature exists to remove: a repo can declare `arch_root` elsewhere, and a
one-pager naming a path no record was written to points at nothing.

Paths, never blocks. A digest of a record is a second copy of it, and the copy is
what drifts. Where a level was answered with no record, the section says so in
one line rather than being deleted — a missing section reads as a level nobody
ran. For level 3 that line is not the whole answer: brainstorm holds on its
`software-design` pass until the branch carries a record under
`<arch-root>/design/` or a claim, so a level 3 that wrote no record also runs
`wfctl step none brainstorm.software-design --reason "<why>"`. With a name list
on the domain page, that claim takes `--context <name>`, once per listed context.

Stated here rather than in `idea-refine` because that skill is upstream-derived
and fires outside this pipeline as often as inside it (`vendor-upstream-skills`),
and a one-pager written for someone with no `arch-root` has nothing to list.

**Output:** `specs/<branch>/design.md`, written by `idea-refine` — once, at final
fidelity. `brainstorming` carries its approved design here in context rather than
saving it first; a second write to that path destroys the approved design.
`/speckit.specify` reads the file from there.

When the domain page has a `Contexts` or `Outside parties` line, write the
contexts you decided on at level 2 as one line directly under the title of `design.md`, before the first
`##` heading:

```
Contexts: install-and-drift, session-continuity
```

wfctl reads only the lines above the first heading, so a copy of the line
further down the file is ignored. Use the names exactly as the domain page
spells them, comma-separated. A domain page with an `Outside parties` line and
no `Contexts` line counts as listing contexts, so put the outside parties this
change affects in the same `Contexts` line. A repo whose domain page has neither
line gets no line in `design.md`.

**If `design.md` already exists when this skill runs, do not overwrite it.**
Read it, and treat this run as answering whatever the pipeline still reports
open — usually the boundary question, since `wfctl status` holds the design step
at `▶` with the reason on it and routes back here. A re-entered design step is
the normal way that answer gets given, and the answer is a record under
`wfctl arch-root`, or `wfctl arch none --reason "<why>"` carrying a real reason.
In a repo whose domain page lists contexts, each context in the `Contexts` line
is answered separately: a record whose `governs` field names it, or
`wfctl arch none --context <name> --reason "<why>"`. The bare form is refused
there.
The step is also held when a proposed record this branch added has a drawing
`wfctl arch accept` would refuse. The reason then names the record and its first
blocker, and the fix line `wfctl arch check-accept -- <slug>` lists every
blocker and writes nothing, so the answer is an edit to that record and not a
new one. A record that was already on trunk is not judged here, even when this
branch edits it.
The step can also be held on its `software-design` pass, which asks whether the
change makes a structural choice worth recording. The answer is a record under
`<arch-root>/design/`, written with `software-design-decisions`, or
`wfctl step none brainstorm.software-design --reason "<why>"` when it makes
none. In a repo whose domain page lists contexts, each context in the `Contexts`
line is answered separately: a level-3 record whose `governs` field names it, or
`wfctl step none brainstorm.software-design --context <name> --reason "<why>"`.
The bare form is refused there, and a level-2 record doesn't answer this pass.
The design document is not what was missing; rewriting it loses the level-1 and
level-3 work and leaves the gate exactly as it was.

Prose rather than a check, deliberately. Once the file has been overwritten
there is no artifact left showing it happened, so nothing downstream could see
the violation — `a-rule-is-expressed-as-a-check` puts this case on the other
side of its own test, and delivers the rule at the moment it binds.

**Seed the test plan once `design.md` is written.** Run `/test-planning`, which
writes `test-plan.md` beside `design.md` from the design, the issue, and the
accepted testing policy. Specify, clarify, and plan refine it from there. The
plan is seeded here because `design.md` is the first file that states what the
change must do, and a plan started later is written after the requirements
that should have shaped it.

**Pipeline:** invoke `speckit-orchestrate`.

This line is the step's only exit for an agent that arrived by name. The
wrapper's `handoffs:` offers Start Specify to a human who typed the command, but
`handoffs:` is not an Agent Skills key and cannot be moved here, so a skill that
omits this line leaves a run that has written `design.md` with nothing saying
the step is over. `speckit-specify` and `speckit-delivery-plan` omit it and
are not a precedent: their wrappers carry the line instead, because the other
steps are entered through the wrapper rather than by skill name (#473).
`speckit-constitution` is no step at all.
