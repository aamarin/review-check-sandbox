---
description: Execute the implementation planning workflow using the plan template to generate design artifacts.
handoffs:
  - label: Create Tasks
    agent: speckit.tasks
    prompt: Break the plan into tasks
    send: true
  - label: Create Checklist
    agent: speckit.checklist
    prompt: Create a checklist for the following domain...
allowed-tools: Read Glob Write Bash(.specify/scripts/bash/setup-plan.sh*) Bash(wfctl feature-paths*) Bash(cat *) Bash(git hash-object*) Bash(wfctl issue view*) Bash(wfctl issue content*) Bash(wfctl arch context*)
---

## User Input

```text
$ARGUMENTS
```

You **MUST** consider the user input before proceeding (if not empty).

Read `.agents/skills/speckit-plan/SKILL.md` (or `../skills/speckit-plan/SKILL.md` relative to this file, if `.agents/skills` isn't present) for the complete planning workflow.

## Read this feature's design records

Follow `.agents/skills/reading-design-records/SKILL.md` (or
`../skills/reading-design-records/SKILL.md` relative to this file, if
`.agents/skills` isn't present). It owns how the list is resolved, the four
states, and how they are reported. What it does not own is when this step reads
them, which is below.

**Before the workflow's Outline step 3**, and not after. A plan generated first
and checked against the records afterwards is a plan written blind; the records
hold the structural decisions this feature's design pass argued out, and they are
what Phase 1's `data-model.md` and `contracts/` are supposed to be written
against. The skill's Outline step 2 loads `FEATURE_SPEC` and the constitution;
this is a third input.

## Read the decisions in force

**Before the workflow's Outline step 3**, run `wfctl arch context` and read the
decision of each record that governs a context this branch changes. When it
prints every record because the branch lists no contexts, read every decision.

The design records above are this feature's own. The accepted records bind it
too, and the session start runs `wfctl arch context --index`, which prints only
the slug and title of a record that governs some contexts. A session that
starts at this step has no other copy of the decisions the plan is written
against (`session-start-loads-record-index`).

## Refine the test plan

Once Phase 1's artifacts are written, run `/test-planning` to refine
`test-plan.md` against them. The contracts and data model are where a test's
level and the existing tests it can reuse first become clear. If there's no
`test-plan.md`, the same command writes one, since a missing plan isn't a plan
with nothing to test.

