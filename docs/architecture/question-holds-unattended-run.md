---
status: accepted
diagram: state
governs: session-continuity, evidence-and-derivation
---

# An unanswered question stops an unattended run

## Decision

Under auto-approve, a question the agent asks stops the run until the user
replies. `wfctl status` reports the question as an `attention` hold until a
prompt from the user answers it.

A question is recorded in two ways:

1. When the agent needs a decision, it writes the question to a file and runs
   `wfctl ask --from <file>`. This holds the run whatever the agent's message
   says. The first stop that can show the question to the user prints it once. A
   question in a later message doesn't replace it.
2. The auto-continue Stop hook reads the agent's last message and logs a question
   when it finds a question mark outside code and links. This covers an agent
   that didn't run the command. When this check is wrong, it should stop the run
   rather than send the agent past a decision.

## Boundary

![An agent's question holds the run, and only the user's reply clears it](drawings/question-holds-unattended-run-state.svg)

## Context

Under auto-approve, the auto-continue hook sends the agent to the next command
unless `wfctl status` reports a hold
(`stop-hook-continues-autonomous-run.md`). Currently, a question asked in chat
changes nothing status reads, so the hook tells the agent to keep going.

In two recorded sessions for #434, Sonnet asked whether to push a branch. The
hook answered "Run /fanning-out-code-review now", and the agent started the
review a few seconds later (#1104). In other sessions, the agent held and
repeated its question until the hook gave up after three tries.

The `start-session` skill tells the agent to write an open question into the
handoff. Neither Sonnet session did. This means a fix that relies on the agent
recording its own question fails for the agent that causes the problem.

We checked 117 past stops where the hook sent the agent on. In 54 of them, the
agent's message had a question mark outside code and links, and every one we
read asked the user for something.

## Direct baseline

Add only the command the agent runs before it asks, and have status report it as
a hold. This reads no message text, so it never mistakes a statement for a
question. We didn't choose it on its own because it depends on the agent
following an instruction, and the two Sonnet sessions skipped the one they
already had.

## Owns truth

The user decides when a question is answered, by replying. The agent shouldn't
decide this, since an agent that could clear its own question could go past the
decision it asked for.

wfctl decides whether a question is still open. It reads the event log, where
the Stop hook and `wfctl ask` log each question, and the prompt hook logs each
prompt. The agent's own memory can't stand in for the log, because a restart
clears it while the question is still open.

The agent can record a question with `wfctl ask`, but no command closes one.

The Stop hook keeps no list of holds. It logs what the agent asked, and then
reads the answer from `wfctl status --json` like every other hold.

## Considered

- **Only a command the agent runs.** This is the baseline above.
- **Only the question mark check.** This was the first version of this decision.
  We changed it because the check was then the only thing holding the run for an
  ordinary decision, such as whether to push, and it misses a request worded as
  a statement.
- **Pass the question to `wfctl ask` as an argument.** We didn't choose it
  because the shell runs a command in backticks before wfctl starts. An agent
  asking "Should I run `git push`?" would push.
- **`wfctl report-block`.** It already holds the run, but it records an action
  the host refused. The user's reply doesn't lift that hold, and the agent can
  lift it with `wfctl report-action`.
- **Check only the last paragraph, or only the last character.** Both stop the
  run less often by mistake. We didn't choose them because agents often put the
  question above a list of options. In the #434 sessions, Sonnet asked "How do
  you want to go on?" and then listed three choices.
- **Ask a model whether the message is a question.** This would also catch a
  request with no question mark. We didn't choose it because it adds a model
  call to every stop.
- **Read the question from the transcript.** The Stop hook's input already
  carries the message in `last_assistant_message`, which Claude Code documents.
  The transcript's format is internal and changes between versions.
- **Send the agent on when the check is unsure.** We didn't choose it because
  the two mistakes don't cost the same. An unneeded stop costs the user one
  reply, while a missed question lets the agent go past the user's decision.

## Consequences

1. A reply is an ordinary message or a pipeline command the user types.
   `/start-session`, `/end-session`, and a subagent's report aren't replies.
   The restart worker types the first two, and Claude Code submits the third
   through the same hook as a user's prompt.
2. A question outlives a restart and a compacted conversation, since the event
   log is on disk. #682 covers recovering more than that.
3. If the agent skips `wfctl ask` and its request has no question mark, such as
   "Ready for a review slot.", the hook sends the agent on. The skills tell the
   agent to run the command and to phrase a request as a question.
4. If no prompt hook has logged a prompt on the branch, such as in an agent
   without wfctl's hooks, `wfctl ask` refuses and records nothing. Otherwise,
   the run would stay held with no way to close the question. wfctl can't tell
   which agent logged the prompt. If an agent with the hook worked on the branch
   first, the command accepts a question from one without it, and only a prompt
   in the first agent closes it. This stops the run rather than sending it on.
5. wfctl can't tell who typed a prompt. A message another agent types into the
   pane counts as the user's reply, whether or not it answers the question.
6. An agent that ends every turn with an offer, such as "Want me to continue?",
   stops the run each time. A step that ends without a question still continues,
   so #939 doesn't come back.
7. The hold stops the hook from sending the agent on. It refuses no command, so
   it isn't a security control, and the commands that need a person's yes stay
   behind their own checks.

## Log

- 2026-12-15  proposed    — #1104: the hook sent an agent past a question it had asked the user. The maintainer agreed to the rule the same day, and the record still waits for their accept
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/question-holds-unattended-run-state.svg sha256:d2b6df9b3ebe
- 2026-12-15  amended     — #1104: `wfctl ask` records a question whatever the agent's message says, and the question mark check stays as the backup. The maintainer asked for a hold that doesn't depend on that check
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/question-holds-unattended-run-state.svg sha256:51fe508e9ef1
