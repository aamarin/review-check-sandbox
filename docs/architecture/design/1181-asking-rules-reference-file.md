---
status: approved
governs: session-continuity, design-method
---

# The asking rules are a reference file in start-session

## Context

Any session can reach a question, whether or not it uses Spec Kit. The agent
needs the asking rules at that moment, and the skills that ask need a path to
link to. `questions-asked-by-shared-method.md` decides that wfctl ships one set
of rules. This record decides which file holds them.

## Verified

- `start-session/SKILL.md` step 8 already says how to record a question, hold
  for the answer, and reply to a hook in one line.
- `start-session/SKILL.md` sends the agent to `references/doctor-repair.md` only
  when `doctor` prints something other than a ✓, so the skill already keeps
  conditional instructions in a reference file.
- `findings-resolved-by-shared-method.md` has skills read shared rules by file
  path.
- `_DIGEST_MAX_CHARS` in `wfctl/cli.py` limits a skill's per-prompt reminder to
  500 characters.

## Assumed

- An agent opens the file before it asks. A pilot session that asks without
  opening it would disprove this. The risk is real, because two sessions
  recorded in #1104 skipped an instruction in the same step.

## Direct baseline

Write the rules into step 8 of `start-session/SKILL.md`. This adds no file.
However, every session start and every automatic restart would load them,
including sessions that never ask, and another skill could link only to the
whole session workflow.

## Decision

The rules are in `start-session/references/asking-the-user.md`. Step 8 tells the
agent to read that file before it asks the user anything, and keeps its
existing rules on recording a question and holding for the answer. Other skills
link to the file by path.

## Diagram

![The asking rules get their own file, so an agent reads them only when it asks.](../drawings/1181-asking-rules-reference-file.svg)

The decision has one more file and one more arrow than the baseline. In return,
a change to the asking rules edits a file that only a session with a question
reads. In the baseline, the same change edits the steps every session loads.

## Considered

- **`speckit-orchestrate`.** It already displays why a run stopped. We didn't
  choose it because only the Spec Kit pipeline loads it.
- **A per-prompt reminder, using a `digest.md` in `start-session`.** wfctl
  already supports this, and the reminder would survive a compacted
  conversation. We didn't choose it yet because it adds text to every prompt in
  every project, and no pilot has shown that the file alone isn't enough. If
  pilot sessions ask without opening the file, this is the next step.
- **The baseline above.**

## Consequences

Agents that never ask don't load the rules. The failure mode is an agent that
asks without opening the file, and nothing reports it.

## Verification

1. A test checks that step 8 and each linking skill name the file's path, and
   that the file exists.
2. Fresh sessions run the same decision cases with and without the rules, and we
   compare the questions they ask.

## Log

- 2026-12-15  proposed  — #1181: the shared asking rules need a file that any workflow can link to
- 2026-12-16  approved  — Andre, in the #1181 session: "Accept", asked of this
  record
