---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, design-method
---

# wfctl writes reviewers a brief of earlier rounds

## Decision

When a review group starts a run after its first, wfctl writes a brief of the group's earlier rounds on the branch into the run's reports folder, beside the reports. That folder is in the private folder, outside the state dir (`review-reports-stay-local.md`), and `run.json` stays in the state dir. Every reviewer in the run reads the same brief. wfctl builds it from the durable records only:

1. The earlier run records: each run's commits, its reviewers, and whether it completed.
2. The finding records that #1159 adds: each finding raised in an earlier run, its disposition and reason, and the commits that correct it.
3. Git: which of the current run's commits correct an earlier finding, and which earlier commits are no longer on the branch.

The brief never carries a report from the current run, a raw report from an earlier run, or anything the coordinating agent writes for the occasion. If a finding record is missing for an earlier run, the brief says that run's findings are unrecorded, not that it had none.

The brief adds context and removes nothing. The commits a run covers, the reviewers it expects, and when it completes stay as `review-covers-unreviewed-commits.md` sets them.

## Boundary

```mermaid
flowchart LR
  subgraph agent["coordinating agent"]
    reconcile["reconcile earlier findings"]
    dispatch["dispatch reviewers: id and reports folder"]
  end
  subgraph wfctl
    findings[("finding records (#1159)")]
    runs[("earlier run records")]
    git[("git: this run's commits")]
    start["review start"]
    brief[("brief of earlier rounds")]
    runjson[("run.json: commits, reviewers")]
  end
  subgraph reviewers["reviewers (fresh context)"]
    review["review every commit in run.json"]
  end
  current[("this run's reports")]

  reconcile --> findings
  findings -.-> start
  runs -.-> start
  git -.-> start
  start --> runjson
  start --> brief
  dispatch --> review
  runjson -.-> review
  brief -.-> review
  review --> current
  agent --x|"its own summary of earlier rounds"| reviewers
  current --x|"another reviewer's findings this round"| brief
```

A solid arrow is a write, and a dotted arrow is a file read later. The two crossed edges are the refusals. The coordinating agent never hands reviewers its own account of earlier rounds, and nothing from the current run reaches the brief.

## Context

Every later round of a review group costs about as much as the first. On #544, each of the two reviewers in code round 3 used about 67,000 - 70,000 tokens to review one commit. Each reviewer is a new agent, so it rereads the skill, the record, and the code around the change before it can judge the fix. It also has no way to know that an earlier round already raised a finding and rejected it, so the same false alarm can come back and be checked again.

The fan-out skill keeps reviewers independent by giving each one only its id, the reports folder, the change's intent, and the project's rules. It never gives a reviewer the coordinator's session history or another reviewer's findings. Any context about earlier rounds has to keep that property.

The earlier rounds already leave records behind. Each run's `run.json` stays in the state dir and its reports stay in the private folder, and #1159 adds a record of each finding and its disposition. What's missing is a reviewer-facing view of them.

## Direct baseline

The fan-out skill tells the coordinator to add a short summary of earlier rounds to each dispatch prompt. This requires no code changes.

However, the coordinator writes that summary from its own session, which is the session history the skill keeps away from reviewers. Nothing records what the summary said, so a later reader can't tell what a reviewer was given. And a summary written after a session restart has only the handoff to go on.

## Owns truth

wfctl decides what a reviewer learns about earlier rounds, and builds it from records it can read again later. The coordinator shouldn't decide this, since it would be choosing what its own panel sees. If it writes the summary, its reasoning reaches the reviewers, and each reviewer's agreement with the coordinator becomes evidence about the coordinator rather than about the change.

The reviewers shouldn't assemble it themselves either. The earlier reports folder holds raw reports, including findings that reconciliation rejected and other reviewers' wording. Reading them primes a reviewer with unreconciled findings, and every reviewer rebuilding the same context costs more tokens, not fewer.

## Considered

- The coordinator writes the summary into each dispatch prompt (the direct baseline). We didn't choose this because it hands reviewers the coordinator's reasoning and leaves no record of what they were given.
- Each reviewer is resumed in the next round with its own earlier context, for example with Claude Code's `SendMessage`. This would likely save the most tokens, since a resumed agent's context is already cached. We didn't choose it as the method because it works only on a host that can resume an agent, and a Codex reviewer started with `codex exec` can't be resumed. A resumed reviewer also loses the fresh context the fan-out skill asks for, since it rereads the change through its own earlier conclusions. And wfctl can't see what a resumed reviewer remembers. This option stays open as a host-specific measurement under #1038.
- Reviewers read the earlier runs' folders themselves, from a pointer in `run.json`. This is cheaper to build and equally independent across the current round. We didn't choose it because the folders hold raw reports rather than dispositions, so a reviewer sees rejected findings without the check that rejected them.

## Consequences

The coordinator's reconciliation now reaches later reviewers through the finding records. A disposition reason is text the coordinating agent wrote, so the brief marks it as data and tells reviewers to treat it that way, as they already treat the issue and the spec. A reviewer can raise a finding again when the evidence at the run's head contradicts the recorded reason, and has to say why.

A reviewer told that a finding was rejected is less likely to find it again on its own. The brief limits that risk by carrying the check that settled each rejection, so a reviewer can tell whether that check still holds at the head.

The brief is guidance that reviewers follow, and it refuses nothing. Coverage, completion, and the merge gate don't change. That's why this record has no threat model, following the rule in `architecture-decisions`' threat-model reference that guidance isn't a security control.

Two checks guard the decision. A test confirms that a run's commits and expected reviewers are the same whether or not a brief is written. A second test confirms that the brief contains no text from the current run's reports and no raw report from an earlier run.

Whether the brief reduces a later round's cost is unmeasured. `wfctl measure` reports output tokens per run, but it can't yet attribute a reviewer's input tokens to a run, and input is where rebuilding context costs. The comparison belongs to #1038's replay protocol.

## Log

- 2026-12-14  proposed    — #696 asks for later review rounds to cost in proportion to what changed, without breaking reviewer independence
- 2026-12-14  accepted    — by the agent under auto-approve, with no person asked
- 2026-12-16  amended     — #1175: the brief and the reports are in the private folder, and `run.json` stays in the state dir. What the brief holds and who writes it don't change
- 2026-12-16  accepted    — approved at the permission prompt
