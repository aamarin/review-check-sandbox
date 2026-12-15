---
status: accepted
diagram: data-flow
governs: session-continuity, agent-host
---

# The session report says how the session starts

## Decision

`wfctl status --session` prints a `Start` line naming one of five routes,
worked out from the branch, the last stop, the handoff, and the tracker. The
line prints above the handoff, since the handoff stays the last section of the
report, and the agent follows the `Start` line above the `Handoff` heading,
never one inside the handoff:

1. **From the handoff.** The agent quotes the first action from the handoff and
   starts on it. If it can't quote one, it takes the pipeline's next command.
2. **From the pipeline.** The agent starts on the next command the pipeline
   names, because the branch has no handoff or its handoff names no first
   action.
3. **Check the handoff.** The handoff hasn't changed since the last stop, so it
   may describe work the session before already did. The line lists the
   commits made since that session started, the outward actions wfctl logged
   since then, such as a push or an issue comment, and whether the branch is
   pushed. The agent checks the quoted first action against them before
   starting on it.
4. **Ask, with a default.** On a trunk branch, the agent asks what we're
   working on and offers the handoff's first action as the default.
5. **Ask.** The agent asks what we're working on, because nothing on the
   branch says, or because the tracker didn't answer for the issue the branch
   names.

The agent still quotes the first action and still decides whether the
evidence in route 3 shows it done. If it does, the agent takes the pipeline's
next command. If it shows the action not done, and a new session could start
the action without asking anyone, the agent starts on it. A stale handoff
grants no approval, so an action that needs a person's approval, such as a
push or opening a PR, waits for the person even when it isn't done. If the
agent can't tell, it asks, with the quoted action as the default.

Each list in route 3 shows at most 20 entries and its total. A list cut short
can show an action done, but it can't show an action not done, since the
entries left out may hold it. The printed route carries only these facts, and
step 8 of the skill holds the rule above, so the agent reads one version of
it.

## Boundary

```mermaid
flowchart LR
    subgraph disk["state dir and git"]
        EVENTS["events.jsonl: stops and their handoff digest"]
        SUMMARY["session-summary.md"]
        COMMITS["commits on the branch"]
    end
    subgraph wfctl["wfctl status --session"]
        direction TB
        FACTS["branch kind, last stop,<br>handoff present, handoff unchanged since the stop,<br>tracker answer"]
        WINDOW["commits, logged actions, and push state<br>since the session that left the handoff unchanged started"]
        ROUTE["Start line: one of five routes"]
    end
    subgraph agent["agent, running /start-session"]
        direction TB
        QUOTE["quotes the first action"]
        COVER["checks the quoted action<br>against the listed evidence"]
        ACT["starts work, or asks"]
    end
    EVENTS -.-> FACTS
    SUMMARY -.-> FACTS
    COMMITS -.-> WINDOW
    EVENTS -.-> WINDOW
    FACTS --> ROUTE
    WINDOW --> ROUTE
    ROUTE --> QUOTE
    QUOTE --> COVER
    COVER --> ACT
    SUMMARY -. "no handoff: route 2 or 5" .-> FACTS
    agent -- "a route other than the one printed" --x ROUTE
```

A dotted arrow is a file or a git history that wfctl reads, and a solid arrow
is what the report hands to the agent. The edge ending in x is the decision:
the agent doesn't pick a route of its own. It follows the printed route and
makes the calls the route leaves to it. It quotes the first action, and in
route 3 it judges whether the evidence shows the action done. On route 2 it
also keeps the call `session-start-reads-branch-progress.md` gives it, asking
when the commit count, the pipeline position, and the issue disagree.

## Context

The `/start-session` skill decides how a session starts in step 8, with a
four-row table and six rules, about 30 lines. Every session reads them,
including each automatic restart. Every input to the table is a fact
wfctl already prints: the branch kind on the issue line, the kind of the last
stop, and whether a handoff exists.

The table has no row for a stale handoff. #354 added a warning to `wfctl
start` when the last stop left the handoff exactly as it found it. Step 8 then
quotes the first action anyway, and the skill tells the agent not to judge the
handoff's age. This means a session that gets the warning can redo work the
session before already committed, which is the failure #354 set out to make
visible (#1172).

The stale case happens most often unattended. An automatic restart sends
`/end-session restart` and then clears the pane. If the agent ran `wfctl end`
in that turn but didn't rewrite the handoff, the next session reads the old
one with nobody at the prompt.

## Direct baseline

Keep step 8 in the skill and add a fifth row: when `wfctl start` printed the
stale handoff warning, the agent reads `git log` since the warning's timestamp
and checks the first action against it. No code changes.

This has two problems. The warning's timestamp is the last stop, and the work
that may have made the handoff stale happened before that stop, in the session
the stop ended, so `git log` since the stop usually lists nothing. Finding when
that session started means reading `events.jsonl`, which the agent shouldn't
parse. It also grows the table every session reads, instead of shrinking it.
That's why the decision below has wfctl work out the route and the commits.

## Owns truth

wfctl works out which route this session takes and which commits the stale
check reads. It reads the issue line, the last stop, the handoff's digest, and
the event log, which are all facts on disk. The agent shouldn't, because those
are the same facts for every session, and each session would otherwise spend
context re-deriving them from prose. A route the agent picks also leaves no
trace outside the transcript, while a printed route is one a test can check.

The agent quotes the first action. wfctl can't, because a handoff written by
`worktree-handoff` has its own shape with no `Next Session TODO`, and in a
handoff `end` wrote, the first TODO item can be a status note rather than an
action. For example, one handoff in this repository opened its TODO with "PR
#1106 is ready", and another opened with "Nothing is owed unless review comes
back".

The agent also decides whether the listed commits already cover the quoted
action. wfctl can't, since that means reading the handoff's prose against
commit messages, and classifying English is the guess
`the-author-declares-the-diagram-kind.md` rejects.

## Considered

- **Add a stale row to step 8 and leave routing in the skill (the direct
  baseline).** We didn't choose this because the agent would read the wrong
  commits, and every session would read a longer table.
- **When the handoff is stale, always ask, with the quoted action as the
  default.** This is the simpler of the two options #1172 offers, and it never
  acts on an old handoff. We didn't choose it because the stale case is mostly
  unattended, and a question there stops the run until someone comes back.
  Under auto-approve the auto-continue hook can also send the agent on with
  the next command, which skips the check entirely. The check route keeps an
  unattended run moving and still asks when the agent can't tell.
- **Let wfctl decide whether the commits cover the action.** For example,
  wfctl could match words from the TODO item against commit subjects. We didn't
  choose this because a match on words is wrong often enough to start the wrong
  work with nobody watching, and nothing could show it happened.
- **Print the route only in `wfctl start`'s output, next to the stale
  warning.** We didn't choose this because `start` doesn't read the tracker, so
  it can't print route 5, and the agent would have to combine two outputs to
  find its route.

## Consequences

- The session payload gains a `start` key, holding the route, its reason, and
  route 3's commits, logged actions, push state, and whether each list is
  complete. The CLI contract lists it beside the existing keys.
- Step 8 of `start-session/SKILL.md` becomes "follow the `Start` line", plus
  the three calls it leaves to the agent. The rationale for the table moves
  into the code that derives the route.
- After a context compaction, step 8 tells the agent to run `wfctl status
  --session` again before acting, and the handoff holds the open questions
  and decisions. wfctl installs no hook that prints the route again, so the
  check depends on the compaction summary keeping step 8. The hooks that
  would remove that dependency are deferred to #682.
- The stale warning in `wfctl start` stays as #354 wrote it. The session report
  reads the same stop event through `last_stop_event`, so the warning and the
  route can't disagree about which stop was last.
- The commits for route 3 can include more than the session's own work, for
  example after a rebase changes commit dates. A longer list makes the agent
  more likely to find the action covered and take the pipeline's next command,
  which is the cautious direction.

## Log

- 2026-12-14  proposed    — #434 and #1172 level 2: the session report works out the start route, and a stale handoff is checked against the commits since the session that left it
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — the `Start` line prints above the handoff rather than at the end of the report, so the handoff stays last (#434 analyze D3, approved by the maintainer)
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — route 3 reads logged actions and the push state beside the commits, a stale handoff grants no approval, each list caps at 20 with its total, and a compaction hook prints the route again (#434 plan review PR-029, PR-034, PR-038, PR-039, authorized by the maintainer)
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-14  amended     — no compaction hook: after a compaction the agent runs the report again as step 8 says, and the hooks move to #682 (maintainer decision, relayed 2026-12-14)
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
