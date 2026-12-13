---
status: accepted
diagram: component
governs: design-method, upstream-projects
---

# One wfctl skill sets how findings are resolved

## Decision

wfctl ships one skill, `resolving-engineering-findings`, that says how an agent
resolves a finding. The skill covers five things:

1. Checking the finding against the code before acting on it.
2. Deciding whether the finding is material.
3. Giving it a disposition, with the check behind a rejection.
4. Fixing it so the tests cover both outcomes of a changed rule and the commit
   names what the fix left open (M1 and M3).
5. Reassessing the approach after a second correction to the same rule (M2).

Every skill that acts on a finding reads it by its file path and doesn't repeat
it. That includes `fanning-out-code-review`, plan review's revise mode,
`speckit-implement`, and the reconciliation in `testing-review`.

wfctl stops shipping `requesting-code-review` and `receiving-code-review`, the
two skills copied from obra/superpowers. The hand-off rules for dispatching a
reviewer move into `fanning-out-code-review`, which already runs every review
the pipeline asks for. Checking feedback before acting on it moves into
`resolving-engineering-findings`. The rubrics a reviewer follows, `code-review`,
`reviewing-security`, and `testing-review`, stay separate skills.

## Boundary

```mermaid
flowchart LR
  subgraph orchestration["Orchestration"]
    FO["fanning-out-code-review"]
    PR["plan-review"]
    IM["speckit-implement"]
  end
  subgraph rubrics["Rubrics"]
    CR["code-review"]
    RS["reviewing-security"]
    TR["testing-review"]
  end
  subgraph method["Correction method"]
    RF["resolving-engineering-findings"]
  end
  subgraph upstream["obra/superpowers"]
    UP["requesting-code-review and receiving-code-review"]
  end
  FO -->|"reads by path"| RF
  PR -->|"reads by path"| RF
  IM -->|"reads by path"| RF
  TR -->|"reads by path"| RF
  FO -->|"sends reviewers to, by path"| CR
  FO -->|"sends reviewers to, by path"| RS
  FO -->|"sends reviewers to, by path"| TR
  UP -.-x|"no longer shipped"| RF
```

A solid arrow is one skill reading another by its file path. The crossed edge
is the refused one, since wfctl's correction method no longer comes from a
copied skill. Orchestration decides who runs and when, a rubric says what a
reviewer looks for, and the correction method says what the agent does with
what the reviewers found.

## Context

Today the steps an agent takes once a finding exists are spread over four
skills. Two of them are copies from obra/superpowers that wfctl leaves unedited,
because the next upstream pull would undo an edit (`vendor-upstream-skills`).

#951 shows what that costs. Step 4 of `fanning-out-code-review` says to check a
finding against the code, but Step 5 asks only for "the reason" behind a
rejection. On the single-reviewer path the rule sits in `requesting-code-review`,
which wfctl can't edit. That same file still tells a reviewer to "follow the
code-review skill" by name, which is the failure #468 fixed on the panel and
#595 reports on this path.

#873 found four practices, M1 to M4, that cut the defects a fix introduces. The
maintainer approved them for the shared skills on 2026-12-13 (#1167). They
apply wherever a finding gets fixed: plan review, implementation, the code,
security, and testing groups, and comments on an open PR. Without a shared
method, each of those places carries its own copy, and the copies drift apart
the way Step 4 and Step 5 did.

## Direct baseline

Leave the two copied skills in place, and add M1 to M4 and the #951 rule to
Steps 4 and 5 of `fanning-out-code-review`, which wfctl owns. This adds no new
skill. However, the single-reviewer path keeps its by-name instruction, and plan
review, implementation, and testing reconciliation either go without the
practices or each get a copy. That's the drift this decision exists to stop.

## Owns truth

`resolving-engineering-findings` decides how a finding is resolved and when it's
resolved well enough. That covers the disposition and its evidence, whether the
finding is material, what a fix has to test, and when to stop patching and
reassess.

The orchestration skills shouldn't decide this. There are several of them, so
each would carry its own answer. Each would also mix two concerns that change
for different reasons: who runs next, and whether a finding holds up.

The rubrics shouldn't decide it either, because a reviewer's job is to find
defects, not dispose of them. A reviewer that reads the disposition rules is
primed to judge its findings the way the coordinator would, and that costs the
independence a panel exists for.

The copied skills can't decide it, since wfctl can't edit them without the next
upstream pull undoing the edit.

## Considered

- **One wfctl review skill holding orchestration, rubric, and correction**, as
  #595 was first filed. We didn't choose this because it puts what a reviewer
  looks for and what the coordinator does with the report in one file. The
  maintainer replaced it with the present split on 2026-12-13.
- **Keep `receiving-code-review` and add a wfctl layer over it**, the way
  `speckit-brainstorm` layers over `brainstorming`. Layering is sound. We didn't
  choose it because little of the copy carries over. M1 to M4, materiality, and
  the evidence rule are all new. What's left is the verify-first pattern and the
  rules on pushing back and replying in a thread, about a page of text. Restating
  it under attribution is cheaper than making every agent read a second file.
- **A `wfctl` command that records each disposition.** We didn't choose this
  because the maintainer ruled out new gates and storage for this batch, and
  #1159 owns durable finding records.

## Consequences

- `vendor-upstream-skills` drops two rows from its table. `NOTICES.md` keeps
  the obra/superpowers entry, since `brainstorming` and
  `finishing-a-development-branch` still come from there, and
  `resolving-engineering-findings` credits the verify-first pattern it took from
  `receiving-code-review`.
- `install-skills --prune` removes the retired skills and their commands from a
  project that has them, as it did for #698. The Claude layer mirrors
  `resolving-engineering-findings` in place of `receiving-code-review`.
- Every instruction a reviewer reads names its rubric by file path, including
  the single-review path, which meets #595's requirement.

## Log

- 2026-12-13  proposed    — #1167, delivering #595 with the shared correction method
- 2026-12-13  accepted    — by the agent under auto-approve, with no person asked
