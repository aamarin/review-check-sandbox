---
status: accepted
diagram: data-flow
governs: evidence-and-derivation, design-method, session-continuity
---

# The spec folder keeps the agreed scope

## Decision

wfctl keeps a copy of the issue text a branch agreed to deliver in the branch's spec folder, and compares the live issue with it. When the two differ, the agent says whether the edit is editorial, and only the maintainer adds or removes a requirement.

An issue edit doesn't change a branch's scope by itself, even when the maintainer made it. Each edit gets one of three outcomes:

1. **Editorial**: the agent decides that no requirement, criterion, or limit changed, and records why. The agreed copy stays as it was. If the agent isn't sure, the edit isn't editorial.
2. **Amended**: the maintainer adds the change to this branch. The agreed copy is updated, and the record names who said so and where.
3. **Declined**: the maintainer keeps the branch's scope as it was. The record names the issue that takes the rest, if there is one.

Auto-approve doesn't cover the second or the third.

The test plan lists the agreed copy as its input, in place of the live issue. This means an editorial edit doesn't make a reviewed plan stale, and an amended one does.

## Boundary

![wfctl finds that the issue changed, the agent says what the change is, and the maintainer authorizes new scope.](drawings/agreed-scope-kept-with-specs-data-flow.svg)

Solid edges are steps that wait on each other. Dotted edges are text read later. The red edge is what wfctl never accepts: an update to the agreed copy that names no person who authorized it. If no agreed copy is recorded, the scope check says so instead of reporting a match.

## Context

Agents need to notice when an issue's requirements change, and to leave a typo fix alone.

Currently, the test plan records a hash of the issue text, and a step compares it only when that step runs. The hash has two problems, and #1039 showed the first one:

1. The maintainer added a criterion to the issue, and nothing noticed for 22 minutes, until a reviewer compared hashes.
2. A hash shows that the text changed but not what changed. A typo fix would have raised the same blocker as the new criterion.

The earlier text isn't kept either, so a restarted session can't tell what the branch agreed to.

## Direct baseline

Add no command and no file. The skills tell the agent to compare the hash more often, and to read the issue's edit history on GitHub when it differs.

This needs no code. However, it works only on GitHub, since other trackers may not keep an edit history. It also leaves nothing on disk to show that the agent made the comparison.

## Owns truth

wfctl decides whether the live issue still matches the agreed copy. The agent shouldn't answer from memory, since its context can be cleared or compacted, and the issue can change while it works.

The agent decides whether an edit is editorial. wfctl can't, since that takes reading the text. The PR body lists each edit the agent called editorial, so the maintainer can disagree.

The maintainer decides whether a changed requirement joins the branch. The agent shouldn't, since it would be widening its own assignment.

## Considered

- **The direct baseline above.** We didn't choose it because it depends on one tracker's history and on the agent remembering to look.
- **Treat every issue edit as a scope change.** This is the safest reading, and it needs no judgment from the agent. We didn't choose it because a typo fix would stop the run and reopen a review.
- **Have wfctl compare only the acceptance criteria.** This would ignore most editorial edits without asking the agent. We didn't choose it because issues have no fixed format, and a requirement can sit in the goal or the scope section.
- **Treat the maintainer's issue edit as authorization.** We didn't choose it because the #1039 edit came from the maintainer's own request in another session, and the maintainer still kept it out of that branch.

## Consequences

wfctl adds a command that compares the two texts, prints the difference, and records an outcome. Session start, `wfctl pre-open`, and the skills that plan, implement, or resolve a finding use it.

This isn't a security control. wfctl doesn't block a command or verify who authorized an amendment. An agent could record an amendment the maintainer never made, and the PR body is where the maintainer would see it.

The live issue is no longer a test plan input. If a step skips the scope check, the pre-open check is the last place that catches a changed issue.

Plans written before this change keep their issue row and work as they do today.

## Log

- 2026-12-15  proposed    — #1183: an issue edit went unnoticed on #1039, and a hash can't tell a typo fix from a new requirement
- 2026-12-15  accepted    — approved at the permission prompt · drawing drawings/agreed-scope-kept-with-specs-data-flow.svg sha256:4d857987934e
