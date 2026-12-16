---
name: architecture-decisions
allowed-tools: Bash(wfctl arch agent-accept *)
description: 'Write an architecture decision as a durable record — one file per decision, naming which side owns a piece of truth and why the other side cannot compute it. Use when a design answers who owns a value, who computes it, or where authority for a question lives. Use when a boundary between two components is being drawn or moved. Use when a decision that is expensive to reverse has just been made in conversation and nothing has written it down.'
---

# Architecture decisions

## Overview

A record is one file holding one decision. It is not documentation of the code;
the code documents itself. It holds what the code cannot answer: what else was
considered, and which side owns the truth.

## When to Use

Write a record when a decision draws or moves a boundary:

- A piece of state or a derived value gets an owner — one side computes it, the
  other asks.
- Authority for a question moves from one component to another.
- A format, protocol or contract between two sides is fixed.
- An alternative was seriously considered and rejected for a reason that is not
  visible in the resulting code.

This is the `.agents/skills/design-levels` level-2 gate's answer in durable
form. That skill decides *which level you answer at*; this one is where a
level-2 answer lands.

**Not for**: a change that moves no boundary, whatever its kind. Most bug
fixes, refactors, renames, style changes, and library version bumps are like
that, and so is anything a code comment already carries. A record per change
is a changelog, and nobody reads a changelog to find a constraint. A bug fix
that moves a boundary does get a record, and `.agents/skills/architecture-design`
sends it here.

## Where records live

```bash
wfctl arch-root     # prints the directory; defaults to <repo>/docs/architecture
```

Ask rather than assuming: a repo can declare `arch_root` in its manifest, and
the default is not the truth. The command neither creates the directory nor
requires it to exist — a repo has no records until it writes its first one.

## Identity is the slug, and the slug is the filename

`wfctl-runs-the-check.md` is the record `wfctl-runs-the-check`. There is no
sequence number, for two reasons that both bite in this repo's workflow:

- Monotonic numbering collides. Two worktrees writing `0007-…` on the same
  afternoon both believe they took the number.
- Renumbering breaks every inbound `supersedes`, which names a slug.

For the same reason, **a record is never renamed.** A slug that turned out to be
wrong is cheaper to live with than a link that silently resolves to nothing.

One prefix is reserved. A slug starts with `testing-policy` only if the record
is a testing policy, since planning and review find a repository's policies by
that prefix alone. A proposed record that starts with it and isn't a policy is
renamed, which is the one exception to the rule above.

Name it for the decision, not the feature or the issue: `wfctl-runs-the-check`,
not `verification-work` or `issue-69`.

## Writing one

Copy `record-template.md` from this skill's directory and fill it in. The
sections are fixed, in this order: `Decision`, `Boundary`, `Context`, `Direct
baseline`, `Owns truth`, `Considered`, `Consequences`, and `Log`. All are
required except `Consequences`. The record opens with the decision and its
drawing, so a reader sees what was decided before any supporting text. Records
accepted before this order keep the old one and aren't reordered, since wfctl
finds every section by its heading, so the order doesn't change any check.
`Boundary` is not required to *write* the record, but `wfctl arch accept`
refuses one that reaches acceptance with nothing drawn there — see "The record
leads with a drawing" below. Add `supersedes` to the frontmatter only when this
record replaces one.

A record for a change that adds, removes, loosens, or tightens a security
control also carries a `## Threat model` section, written before any code. It
says who the control defends against, which forms it must keep catching, and
what it accepts, and the security reviewers judge the change against it.
[`references/threat-model.md`](references/threat-model.md) says what a security
control is and how to write each part. Put the section after `Context`.

The `governs` field lists the contexts or outside parties the record applies to,
copied from the `Contexts` or `Outside parties` line at the top of the domain
page under `domain/`. When a branch lists the contexts it changes, wfctl uses
this field to match the record to them. A name that isn't on the domain page is
reported by `wfctl doctor`, so copy the names instead of retyping them. In a
repo whose domain page has no such lines, leave the field out.

Leave the field out, too, when the record binds every change, such as a rule
that every PR commits a release note. `wfctl arch context` prints only the
records whose `governs` field names a context the branch lists, plus every
record without the field, plus every record whose field names something off the
domain page. A record that names every context today stops
printing on a branch that changes only a context added to the domain page
later, or only an outside party. A record without the field prints on every
branch.

`Boundary` holds the level-2 sketch the decision came out of, redrawn as an
**SVG** in the arch root's `drawings/` folder and linked with a markdown image.
Draw it by the rules in
[`drawing-style.md`](../design-levels/references/drawing-style.md), which says
where the file goes, how to link it, and how to look at it before committing.
`design-levels` draws the sketch in ASCII while the gate is answered, because a
terminal can't show an SVG. A record is read on GitHub, which renders the SVG
exactly as drawn. `wfctl arch context` projects only the first paragraph of
`Decision`, so no drawing reaches the terminal through the projection.

wfctl reads the SVG's `<text>` labels and checks them against the record's
prose, the same way it reads a mermaid drawing. A mermaid or ASCII fence still
passes every check, so a record that needs one isn't working around a rule. The
SVG is the default because GitHub's mermaid layout places the boxes itself,
which overlaps labels and hides the refused edge.

## The record leads with a drawing

Declare which kind of diagram the decision needs in the frontmatter's
`diagram:` key, and draw it in `## Boundary`:

| Kind | Suits a decision about | Answers |
|---|---|---|
| `data-flow` | a value moving between two sides — who computes it, who may assert it | Who owns this value, and which way does it travel? |
| `component` | a line between components — what is inside, what is outside | What has to change when this part changes? |
| `state` | the states one thing passes through — a lifecycle, a transition, a gate | What states can this be in, and what moves it between them? |
| `sequence` | an event, a poll, or a retry placed between a cause and its effect | In what order do things happen, who waits, and what is left if a step fails halfway? |

A `sequence` drawing carries a row for the step that fails, since that row is
what the kind exists to show. In an SVG, the arrow for that step carries
`class="failing-step"`. In mermaid, draw it as an `alt`, `opt`, `break` or
`critical` block, or as a lost message (`-x`). `wfctl arch accept` refuses a
`sequence` record whose drawing shows no failing step, and `wfctl doctor` warns
about one while it is still proposed. Which step counts as the failing one is
still the author's call; the refusal asks only that one is drawn.

A `data-flow` drawing that reads a file carries the branch where the file is
missing, or holds no part the decision reads, when that branch ends somewhere
different. It is the data-flow version of a sequence's failing row. The drawing
still reads correctly without it, which is why it gets left out, and files
written before the decision are usually the ones that take it. Nothing checks
for it. The first drawing for the decision that a new task reopens `implement`
left out a completion record with no copy, which covers every record written
before that decision.

Some decisions need two pictures, such as a value's path and the order the
steps happen in. Declare each kind in a list, such as `diagram: [data-flow,
sequence]`, and give each one its own `### <kind>` heading under `## Boundary`,
with its drawing below it. The heading is what tells wfctl and the reader which
drawing is which. A data-flow and a component sketch can look alike in either
format, boxes and arrows in both, so without the headings two swapped drawings
would still pass. With SVGs, each heading links its own file,
`drawings/<slug>-<kind>.svg`.

`wfctl arch accept` refuses a declared kind with no drawing under its heading, a
kind listed twice, and a `### <kind>` heading for a kind the list doesn't
declare. Each refusal names the record, the problem, and the fix. `wfctl
doctor` warns about each one while the record is proposed. A drawing above the
first heading counts for no kind, and a heading that isn't a kind, such as
`### Key`, is fine. The `sequence` drawing in a list still needs its failing
step. If the record declares one kind, the drawing can sit directly under
`## Boundary` with no heading, as before.

`state` and `sequence` are told apart by what moves. A `state` drawing follows
one thing through its states; a `sequence` drawing follows a request across
several actors, and the question it answers is what each actor holds when the
request stops partway.

The author picks the kind. wfctl checks only that the record carries a drawing
and that the declared kind is one of the four above — it never decides which
kind the decision needed, because that would mean classifying English, and a
heuristic wrong on one record in ten produces a refusal nobody can argue with
(`the-author-declares-the-diagram-kind`).

Draw with the labels this record already uses in `Owns truth` and `Decision`.
A label that introduces a concept found nowhere else in the record is what
`wfctl doctor` surfaces as a warning — not a refusal, a prompt to check whether
the drawing and the prose still agree
(`109-traceability-is-label-agreement`).

## The field that is not in MADR

`Owns truth` is the reason this format exists. Every other section appears in
MADR and in every ADR template on the market; this one does not, and it is the
single thing a level-2 design pass is run to extract.

**Both halves are required:**

```
which side owns the question   →  wfctl owns "did the check pass?"
why the other cannot compute it →  the agent cannot: a self-report is
                                   unfalsifiable
```

The second half is the one that gets dropped, and it is the one that carries the
argument. Without it the section is a role assignment, which the code already
shows, rather than a constraint, which the code cannot.

Phrase the owned thing **as the question it answers**, in quotes. "wfctl owns
verification" names a component. `wfctl owns "did the check pass, and against
which tree?"` names a question, and a question is what a later reader checks a
proposed change against.

A record reaching `accepted` without a non-empty `Owns truth` is not a lighter
record. It is the failure this feature exists to correct, wearing a new
filename.

## Status

| Value | Meaning | In force |
|---|---|---|
| `proposed` | Written, not yet agreed | no |
| `accepted` | Currently binding | **yes** |
| `superseded` | Replaced by a named successor | no |
| `rejected` | Considered and not adopted | no |
| `retired` | Governed the work, then ended with no successor | no |

Absent, empty or unrecognised reads as **not in force**, never as the common
case: presenting an unreviewed decision as binding is what the field prevents.
Write `proposed` while a human still has to agree.

### Asking the user to accept a record

Read `.agents/skills/start-session/references/asking-the-user.md` before you
ask. Say what the record decides and what changes for the user before any detail
of how it works, and then ask whether they accept it.

### Accepting your own record under auto-approve

While auto-approve is on, you accept a record your branch adds as soon as it's
complete, in whichever step wrote it, so every later step reads it as in
force. Complete means its `Considered` section is filled and `wfctl arch
check-accept <slug>` passes. Then run `wfctl arch agent-accept <slug>`. Its
`Log` line says the agent accepted the record with no person asked, and the
user reviews it at the PR (`agent-accepts-own-records`).

The command refuses, and the record waits for the user, in cases such as
these:

1. Auto-approve is off.
2. The record was on the trunk before this branch, including one this branch
   amends or redraws, or wfctl can't read or trust the trunk to tell.
3. A person accepted an earlier version of the record.
4. The record has a `## Threat model` section.
5. The record is a testing policy, which the maintainer accepts.
6. The record supersedes another, either through its own `supersedes` key
   or because another record's `Log` says it was superseded by this one.

When it refuses, leave the record `proposed` and tell the user. Run `wfctl arch
accept <slug>` only when they say to accept it, and Claude Code asks them to
approve it first. In Claude Code's auto mode the guard refuses it instead, so
ask the user to switch to the default mode or run it in their own terminal.

## When the branch already said no boundary moved

A record written on a branch that earlier said no boundary moved changes that
answer, so a person should see it before anything is built on it. Check for the
answer first. Run `wfctl feature-paths`, and look for `exceptions/boundary.md`
under the `FEATURE_DIR` it prints. The file counts whether the folder is the
branch's own or an epic's that the branch shares.

If the file is there, read `auto_approve` from `wfctl status --json`:

1. When `auto_approve` is false, write the record as `proposed`, tell the user
   what it decides and what it changes about the earlier answer, and stop. Wait
   for them to accept or reject it before building anything on it.
2. When `auto_approve` is true, finish the record's `Considered` section so the
   person who rules on it later has the alternatives and the trade-offs, and
   carry on.

Either way, the worktree guard won't let the PR open until a person accepts the
record. If the exception is the branch's own, the guard also asks you to delete
it, since the record now answers the boundary question.

## Amending an accepted record

Once a record is `accepted`, you change it in one of two ways, depending on
whether its decision still stands:

1. If the decision still stands, amend the record. An amendment clarifies the
   scope, adds a consequence or a limit, or corrects a fact or the wording.
   Edit the body, then append an `amended` line to the `Log` saying what
   changed and why:

   ```
   - 2026-12-06  amended     — #255: names the fifth install mode, found in review
   ```

   Then the user accepts the record again with `wfctl arch accept`, which
   appends a new `accepted` line. Until they do, the worktree guard won't let
   the PR open, and lists the record as `(amended, not accepted since)`.
   `wfctl arch agent-accept` refuses a record that was on the trunk before the
   branch, so ask the user even under auto-approve.

   The accept runs every check a new record gets. An older record can lack
   something a newer rule asks for, such as a drawing and the `diagram`
   field, and the accept refuses it until the amendment adds them. Run `wfctl
   arch check-accept <slug>` before you ask the user, and fix what it lists
   in the same amendment.
2. If the decision itself changed, write a new record. **A changed decision is
   a new record**, and the old one becomes `superseded` with the new one naming
   it:

   ```
   old record:  status: superseded
                Log: - 2026-08-11  superseded  — by wfctl-runs-the-check

   new record:  wfctl-runs-the-check
                supersedes: agent-runs-the-check
   ```

   You don't make the old record's change yourself. When the user accepts the
   new record with `wfctl arch accept`, wfctl sets the old record's status to
   `superseded` and appends its `Log` line.

wfctl doesn't judge whether an edit is a clarification or a changed decision.
You propose one or the other, and the user decides when they accept it. If an
edit changes what the record decides or who owns what, it's a new record.

An amendment doesn't change the record's `## Threat model` section, including
the codes in its lists. The threat model is the bar the security reviewers
judge against, so a changed threat model is a new record that supersedes the
old one, as `references/threat-model.md` describes.

Git holds the earlier text, so the `amended` line only says what changed and
why, and `git log` on the file shows the rest. That's why a clarification
amends the record instead of adding a superseding record for each one.

The guard compares each accepted record the branch changes with its copy at
the commit where the branch left the trunk, and refuses three more changes:

1. An edit to the text with no `amended` line after it. Append the line and
   ask the user to accept the record again.
2. A changed or deleted `Log` line that the record had on the trunk. Restore
   the trunk's lines and append new ones after them.
3. An edit to the text beside a change of status to `superseded`, `retired`,
   or `rejected`. A record that ends keeps the text it had, so undo the edit.

A change to the `status` field alone and a new `Log` line, including indented
lines wrapped under it, aren't edits to the text.

An accepted record's SVG lives outside its body, in `drawings/`. A layout fix,
such as moving a box or shortening a label, is allowed, and its commit message
says why. `wfctl doctor` then warns that the SVG no longer matches the
fingerprint on the record's `accepted` Log line. The user looks at the new
drawing and runs `wfctl arch accept` on the record, which appends a `redrawn`
Log line and leaves the status alone. Don't run it yourself, since the user's
look is what it records. A change to what the drawing shows changes the
decision, so it's a new record that supersedes this one. `drawing-style.md`
covers both cases.

**An accepted record written before a section existed doesn't carry it, and
isn't backfilled.** Adding a heading changes no decision, and doing it across
every accepted record would ask the user to accept each one again for nothing.
A missing section in an accepted record is a date, not a defect. An amendment
is the exception: the user accepts the record again, so it has to pass the
checks the accept makes today.

A `proposed` body isn't frozen, so a proposed record gains a section the format
has since added like any other edit, and it has to before it can be accepted.
Nothing in the list below is waived by a record having been written first; the
exemption is for records already accepted.

## Common Rationalizations

| Rationalization | Reality |
|---|---|
| "I'll write the record once it's implemented." | The record is what the implementation is written against. Afterwards it is a description, and it will describe whatever got built. |
| "This decision is too small for a record." | Size is not the test. Did it draw a boundary? Then it is expensive to reverse, whatever its size. |

## Verification

- [ ] The filename is a slug naming the decision, with no sequence number.
- [ ] `Owns truth` names the owning side **and** why the other side cannot
      compute it — both halves, the second one in full.
- [ ] The owned thing is written as a question in quotes, not as a component name.
- [ ] `Direct baseline` describes the no-new-structure option concretely enough
      to compare the decision against.
- [ ] `Considered` carries at least one real alternative with the true reason it
      was not chosen. Losing on fit is a reason; a weakness the alternative does
      not have is never one.
- [ ] `Boundary` carries the sketch — including the edges the owning side
      refuses if something crosses the boundary. An SVG image link or a fenced
      block there, and a `diagram:` naming one of `data-flow`, `component`,
      `state` or `sequence`, are what acceptance requires. An SVG drawn to
      `drawing-style.md` is the default, not a third requirement. A record
      declaring a list has a `### <kind>` heading with a drawing for each
      kind, and no heading for a kind it doesn't declare.
- [ ] `Log` has a dated line for the status the record currently carries.
