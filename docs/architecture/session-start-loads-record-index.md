---
status: accepted
diagram: data-flow
governs: architecture-records, session-continuity
---

# Session start prints an index of the records

## Decision

When a session starts, the agent runs `wfctl arch context --index`. It prints
the same records `wfctl arch context` selects for the branch, in two forms:

1. A record that binds every change prints its decision in full, as it does
   today.
2. Every other record prints one entry: its slug, the contexts in its `governs`
   field, and its title.

Each pipeline step that applies records reads their full decisions when it
starts, by running `wfctl arch context`, whose output doesn't change.

A record binds every change when it has no `governs` field, or when its
`governs` field names something that isn't on the domain page. These are the
records `branch-contexts-select-records.md` keeps on every branch. Neither form
leaves out a record the other prints, so a record that prints today prints in
both.

## Boundary

```mermaid
flowchart TB
  subgraph wfctl
    select["selects the records that apply"]
    every["prints the decision of each record that binds every change"]
    line["prints one index entry for each other record"]
    full["prints the decision of every record that applies"]
  end
  subgraph agent
    start["session start runs arch context --index"]
    step["each step that applies records runs arch context"]
  end
  record[("record: governs field")]
  page[("domain page: name list")]

  record -.-> select
  page -.-> select
  start --> select
  select --> every
  select --> line
  every --> start
  line --> start
  step --> select
  select --> full
  full --> step
  agent -- "leave this record out of the index" --x wfctl
```

A solid arrow is a direct action, and a dotted arrow is a file wfctl reads. The
arrow ending in x is a request wfctl doesn't accept from the agent. The index
lists every record the full form prints, and no option drops one.

## Context

The session start costs the most context of any wfctl command, and it repeats
in every session on a branch. `/start-session` runs `wfctl arch context` each
time a session starts, including each automatic restart when the context window
fills. On `main` on 2026-12-13 it printed 72 records in about 28,500 characters,
roughly 7,100 tokens. Across 159 Claude Code sessions it produced about 30% of
the wfctl output agents read, and a worktree ran it 8 - 17 times (#1078).

The `Contexts` line in `design.md` helps less than expected. 156 of 227 runs had
no `design.md` and printed every record. A branch listing two contexts still
prints 43 records, about 3,900 tokens.

Most of that output is read before the agent knows what its work changes. The
steps where a decision shapes the work already read the records again when they
start. `design-levels`, `design-passes`, `architecture-design`,
`test-planning`, `code-review`, `clean-code`, `pattern-selection`,
`python-package-layout`, `testing-strategy`, and `testing-review` each tell the
agent to run `wfctl arch context`.

## Direct baseline

The session start keeps running `wfctl arch context`, and only the `Contexts`
line in `design.md` narrows the set. The output stays at about 7,100 tokens for
a branch with no `design.md`, and 2,800 - 3,900 for a branch that lists its
contexts, at every session start. Which records apply doesn't change.

## Owns truth

wfctl decides which of the records that apply print in full when a session
starts. It reads the `governs` field and the domain page, the same two inputs it
uses to decide which records apply. The agent shouldn't decide this, because it
hasn't read what its work changes yet, and choosing which rules to read in full
would mean choosing which rules bind its own work.

Each step's skill decides when the full decisions are read, because the step
knows its work is starting and wfctl doesn't. A step that applies records runs
the full form before that work, so the agent has each decision in front of it
before the work the decision governs.

## Considered

- Make the index the default, and print the full decisions with `--full`. We
  didn't choose this because about 20 skill and command files rely on the
  default for the full decisions, and each would need `--full` added. If one
  were missed, its step would read titles instead of decisions, and nothing
  would show it. The repeated cost is at session start, so the option goes
  there.
- Print one entry for every record, including the ones that bind every change.
  This saves the most, about 1,700 tokens for a branch with no `design.md`
  instead of 3,400. We didn't choose it because those records apply to every
  edit, such as committing a release note, writing the failing test first, and
  leaving derived skills unedited. Work outside a pipeline step, such as a
  quick fix after a restart, reads no other copy of them, so its only copy
  would be a title.
- Add `wfctl arch context <slug>` to print one record's decision. We didn't
  choose it because nothing reads a single decision today. A step that needs
  decisions reads all of them, and an agent that wants one record's reasoning
  reads its file in the folder the footer names.

## Consequences

- The session start prints about 3,400 tokens for a branch with no `design.md`,
  instead of 7,100, and 2,200 - 2,600 for a branch that lists its contexts,
  instead of 2,800 - 3,900. Most of what remains is the 25 accepted records with
  no `governs` field. Giving one of them a `governs` field is an amendment the
  user accepts, which is the next saving and outside this change.
- A new step that applies records has to run `wfctl arch context` itself, since
  the session start no longer leaves every decision in the agent's context.
  The `reading-design-records` skill tells plan, tasks, implement, and analyze
  to run it before their own work, since a session that starts at any of them
  loaded only the index. Each of those steps already follows that skill, so a
  new step that follows it gets the reload too. Plan review's method decides
  which records its reviewer reads, and the reviewer runs in a fresh context.
  A change that skips the spec pipeline reads the decisions in step 2 of the
  design passes. A session restarted after that step has only the
  lead line, which names the command to run.
- The `start-session` skill says what the two forms mean. A full entry binds
  every change. A one-line entry binds the work in its contexts, and the agent
  reads its decision before that work.

## Log

- 2026-12-13  proposed    — #1078 level 2, from the measured cost of the session start
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — #1078 code review: `implement` reads the full decisions before its first task
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — #1078 code review round 2: `plan` reads the full decisions too, and the no-spec route is named
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — #1078 code review round 3: the reload lives in reading-design-records, which tasks also follows
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-13  amended     — #1078 code review round 4: plan review keeps its own reading rule
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
