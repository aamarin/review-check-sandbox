---
status: proposed
governs: session-continuity, evidence-and-derivation
---

# The prompt hook marks which prompts are replies

## Context

A question the agent asked stays open until the user replies
(`question-holds-unattended-run.md`). Status has to tell a reply from the other
prompts in the event log. The `UserPromptSubmit` hook already logs each prompt
as a `prompt` event with a `kind` of `pipeline` or `user`
(`1009-turn-owner-from-prompt-hook.md`), but neither value means "a person
replied".

## Verified

- `_prompt_kind` in `wfctl/cli.py` returns `user` for every prompt whose first
  word isn't a pipeline command.
- On this machine, 328 `prompt` events with `kind: user` match a transcript
  entry that starts with `<task-notification>`, which is a subagent's report.
  Another 111 match `/end-session`, which the restart worker types. This means
  the bet in `1009-turn-owner-from-prompt-hook.md` that a report doesn't fire
  the hook is wrong.
- 113 `prompt` events with `kind: pipeline` match `/start-session`, the other
  command the restart worker types (`START_TEXT` in
  `wfctl/session/_restart.py`).
- The `prompt` event carries no branch, and a shared `WFCTL_STATE_DIR` holds
  every branch's events.

## Assumed

- A subagent's report keeps starting with `<task-notification>` or the
  `[SYSTEM NOTIFICATION` line that `_restart.py` describes. If Claude Code
  changes that text, a report clears an open question.

## Direct baseline

Status treats every `prompt` event after the question as a reply. No event
changes shape.

## Decision

The `prompt` event gains two fields. `reply` is false for `/start-session`,
`/end-session`, and a subagent's report, and true for every other prompt.
`branch` names the branch the prompt was typed on.

The Stop hook and `wfctl ask` log a `question` event with the session, the
branch, and the question's text. `open_question` in `wfctl/evidence/_events.py` returns the
branch's newest `question` event that no later `prompt` event with
`reply: true` follows. `build_report` turns it into the `approval` hold. A
`prompt` event with no `reply` field, written by an older wfctl, isn't a reply.

`kind` keeps its two values, so the rule for who started the turn doesn't
change.

## Diagram

```
          baseline                            decision

stable    status: open_question               status: open_question
                │ reads any prompt                   │ reads prompt.reply
════════════════╪══ session │ evidence ══════════════╪═══════════════════
                ▼                                    ▼
volatile  prompt event {kind}                 prompt event {kind, reply (new),
                ▲ writes                                    branch (new)}
          prompt hook                                ▲ writes
                                              prompt hook
```

Both graphs have the same two arrows. They differ in what the first one reads.
In the baseline, a subagent's report or a restart clears the question. In the
decision, only the prompt hook, which sees the prompt's text, has to know which
prompts aren't replies.

## Considered

- **Any prompt is a reply.** This is the baseline. We didn't choose it because
  a restart or a subagent's report would clear a question nobody answered.
- **A third `kind`, such as `automatic`.** We didn't choose it because
  `/start-session` is a pipeline command and also not a reply, so one field
  can't hold both answers.
- **Log the prompt's text and let status decide.** We didn't choose it because
  the event log would then hold everything the user types.
- **Scope the question to its session.** We didn't choose it because a restart
  starts a new session, and the question has to outlive it.

## Consequences

The event log now holds the text of a question, cut to 200 characters. If a new
automatic prompt appears, the prompt hook needs a new case for it. Until it has
one, that prompt clears the question.

## Verification

One test feeds the prompt hook each kind of prompt and checks `reply`. Another
logs a question, then each kind of prompt, and checks whether status still
reports the hold.

## Log

- 2026-12-15  proposed  — #1104 level 3: status has to tell the user's reply from a prompt a machine submitted
