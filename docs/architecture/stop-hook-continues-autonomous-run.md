---
status: accepted
diagram: sequence
governs: session-continuity, evidence-and-derivation
---

# A Stop hook keeps an autonomous run moving

## Decision

With auto-approve on, wfctl checks every stop the agent makes against the list
of reasons an autonomous run may stop (`autonomous-run-stop-condition.md`). A
new managed Stop hook, `wfctl hook auto-continue`, runs when the agent tries to
end its turn. If no reason on the list holds, the hook sends the agent back with
the next command to run.

The hook lets the stop through when any of these holds:

1. Auto-approve is off.
2. The story is complete, so `next_command` in `wfctl status --json` is null.
3. The `attention` field in `wfctl status --json` names a reason a person is
   needed.
4. The user started the turn with a message that isn't a pipeline command, such
   as a question.
5. The context has reached the session restart threshold, so the restart hook
   takes over.
6. Subagents the agent launched are still running, and their results will start
   the next turn.
7. The hook has already sent the agent back 3 times in a row and the pipeline
   hasn't moved.
8. Another conversation holds the branch, so the orchestrate skill refuses to
   run there.

The hook decides nothing about the pipeline. It reads whether a person is needed
from `wfctl status --json`, and status gains a fourth `attention` kind,
`approval`, for a step held until a person approves something, such as a review
sign-off or a record accept.

Before it reads status, the hook logs any question in the agent's last message.
Status then reports the question as an `approval` hold until the user replies
(`question-holds-unattended-run.md`).

## Boundary

```mermaid
sequenceDiagram
    participant A as agent
    participant H as auto-continue hook
    participant S as wfctl status
    participant L as event log
    A->>H: tries to stop
    H->>L: log the question, if the last message asks one
    H->>S: wfctl status --json
    S-->>H: next_command, attention
    H->>L: read the count of sends with no progress
    alt no reason on the list holds
        H->>L: record a send
        H-->>A: block the stop, run next_command
    else a person is needed, the cap is reached, or another conversation holds the branch
        H-->>A: let the stop through, and name the reason
    else the story is complete, the user started the turn, subagents are running, or the context is full
        H-->>A: let the stop through quietly
    end
    break status can't be read, or the hook fails
        H-->>A: let the stop through
    end
```

The `break` row is the failing step. If the hook can't read status, it lets the
agent stop, since a hook that blocks on its own error turns every reply into a
loop.

## Context

An agent running with auto-approve on often stops between pipeline steps when
nothing needs a person. A step such as clarify finishes and prints
`EXECUTE_COMMAND: speckit.plan`, but nothing in wfctl runs that line. The agent
has to act on it, and when it doesn't, its turn ends and the run sits idle until
the user types "did you pause?" (#1009).

A held step stops the run too. When a step is held with a reason, `wfctl status`
marks its `next_command` as not automatic, and the orchestrate skill stops on
it. That includes holds the agent can clear by itself, such as brainstorm
waiting on a record the agent should write.

The `autonomous-run-stop-condition.md` record already says wfctl owns the list
of reasons a run stops for, and that nothing else stops an autonomous run.
Currently, nothing enforces that list at the moment the agent stops. The agent
follows it only when it remembers to.

## Direct baseline

Change only the orchestrate skill, so a finished step starts the next command in
the same turn instead of printing it. This adds no structure. We didn't choose
it because it depends on the agent following an instruction, and that is what
failed. In #1009's example, the agent began the plan after a restart, stopped
partway again, and answered "Yes, by mistake" when asked whether it had paused.

The skill change still ships with this decision, so the hook fires less often.

## Owns truth

wfctl decides whether an autonomous run may stop now. The agent shouldn't decide
this, since it's the one stopping, and a stop it calls on itself is a
self-report (`wfctl-runs-the-verification.md`).

The hook reads that decision from `wfctl status --json` rather than working it
out. If the hook kept its own list, the two lists would drift apart, which is
what `pipeline-state-is-one-payload.md` rules out.

The step that holds the pipeline says whether its hold needs a person. Only that
step knows, for example, that the review is past its round cap and the agent's
own sign-off was refused. The hook can't tell that apart from a hold the agent
can clear without parsing a sentence written for a person.

wfctl keeps the count of sends in its event log, per session. A run long
enough to loop is one whose conversation gets compacted partway, which keeps
the session but drops what the agent remembered, so a count held by the agent
would reset at that moment (`wfctl-counts-the-passes.md`). A cleared
conversation starts a new session, so its count starts at 0.

The user decides when a turn is theirs by what they type. A pipeline command,
such as `/speckit.plan` or `/start-session`, hands the turn to the pipeline. Any
other message keeps it with the user, so they can ask the agent something
without the hook dragging it back into the next step.

## Considered

- **Change the skill only.** This is the baseline above. We didn't choose it on
  its own because it relies on the agent following the instruction.
- **The hook reads each step's reason itself** and decides which ones need a
  person. This is smaller, since status gains no field. We didn't choose it
  because the hook would become a second judge of what needs a person, with a
  list that drifts from the one wfctl keeps.
- **Leave the person-waits to the cap.** The hook blocks, the agent fails a few
  times, and the cap lets it stop. This needs no new `attention` kind. We didn't
  choose it because every sign-off would cost 3 wasted turns, and the message at
  the end would say "no progress" when the real reason is a sign-off.
- **Rely on the existing stall check** instead of a count of sends. The stall
  check counts runs of `wfctl resume`, and an agent that stops early may never
  run it, so a loop would go unnoticed.
- **Send the agent back once per turn.** This can't loop, but an agent that
  drifts twice in one turn still stops.
- **Keep pushing after a user's message.** This is simpler, since the hook
  wouldn't read the transcript. We didn't choose it because the user would lose
  the ability to pause a run by talking to it.

## Consequences

`attention` gains the `approval` kind, ranked after `blocked` and before
`manual`, so the status output's version goes up
(`wfctl-owns-whether-a-worktree-wants-a-human.md`). Four holds report it under
auto-approve:

1. A review group past its round cap whose sign-off the agent can't give.
2. A proposed record on the branch that `wfctl arch agent-accept` would refuse,
   such as one with a `## Threat model`. The run stops when the record is
   written, rather than carrying it to the PR body at pre-open.
3. A clarify question the repository can't answer, left `Outstanding` in the
   clarify scan.
4. A question the agent asked the user that has no reply yet.

A question the agent answers from the repository, and a record it accepts
itself, stop nothing. The supervisory screen shows the new kind like the other
three.

A first review group that can't run, usually because of its own rate limit,
isn't one of the four. #1049 decides it separately.

The hook runs only in the `claude` layer. Bob Shell gets wfctl's other managed
hooks in `.bob/settings.json`, but nobody has checked how Bob Shell reads a Stop
hook's output, and a hook it read differently could loop. It sits on Stop beside
`wfctl hook session-restart`, as its own entry
(`a-managed-hook-is-owned-by-its-subcommand.md`). The `codex` and base layers
get the skill change alone.

The hook isn't a security control. It never lets through an action a gate
refuses, and the three commands that wait on a person's yes stay behind the
worktree guard and Claude Code's `ask` rules (`prompt-approves-person-commands.md`).

## Log

- 2026-12-08  proposed    — #1009 level 2: auto-approve runs stop between steps with nothing on the stop list holding
- 2026-12-08  revised     — #1009 clarify: a record the agent can't accept and a clarify question the repository can't answer stop the run too, and a first review group that can't run moves to #1049. Still proposed
- 2026-12-08  revised     — #1009 plan review: the event log keeps the count through a compacted conversation, and a cleared one starts a new session at 0. Still proposed
- 2026-12-08  accepted    — approved at the permission prompt
- 2026-12-09  amended     — PR review: another conversation holding the branch lets the stop through, the diagram separates quiet stops from named ones, and the Claude-only reason names Bob Shell's unchecked Stop output
- 2026-12-09  accepted    — approved at the permission prompt
- 2026-12-15  amended     — #1104: the hook logs a question in the agent's last message, and status reports it as a fourth `approval` hold (`question-holds-unattended-run.md`)
- 2026-12-15  accepted    — approved at the permission prompt
