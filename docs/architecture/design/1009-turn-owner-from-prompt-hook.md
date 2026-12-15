---
status: proposed
governs: session-continuity
---

# The prompt hook records who started the turn

## Context

The auto-continue Stop hook lets the agent stop after a turn the user started
with an ordinary message, such as a question, so the user can talk to the agent
without the hook pushing it into the next step
(`stop-hook-continues-autonomous-run.md`). A turn started with a pipeline
command, such as `/speckit.plan` or `/start-session`, belongs to the pipeline,
and the hook keeps it moving.

The Stop hook can't see the prompt that started the turn. It has to find out
from somewhere, and Claude Code offers two places: the conversation transcript,
and the `UserPromptSubmit` hook that runs on every prompt the user submits.

## Verified

- Claude Code's sessions page says the transcript's "entry format is internal
  to Claude Code and changes between versions, so scripts that parse these
  files directly can break" (code.claude.com/docs/en/sessions).
- The Stop hook's input carries `stop_hook_active`, `last_assistant_message` and
  `background_tasks`, but not the prompt that started the turn
  (code.claude.com/docs/en/hooks, Stop input).
- `wfctl/session/_restart.py` already reads the transcript, and its comments
  record two format surprises it had to absorb: a child's report written as an
  `attachment` rather than a `user` entry, and a caution paragraph in front of
  the notification tag.
- `_hook_user_prompt` in `wfctl/cli.py` runs on every prompt and reads no stdin
  today.

## Assumed

- `UserPromptSubmit` receives the submitted text in a `prompt` field. If it
  doesn't, the hook can't classify the turn and this record falls back to the
  transcript.
- The restart worker's typed `/start-session` reaches `UserPromptSubmit` like a
  prompt the user typed. If it doesn't, a restarted session's first turn reads
  as the previous prompt's, which is still a pipeline command in that case.
- A background subagent's report fires `UserPromptSubmit`, as
  `1104-prompt-event-marks-replies` found. The hook records it as a user turn
  and lets the agent stop after it, which is the safe direction.

## Direct baseline

The Stop hook reads the transcript at `transcript_path`, finds the last entry
the user typed, skipping tool results, hook continuations and task
notifications, and checks whether it starts with a pipeline command.

## Decision

The `UserPromptSubmit` hook records each prompt's kind in the branch's event log
as a `prompt` event, with the session id and either `pipeline` or `user`. A
prompt is `pipeline` when its first word is a command the pipeline table names,
for a step or a pass, `/start-session`, or `/speckit.orchestrate`, which the
user types to pick a run back up. A plain word such as "continue" is not a
pipeline command. The Stop hook reads the newest
`prompt` event for its session. With none, the turn counts as the user's, so
the hook lets the agent stop.

## Diagram

```
          baseline                          decision

stable    Claude Code transcript            UserPromptSubmit input
          (format internal, changes)        (documented)
                 ▲                                │ prompt
═════════════════╪═══ Claude Code │ wfctl ════════╪═══════════════
                 │ reads, parses                  ▼
volatile  auto-continue hook               user-prompt hook ──writes──► event log
                                                                            ▲
                                           auto-continue hook ───reads──────┘
```

The baseline has the Stop hook depend on one undocumented format. The decision
replaces that with a documented input and one event wfctl writes and reads
itself, so a change to the transcript format touches no arrow in the decision
graph and the one parsing arrow in the baseline.

## Considered

- **Read the transcript.** This is the baseline. We didn't choose it because the
  format is internal to Claude Code, and the restart hook's code shows how many
  shapes one entry can take.
- **Treat every turn as the pipeline's once auto-approve is on.** This needs no
  record at all. We didn't choose it because the user asked to keep the ability
  to talk to the agent mid-run without being pushed into the next step.
- **Count a plain "continue" as a pipeline prompt.** It's the word people type
  to restart a stalled run. We didn't choose it because a text match has to
  guess at messages such as "continue, but first explain X", and
  `/speckit.orchestrate` already picks a run back up.

## Consequences

The prompt hook writes one event per prompt, so the event log grows by one line
for each message the user sends. A plain "continue" counts as the user's turn,
so the agent stops after its reply. To pick a run back up, the user types
`/speckit.orchestrate`. Clarify chose a command over a word because a text match
has to guess at messages such as "don't continue yet". Renaming the skill to
`/wfctl-continue` is left to #597, which has to update this list when it lands.

## Verification

A test feeds the prompt hook a `/speckit.plan` prompt and a plain question, and
checks the event each one writes. A second test runs the Stop hook against a log
whose newest `prompt` event is `user` and checks it lets the stop through.

## Log

- 2026-12-08  proposed  — #1009 level 3: the Stop hook has to know who started the turn
- 2026-12-08  revised   — #1009 clarify: `/speckit.orchestrate` counts as a pipeline command, and a plain "continue" doesn't. Still proposed
- 2026-12-15  revised   — #1104: a subagent's report does fire the prompt hook, so the assumption that it doesn't is corrected. Still proposed
