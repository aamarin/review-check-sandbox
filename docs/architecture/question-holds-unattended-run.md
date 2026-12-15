---
status: accepted
diagram: state
governs: session-continuity, evidence-and-derivation
---

# An unanswered question stops an unattended run

## Decision

Under auto-approve, a question the agent asks in its last message stops the run
until the user replies. The auto-continue Stop hook reads the agent's last
message and logs the question, and `wfctl status` reports it as an `attention`
hold until a prompt from the user answers it.

A message asks a question when it contains a question mark outside code and
links. When this check is wrong, it stops the run rather than sending the agent
past a decision.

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

Add a command, such as `wfctl waiting`, that the agent runs before it asks, and
have status report it as a hold. This reads no message text, so it never
mistakes a statement for a question. We didn't choose it because it depends on
the agent following an instruction, and the two Sonnet sessions skipped the one
they already had.

## Owns truth

The user decides when a question is answered, by replying. The agent shouldn't
decide this, since an agent that could clear its own question could go past the
decision it asked for.

wfctl decides whether a question is still open. It reads the event log, where
the Stop hook logs each question and the prompt hook logs each prompt. The
agent's own memory can't stand in for the log, because a restart clears it
while the question is still open.

The Stop hook keeps no list of holds. It logs what the agent asked, and then
reads the answer from `wfctl status --json` like every other hold.

## Considered

- **A command the agent runs.** This is the baseline above.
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
3. A request with no question mark, such as "Ready for a review slot.", is
   missed, and the hook sends the agent on. The skills tell the agent to phrase
   a request as a question.
4. wfctl can't tell who typed a prompt. A message another agent types into the
   pane counts as the user's reply, whether or not it answers the question.
5. An agent that ends every turn with an offer, such as "Want me to continue?",
   stops the run each time. A step that ends without a question still continues,
   so #939 doesn't come back.
6. The hold stops the hook from sending the agent on. It refuses no command, so
   it isn't a security control, and the commands that need a person's yes stay
   behind their own checks.

## Log

- 2026-12-15  proposed    — #1104: the hook sent an agent past a question it had asked the user. The maintainer agreed to the rule the same day, and the record still waits for their accept
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/question-holds-unattended-run-state.svg sha256:d2b6df9b3ebe
