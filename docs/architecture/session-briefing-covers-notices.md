---
status: accepted
diagram: data-flow
governs: session-continuity, agent-host
---

# The agent briefs the user, and wfctl lists the notices

## Decision

When a session starts, the agent tells the user in a few plain sentences what
the issue is, where the work stands, what it does next and why, and anything
that needs the user. It leaves out facts in their ordinary state, such as a
session the agent holds, a clean tree, or commits that all mention the issue.

`wfctl status --session` decides what needs the user. It prints a `Notices`
section listing each fact that isn't in its ordinary state, and the agent's
briefing includes every one of them:

1. The handoff hasn't changed since the last stop.
2. The handoff's In Flight section has an entry other than "Nothing; between
   tasks", or still holds the template's placeholder. The agent reads every
   entry and says in its own words what they need from the user now, keeping
   each decision and open question they record. It keeps every blocker,
   obligation, and risk that could void work or add cost, even one
   unrelated to the question at hand, and gives the rest when the user asks.
3. Another conversation holds the branch, no conversation holds it, or wfctl
   can't tell which conversation this is.
4. A tracker read for the issue, its parent, or its PR has no answer, such as
   `timeout` or `failed`.
5. Some of the branch's commits don't mention the issue.
6. The working tree has uncommitted changes.
7. The branch's spec folder isn't saved to its spec store, or git can't read
   the store. A spec root with no store, such as the default `<repo>/specs`,
   is the repository's choice and gives no notice.

With nothing to list, the section prints `Notices: none`, and the briefing says
nothing about these facts.

## Boundary

```mermaid
flowchart LR
    subgraph wfctl["wfctl status --session"]
        direction TB
        FACTS["session holder, tracker answers,<br>commits, uncommitted changes,<br>spec store, handoff and its In Flight section"]
        NOTICES["Notices: each fact not in its ordinary state"]
        DETAIL["the rest of the report"]
    end
    subgraph agent["agent, running /start-session"]
        direction TB
        BRIEF["briefing in plain sentences:<br>the issue, where it stands,<br>the next action, every notice"]
    end
    subgraph user["user"]
        READ["reads the briefing,<br>asks for detail"]
    end
    FACTS --> NOTICES
    FACTS --> DETAIL
    NOTICES --> BRIEF
    DETAIL -. "read when the user asks" .-> BRIEF
    BRIEF --> READ
    agent -- "a notice left out because it looks routine" --x NOTICES
```

A solid arrow is what one side hands the next, and the dotted arrow is detail
the agent reads only when the user asks for it. The edge ending in x is the
decision: the agent doesn't decide that a notice is routine.

## Context

Step 7 of `/start-session` lists ten bullets the agent's report has to carry,
and the agent writes them as a status table on every session. Most of those
lines say the same thing every time: the agent holds the session, the commits
mention the issue, and the tree is clean. On 2026-12-11 the maintainer rejected
replacing that table with another fixed one. The goal is a briefing that says
where the work stands and what happens next, without repeating routine details
that wfctl already prints (#434).

The same comment set a limit. A shorter briefing must not drop a warning, an
ownership conflict, a stale handoff, a failed tracker read, or unsaved work.
Today the skill states that limit in prose, as one sub-clause per bullet.

## Direct baseline

Rewrite step 7 as prose: brief the user in plain sentences, and include
anything in the report that isn't routine. No code changes.

This leaves the agent to decide what is routine for each fact, every session.
A judgment that varies by session drops a notice sooner or later, for example
a `PR: timeout` read as "no PR". Nothing outside the transcript would show
that it happened. That's why the decision below has wfctl list the notices.

## Owns truth

wfctl decides which facts need the user. Each one is a comparison wfctl can
make against its own data: the session holder against `self`, a tracker answer
against `ok`, the uncommitted list against empty. The agent shouldn't, because
a shorter briefing is the thing it's trying to produce, which pulls its
judgment toward leaving a notice out.

The agent decides how to say it. wfctl can't, because the briefing depends on
the conversation, such as what the user just asked or already knows, and
wfctl can't see the conversation. The maintainer also rejected a fixed
template, which is what any text wfctl renders would become.

## Considered

- **Rewrite step 7 as prose and let the agent judge what is routine (the
  direct baseline).** We didn't choose this because nothing would show when a
  notice was dropped.
- **Store each session's report and print only what changed since the last
  one.** This is how #434 first described the fix. We didn't choose it because
  a notice that hasn't changed still needs the user, for example uncommitted
  changes left from yesterday. It also adds stored state to a report that
  `session-state-is-re-derived.md` requires to be worked out on every read.
- **Have wfctl write the briefing.** We didn't choose this because it becomes
  the fixed table the maintainer rejected, and it can't account for the
  conversation.

## Consequences

- The session payload gains a `notices` key, a list with one entry per notice,
  each with a kind and a line of text. The CLI contract lists it beside the
  existing keys.
- Step 7 of `start-session/SKILL.md` drops its ten bullets for one short
  paragraph about the briefing. `doctor`'s findings stay with the skill, since
  `doctor` is a separate command and `references/doctor-repair.md` already
  says what to do with each one.
- A new kind of notice is a code change with a test, rather than another
  sub-clause in step 7.

## Log

- 2026-12-14  proposed    — #434 level 2: the agent writes the briefing in plain words, and wfctl decides which facts it has to include
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-18  amended     — #434 second delivery: item 2 no longer asks for In Flight word for word, since the maintainer confirmed on 2026-12-16 that the briefing summarizes the handoff and asks an open question once, and on 2026-12-18 that anything else waits for a request for more
- 2026-12-19  amended     — #434 second delivery: item 7 lists an unsaved spec folder, since the evaluation baseline found three of four briefings lost that saving one waits on nothing when only the handoff said so
- 2026-12-19  amended     — #434 second delivery: item 2 keeps every blocker, obligation, and material risk, since two paid #1207 runs dropped a rate-limit risk and a blocked check that "affects a decision" let them treat as unrelated to the question at hand
- 2026-12-19  accepted    — approved at the permission prompt
