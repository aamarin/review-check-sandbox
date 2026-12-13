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

## Refine the test plan

Once Phase 1's artifacts are written, run `/test-planning` to refine
`test-plan.md` against them. The contracts and data model are where a test's
level and the existing tests it can reuse first become clear. If there's no
`test-plan.md`, the same command writes one, since a missing plan isn't a plan
with nothing to test.

