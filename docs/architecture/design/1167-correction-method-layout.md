---
status: proposed
governs: design-method, upstream-projects
---

# The correction method keeps a short core and loads reassessment on trigger

## Context

`findings-resolved-by-shared-method.md` decides that one wfctl skill,
`resolving-engineering-findings`, sets how every finding is resolved. This
record decides how that skill is laid out and where each caller points at it.

Two parts of the method run at very different rates. Every finding goes through
checking, materiality, a disposition, and a fix. Reassessment runs only at a
second correction to one rule. That happens to a few rules on a branch, though
both of #1088's second-cycle cases reached it. The maintainer also wants skills to load context only
when it's needed (#1155).

Three of the callers are files wfctl can't edit in place. `speckit-implement`
comes from Spec Kit, and the two copied review skills come from
obra/superpowers (`vendor-upstream-skills`).

## Verified

- `wfctl/agents/skills/fanning-out-code-review/SKILL.md:35-37` lists
  `requesting-code-review`, `code-review`, and `receiving-code-review` as the
  skills it doesn't own, and line 473 sends Step 4's checking to
  `receiving-code-review`.
- `wfctl/agents/skills/fanning-out-code-review/SKILL.md:189` takes the reviewer
  hand-off rules from `requesting-code-review`.
- `wfctl/agents/skills/requesting-code-review/SKILL.md:45` tells a reviewer to
  "follow the code-review skill" by name, not by path.
- `wfctl/agents/skills/NOTICES.md` lists `speckit-implement` under
  github/spec-kit, so wfctl's additions to it go in
  `wfctl/agents/commands/speckit.implement.md`.
- `wfctl/agents/skills/testing-review/SKILL.md:389` has its own
  `### Reconciling post-code findings` section with an `escalated` disposition
  that only testing findings take.
- `wfctl/cli.py:5546` lists `receiving-code-review` in the set the Claude layer
  mirrors into `.claude/skills/`, which makes it model-invocable.
- `git interpret-trailers --parse` reads `Corrects` and `Left-open` from a
  commit message's last paragraph when `Co-Authored-By` follows them. A key
  with a space, such as `Left open`, isn't a trailer.

## Assumed

- An agent reads `references/reassessment.md` when the core names the trigger
  and the file together. If it doesn't, a third correction lands with no
  reassessment. The replay of #1128 and #1146 shows whether it does.
- The core stays short enough that a coordinator reads it whole during Step 4
  of a panel. If it grows past about 150 lines, the cost moves back to every
  finding.

## Direct baseline

Add M1 to M4, materiality, the evidence rule, and the reassessment method to
Steps 4 and 5 of `fanning-out-code-review`. The copied skills stay, and the
other callers point at those two steps. This adds no new skill. However, the
other callers then read a panel's orchestration to find a method that has
nothing to do with panels, and the reassessment text loads on every review.

## Decision

The skill has a short core and two references:

1. `resolving-engineering-findings/SKILL.md` holds the steps every finding goes
   through: check it against the code, decide whether it's material, give it a
   disposition, fix it with M1 and the trailers, and verify every listed
   obligation (M4). It also holds the authority limits, the rules for pushing
   back, and replies on a PR thread. Before each fix, the core counts the
   rule's earlier corrections, as its step 4 defines the count, and at two it
   sends the agent to the reassessment file.
2. `references/reassessment.md` holds the reassessment: recover the intended
   outcome and binding decisions, reproduce the failure, review the earlier
   corrections and the assumptions they made, test competing explanations, and
   choose to continue, redesign, or take it to the maintainer.
3. `references/sources.md` holds the research the method was compared with and
   why each technique was taken or left. The skill is wfctl's own, so this is a
   citation, not a derivation.

The callers point at the core by path. `fanning-out-code-review` Steps 4 and 5
point at it and take the reviewer hand-off rules into Step 2. `testing-review`
keeps its own reconciliation and points at the core for everything else. Plan
review's revise mode gets a one-line pointer. `speckit-implement` gets its
pointer through `commands/speckit.implement.md`, the wrapper wfctl owns.

Two kinds of handoff line carry a finding's state between sessions, and both
sit under `## In Flight` in the state dir's `session-summary.md`:

1. A line starting `private, until fixed:` points at an unfixed security
   case, with no details, and names the branch. The agent gives the details
   to the maintainer in the conversation and writes them nowhere else, until
   a policy the maintainer sets decides where they may be kept (#1175). In a
   repository that opted in to filing
   security findings, the case is filed instead, and the line names only its
   issue. When it closes, `end-session` writes the closing line under `What
   We Accomplished` starting with `private:`.
2. A line starting `rejected: plan review <feature> <ID> "<title>" at plan.md
   <identity>:` records a BLOCKER the revise mode rejected with its check. The
   feature folder and the title keep the line on its own finding, since every
   branch shares one handoff when `WFCTL_STATE_DIR` is set, and IDs are unique
   only within one feature. `commands/plan-review.md`
   reads it to choose the mode that stops for the maintainer instead of
   revising the same plan again. It counts only while `<identity>` matches
   `cat plan.md | git hash-object --stdin`, and `end-session` step 4 drops it
   once the identity changes. If the maintainer says the BLOCKER stands,
   whichever session hears it writes `stands: plan review <feature> <ID>
   "<title>":` in its
   place, and a revise run edits for it without rejecting it again. That line
   names no identity, since the edit it asks for changes the plan. It's
   dropped once a review marks the BLOCKER fixed or the maintainer signs off
   the plan.

We chose the handoff because it already holds judgment that can't be
re-derived from the artifacts (`session-state-is-re-derived`). The plan
review report is the reviewer's, and a revise run doesn't edit it, so the
rejection can't go there.

## Diagram

```
                  baseline                                   decision

stable   ┌─────────────────────────────┐        ┌───────────────────────┐   ┌──────────────────────┐
         │ requesting-code-review      │        │ resolving-engineering-│──►│ reassessment.md (new)│
         │ receiving-code-review       │        │ findings/SKILL.md     │   │ read at 2 Corrects   │
         │ (copied, read-only)         │        │ (new)                 │   └──────────────────────┘
         └─────────────────────────────┘        └───────────────────────┘
                ▲ reads    ▲ reads                ▲ reads ▲ reads ▲ reads ▲ reads
══ callers read the method by path (vendor-upstream-skills, findings-resolved-by-shared-method) ══
                │          │                      │       │       │       │
volatile ┌─────────────────────────────┐   ┌──────────┐┌───────┐┌───────┐┌──────────────────┐
         │ fanning-out-code-review     │   │fanning-  ││testing││plan-  ││speckit.implement │
         │ Steps 4-5 + M1-M4 + M2      │   │out-code- ││-review││review ││wrapper           │
         └─────────────────────────────┘   │review    │└───────┘└───────┘└──────────────────┘
           ▲ reads Steps 4-5               └──────────┘
         ┌─────────┐┌───────┐┌──────────┐
         │testing- ││plan-  ││implement │
         │review   ││review ││wrapper   │
         └─────────┘└───────┘└──────────┘
```

The two graphs differ by one skill moved below the line and two copied skills
removed. The change the decision is built to absorb is a change to the method,
such as a new disposition or a different trigger for reassessment. In the
baseline that change lands in `fanning-out-code-review`, and the three other
callers read a file whose orchestration they don't use, so 4 arrows carry it.
In the decision it lands in one core file, and none of the 4 callers change. A
change to how a panel runs lands only in `fanning-out-code-review` in the
decision, and in the baseline it shares a file with the method.

## Considered

- **Everything in `fanning-out-code-review` (the direct baseline).** We didn't
  choose this because plan review, implementation, and testing don't run a
  panel, and they'd read one to reach the method.
- **Two skills, one for resolving and one for reassessing.** Equally clean. We
  didn't choose it because reassessment always starts from a finding being
  resolved, so a second skill adds a name to look up and nothing a reference
  file doesn't give.
- **One file with no references.** We didn't choose this because the
  reassessment text would load on every finding, and it applies to a few.

## Consequences

- A coordinator reads one core file per review, and the reassessment loads only
  on a repeat.
- The method has one owner, so a change to it lands in one file.
- The failure this introduces is an agent that skips the reference. The core
  names the trigger, the count command, and the file in one step to reduce it.
- `wfctl status` doesn't read the handoff, so it still names `/plan-review`
  while a rejected BLOCKER waits on the maintainer. Under auto-approve, the
  auto-continue hook sends the agent back up to three times. Each run stops
  without editing the plan, and then the hook lets the stop through.

## Verification

- A test pins that every caller names `.agents/skills/resolving-engineering-findings/SKILL.md`
  by path, and that `fanning-out-code-review` names each rubric by path.
- A test pins that the core names `references/reassessment.md` beside the
  `Corrects` count.
- Replay the #1128 guard case and the #1146 Markdown reader case through the
  method, and #945's rejected finding through the disposition step.

## Log

- 2026-12-13  proposed  — #1167: level 3 of the shared correction method's layout
- 2026-12-13  amended  — the handoff lines that carry a private case and a rejected plan BLOCKER (security review of #1174)
- 2026-12-13  amended  — the stands: line, and where private: is written (code review of #1174, run 005)
- 2026-12-14  amended  — the stands: line outlives the edit it asks for, and any session writes it (code review of #1174, run 006)
- 2026-12-14  amended  — the private line is a pointer, and its details stay in a folder the state store never stages (review of PR #1174)
- 2026-12-14  amended  — both plan review lines name the feature and the finding's title, so a ruling stays on its own finding (review of PR #1174)
- 2026-12-14  amended  — the private line's details go to the maintainer in the conversation, since the private folder was dropped for a policy the maintainer sets (#1175)
